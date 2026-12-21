"""Tests for the poster use cases: per-lane towers, routed notifications,
audit log export, "fewer than N" checks and the 10 industry example configs."""

import csv
import io
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from arivien import config as config_mod
from arivien.app import build
from arivien.engine import Alert, Engine
from arivien.notify import Notifier, NtfyChannel, WhatsAppChannel
from arivien.outputs import TowerGroup, build_towers
from arivien.rules import build_rule
from arivien.store import AlertStore
from arivien.web import create_app
from test_engine import IST, Clock, Recorder, run

EXAMPLES = sorted((Path(__file__).parents[2] / "config" / "examples").glob("*.yml"))
POSTERS = {"campus", "logistics", "key-dispatch", "warehouse", "remote-owner",
           "retail", "pharma", "medical", "automobile", "aerospace"}


def chute(n, tower):
    return build_rule({"id": f"chute_{n}", "type": "classification", "camera": f"chute{n}",
                       "model": "parcel", "bad_states": ["misrouted"], "good_states": ["correct"],
                       "trigger_after": 1, "clear_after": 1, "tower": tower})


def lanes(clock):
    return build_towers({"tower": {}, "towers": {"lane_1": {}, "lane_2": {"buzzer_seconds": 0}}}, clock=clock)


# ----------------------------------------------------------- per-lane towers

def test_misroute_on_one_chute_only_lights_that_lane():
    clock = Clock()
    group = lanes(clock)
    eng = Engine([chute(1, "lane_1"), chute(2, "lane_2")], tz=IST, sinks=[group], clock=clock)
    eng.handle_message("frigate/chute2/classification/parcel", b"misrouted")
    run(eng, clock, 2)
    s = group.states()
    assert s["lane_2"]["red"] and s["lane_2"]["buzzer"]
    assert not s["lane_1"]["red"] and s["lane_1"]["green"]
    assert not s["default"]["red"]  # the main tower is not involved
    eng.handle_message("frigate/chute2/classification/parcel", b"correct")
    run(eng, clock, 2)
    assert group.states()["lane_2"] == {"red": False, "green": True, "buzzer": False}


def test_rule_can_drive_several_towers():
    clock = Clock()
    group = lanes(clock)
    press = build_rule({"id": "press", "type": "restricted_zone", "zone": "press", "trigger_after": 1,
                        "tower": ["default", "lane_1", "lane_2"]})
    eng = Engine([press], tz=IST, sinks=[group], clock=clock)
    eng.handle_message("frigate/press/person", b"1")
    run(eng, clock, 2)
    assert all(t["red"] for t in group.states().values())


def test_ack_on_one_lane_does_not_silence_another():
    clock = Clock()
    group = build_towers({"tower": {}, "towers": {"lane_1": {"buzzer_seconds": 0},
                                                   "lane_2": {"buzzer_seconds": 0}}}, clock=clock)
    eng = Engine([chute(1, "lane_1"), chute(2, "lane_2")], tz=IST, sinks=[group], clock=clock)
    eng.handle_message("frigate/chute1/classification/parcel", b"misrouted")
    eng.handle_message("frigate/chute2/classification/parcel", b"misrouted")
    run(eng, clock, 2)
    a1 = next(a for a in eng.active.values() if a.rule_id == "chute_1")
    a1.id = 1
    eng.active[next(k for k, a in eng.active.items() if a.rule_id == "chute_2")].id = 2
    eng.acknowledge(1)
    s = group.states()
    assert not s["lane_1"]["buzzer"] and s["lane_1"]["red"]  # silenced, still red until fixed
    assert s["lane_2"]["buzzer"]


def test_tower_false_drives_no_tower():
    rule = build_rule({"id": "x", "type": "absence", "zone": "z", "tower": False})
    assert rule.tower is False and rule.towers == []


def test_unknown_tower_name_is_a_config_error(tmp_path):
    cfg = {"mqtt": {}, "database": str(tmp_path / "a.db"),
           "rules": [{"id": "x", "type": "absence", "zone": "z", "tower": "lane_9"}]}
    with pytest.raises(ValueError, match="lane_9"):
        build(cfg)


def test_two_towers_on_one_gpio_pin_rejected():
    with pytest.raises(ValueError, match="GPIO pin 17"):
        build_towers({"tower": {"driver": "gpio", "pins": {"red": 17}},
                      "towers": {"lane_1": {"driver": "gpio", "pins": {"red": 17}}}})


def test_towers_on_one_usb_board_share_the_port(monkeypatch):
    import sys
    import types
    opened, written = [], []

    class FakeSerial:
        def __init__(self, path, baud, timeout):
            opened.append(path)

        def write(self, frame):
            written.append(frame)

        def close(self):
            opened.append("closed")
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=FakeSerial))
    group = build_towers({"tower": {}, "towers": {
        "lane_1": {"driver": "serial", "port": "/dev/ttyUSB1", "relays": {"red": 1, "buzzer": 2}},
        "lane_2": {"driver": "serial", "port": "/dev/ttyUSB1", "relays": {"red": 3, "buzzer": 4}}}})
    assert opened == ["/dev/ttyUSB1"]  # opened once, used by both lanes
    group.close()
    assert opened[-1] == "closed" and opened.count("closed") == 1
    assert bytes([0xA0, 3, 0, 0xA3]) in written  # lane 2's red relay was driven


def test_system_alerts_light_every_tower(tmp_path):
    cfg = {"mqtt": {}, "database": str(tmp_path / "a.db"), "towers": {"lane_1": {}},
           "rules": [{"id": "x", "type": "absence", "zone": "z"}]}
    engine, tower, *_ = build(cfg)
    system = [r for r in engine.rules if r.type == "system"]
    assert system and all(r.towers == ["default", "lane_1"] for r in system)
    tower.close()


# ---------------------------------------------------- routed notifications

def http_recorder():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "m1"})
        return httpx.Response(200, json={})
    return seen, httpx.Client(transport=httpx.MockTransport(handler))


def wait_for(cond, timeout=3):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        time.sleep(0.02)
    return cond()


def test_rule_recipients_override_default_whatsapp_numbers():
    seen, http = http_recorder()
    n = Notifier({"retry_delays": [0.01]}, None)
    n.http = http
    n.channels = [("whatsapp", WhatsAppChannel(
        {"phone_number_id": "1", "token": "t", "to": ["910000000001"], "mode": "text",
         "api_base": "http://wa.local"}, http, IST))]
    lead = build_rule({"id": "bay", "type": "absence", "zone": "bay",
                       "notify_to": {"whatsapp": ["919999999991", "919999999992"]}})
    plain = build_rule({"id": "desk", "type": "absence", "zone": "desk"})
    n.alert_raised(Alert("bay", "Bay", "absence", "warning", None, "m", time.time()), lead)
    n.alert_raised(Alert("desk", "Desk", "absence", "warning", None, "m", time.time()), plain)
    assert wait_for(lambda: len(seen) == 3)
    import json
    tos = [json.loads(r.content)["to"] for r in seen]
    assert sorted(tos[:2]) == ["919999999991", "919999999992"]  # supervisors, not the owner
    assert tos[2] == "910000000001"


def test_rule_can_pick_channels_and_ntfy_topic():
    seen, http = http_recorder()
    n = Notifier({"retry_delays": [0.01]}, None)
    n.http = http
    n.channels = [("ntfy", NtfyChannel({"topic": "everyone", "server": "http://ntfy.local"}, http)),
                  ("webhook", __import__("arivien.notify", fromlist=["x"]).WebhookChannel(
                      {"url": "http://hook.local/x"}, http))]
    rule = build_rule({"id": "lab", "type": "restricted_zone", "zone": "lab",
                       "notify": ["ntfy"], "notify_to": {"ntfy": "lab-admins"}})
    n.alert_raised(Alert("lab", "Lab", "restricted_zone", "critical", None, "m", time.time()), rule)
    assert wait_for(lambda: len(seen) == 1)
    time.sleep(0.2)
    assert len(seen) == 1 and seen[0].url.path == "/lab-admins"  # webhook skipped


def test_unset_recipient_variable_falls_back_to_default():
    rule = build_rule({"id": "x", "type": "absence", "zone": "z",
                       "notify_to": {"whatsapp": [""], "ntfy": ""}})
    assert rule.notify_to == {} and rule.notify


@pytest.mark.parametrize("bad, msg", [
    ({"notify": ["sms"]}, "unknown notify channel"),
    ({"notify_to": {"email": "a@b"}}, "not 'email'"),
    ({"notify_to": {"ntfy": "a/b"}}, "single topic"),
    ({"tower": 5}, "'tower' must be"),
    ({"min_count": 0}, "min_count"),
])
def test_bad_routing_config_is_rejected(bad, msg):
    with pytest.raises(ValueError, match=msg):
        build_rule({"id": "x", "type": "absence", "zone": "z", **bad})


def test_notify_false_still_works():
    rule = build_rule({"id": "x", "type": "absence", "zone": "z", "notify": False})
    assert rule.notify is False


# ------------------------------------------------------- fewer than N

def test_min_count_alerts_when_below_minimum():
    clock = Clock()
    rule = build_rule({"id": "clean", "type": "absence", "zone": "cleanroom", "min_count": 2,
                       "trigger_after": 10, "clear_after": 2})
    rec = Recorder()
    eng = Engine([rule], tz=IST, sinks=[rec], clock=clock)
    eng.handle_message("frigate/cleanroom/person", b"2")
    run(eng, clock, 30)
    assert rec.events == []
    eng.handle_message("frigate/cleanroom/person", b"1")
    run(eng, clock, 11)
    assert rec.events == [("raised", "clean")]
    assert "Only 1 of 2" in eng.status()["active"][0]["message"]
    eng.handle_message("frigate/cleanroom/person", b"3")
    run(eng, clock, 3)
    assert rec.events[-1] == ("cleared", "clean")


# ------------------------------------------------------------ audit log

def audit_client(tmp_path):
    clock = Clock(time.time())
    store = AlertStore(str(tmp_path / "a.db"))
    group = build_towers({"tower": {}, "towers": {"lane_1": {}}}, clock=clock)
    rule = build_rule({"id": "evil", "type": "classification", "camera": "c", "model": "m",
                       "name": "=HYPERLINK(\"http://x\")", "bad_states": ["=1+1"], "trigger_after": 1,
                       "clear_after": 1})
    eng = Engine([rule], tz=IST, sinks=[store, group], clock=clock)
    eng.handle_message("frigate/c/classification/m", b"=1+1")
    run(eng, clock, 2)
    eng.handle_message("frigate/c/classification/m", b"ok")
    run(eng, clock, 2)
    return TestClient(create_app(eng, group, store, None, "QA", {})), clock


def test_audit_log_csv_download(tmp_path):
    client, clock = audit_client(tmp_path)
    r = client.get("/api/alerts.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][:4] == ["id", "started", "ended", "duration_seconds"]
    assert len(rows) == 2 and rows[1][3] != ""  # one finished alert with a duration
    # Nothing in the file can run as a spreadsheet formula.
    assert all(not cell.startswith(("=", "+", "-", "@")) for row in rows[1:] for cell in row[5:])
    assert rows[1][6].startswith("'=HYPERLINK")


def test_audit_log_time_filter(tmp_path):
    client, clock = audit_client(tmp_path)
    future = clock.t + 3600
    rows = list(csv.reader(io.StringIO(client.get(f"/api/alerts.csv?since={future}").content.decode("utf-8-sig"))))
    assert len(rows) == 1  # header only
    rows = list(csv.reader(io.StringIO(client.get(f"/api/alerts.csv?until={future}").content.decode("utf-8-sig"))))
    assert len(rows) == 2


def test_audit_log_needs_login(tmp_path):
    store = AlertStore(str(tmp_path / "a.db"))
    eng = Engine([], tz=IST)
    client = TestClient(create_app(eng, build_towers({}), store, None, "QA", {"password": "pw"}))
    assert client.get("/api/alerts.csv").status_code == 401
    assert client.get("/api/alerts.csv", auth=("admin", "pw")).status_code == 200


def test_status_lists_every_tower_and_test_by_name(tmp_path):
    client, _ = audit_client(tmp_path)
    s = client.get("/api/status").json()
    assert set(s["towers"]) == {"default", "lane_1"} and "red" in s["tower"]
    h = {"X-Arivien-Action": "1"}
    assert client.post("/api/tower/test?name=lane_1", headers=h).json() == {"testing": "lane_1"}
    assert client.post("/api/tower/test?name=nope", headers=h).status_code == 404
    assert client.post("/api/tower/test", headers=h).json() == {"testing": "all"}


def test_dashboard_has_lanes_panel_and_csv_link(tmp_path):
    client, _ = audit_client(tmp_path)
    page = client.get("/").text
    assert 'id="lanes"' in page and 'href="/api/alerts.csv"' in page


# ------------------------------------------------- industry example configs

def test_there_is_an_example_for_every_poster():
    assert {p.stem for p in EXAMPLES} == POSTERS


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_example_config_builds(path, tmp_path, monkeypatch):
    monkeypatch.delenv("TOWER_DRIVER", raising=False)
    cfg = config_mod.load(str(path))
    cfg["database"] = str(tmp_path / "a.db")
    engine, tower, store, site, *_ = build(cfg)
    types = {r.type for r in engine.rules}
    assert {"classification", "absence", "restricted_zone", "system"} <= types  # all 3 checks + safety nets
    assert isinstance(tower, TowerGroup) and site
    tower.close()


@pytest.mark.parametrize("name, lanes_expected", [("logistics", {"lane_1", "lane_2"}),
                                                   ("automobile", {"cell_1", "cell_2"}),
                                                   ("aerospace", {"bay_1", "bay_2"})])
def test_multi_lane_examples_have_lane_towers(name, lanes_expected, tmp_path):
    cfg = config_mod.load(str(next(p for p in EXAMPLES if p.stem == name)))
    cfg["database"] = str(tmp_path / "a.db")
    engine, tower, *_ = build(cfg)
    assert lanes_expected <= set(tower.towers)
    assert lanes_expected <= {t for r in engine.rules if r.type != "system" for t in r.towers}
    tower.close()


@pytest.mark.parametrize("name", ["x');alert(1);('", "lane 1", "<b>", "", "a" * 41])
def test_unsafe_tower_names_are_refused(name):
    with pytest.raises(ValueError, match="tower name"):
        build_towers({"towers": {name: {}}})


def test_lane_test_button_keeps_tower_name_out_of_script(tmp_path):
    client, _ = audit_client(tmp_path)
    page = client.get("/").text
    assert "data-tower=" in page
    assert "test?name=${encodeURIComponent(n)}')" not in page  # the name is never put inside onclick code


def test_check_mode_does_not_touch_the_live_database(tmp_path):
    import sqlite3
    import subprocess
    import sys
    import yaml
    db = tmp_path / "live.db"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE alerts (id INTEGER PRIMARY KEY, rule_id TEXT, rule_name TEXT, rule_type TEXT,"
                      " severity TEXT, camera TEXT, message TEXT, started_at REAL, ended_at REAL, acked_at REAL);"
                      "INSERT INTO alerts VALUES (1,'x','X','absence','warning',NULL,'m',1.0,NULL,NULL);")
    con.commit(); con.close()
    cfg = tmp_path / "c.yml"
    cfg.write_text(yaml.safe_dump({"mqtt": {}, "database": str(db),
                                   "rules": [{"id": "x", "type": "absence", "zone": "z"}]}))
    p = subprocess.run([sys.executable, "-m", "arivien.app", "--config", str(cfg), "--check"],
                       capture_output=True, text=True, cwd=Path(__file__).parents[1])
    assert p.returncode == 0, p.stderr
    row = sqlite3.connect(db).execute("SELECT ended_at FROM alerts WHERE id = 1").fetchone()
    assert row == (None,)  # the running engine's open alert is left alone
