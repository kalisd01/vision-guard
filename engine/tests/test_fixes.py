"""Regression tests for the problems found by the crack-review run."""

import time

import pytest
from fastapi.testclient import TestClient

from arivien.engine import Engine
from arivien.notify import Notifier
from arivien.outputs import MockDriver, TowerController
from arivien.rules import build_link_rule, build_offline_rule, build_rule
from arivien.store import AlertStore
from arivien.web import create_app
from test_engine import IST, Clock, Recorder, run

STOCK = {"id": "stock", "type": "restricted_zone", "zone": "stockroom", "trigger_after": 1}


def engine_with(rules, clock):
    rec = Recorder()
    return Engine(rules, tz=IST, sinks=[rec], clock=clock), rec


@pytest.mark.parametrize("bad", [b"inf", b"-inf", b"nan", b"1e400", b"-1", b"99999999", b"\xff\xfe", b"", b"abc"])
def test_garbage_count_is_ignored_and_engine_keeps_working(bad):
    clock = Clock()
    eng, rec = engine_with([build_rule(STOCK)], clock)
    eng.handle_message("frigate/stockroom/person", bad)  # must not raise
    assert eng.rules[0].last_value is None
    eng.handle_message("frigate/stockroom/person", b"1")
    run(eng, clock, 2)
    assert rec.events == [("raised", "stock")]


def test_oversized_payload_ignored():
    clock = Clock()
    tray = build_rule({"id": "t", "type": "classification", "camera": "c", "model": "m", "bad_states": ["bad"]})
    eng, _ = engine_with([tray], clock)
    eng.handle_message("frigate/c/classification/m", "x" * 100_000)
    assert tray.last_value is None


def test_broker_link_lost_raises_alert_and_recovers():
    clock = Clock()
    eng, rec = engine_with([build_link_rule({"trigger_after": 30})], clock)
    eng.set_link(True)
    run(eng, clock, 100)
    eng.set_link(False)
    run(eng, clock, 29)
    assert rec.events == []
    run(eng, clock, 2)
    assert rec.events == [("raised", "broker_link")]
    eng.set_link(True)
    run(eng, clock, 6)
    assert rec.events[-1] == ("cleared", "broker_link")


def test_broker_never_reachable_raises_alert():
    clock = Clock()
    eng, rec = engine_with([build_link_rule({"trigger_after": 30})], clock)
    eng.set_link(False)  # what app.py does before the first connect
    run(eng, clock, 31)
    assert rec.events == [("raised", "broker_link")]


def test_frigate_never_started_raises_after_grace():
    clock = Clock()
    rule = build_offline_rule({"trigger_after": 5, "startup_grace": 60})
    eng, rec = engine_with([rule], clock)
    run(eng, clock, 300)  # broker not connected yet: no blame on Frigate
    assert rec.events == []
    eng.set_link(True)
    run(eng, clock, 64)
    assert rec.events == []
    run(eng, clock, 2)
    assert rec.events == [("raised", "frigate_offline")]
    assert "not reported since startup" in rule.describe()
    eng.handle_message("frigate/available", b"online")
    run(eng, clock, 6)
    assert rec.events[-1] == ("cleared", "frigate_offline")


def test_frigate_online_within_grace_no_alert():
    clock = Clock()
    eng, rec = engine_with([build_offline_rule({"trigger_after": 5, "startup_grace": 60})], clock)
    eng.set_link(True)
    run(eng, clock, 10)
    eng.handle_message("frigate/available", b"online")
    run(eng, clock, 600)
    assert rec.events == []


def _client(tmp_path, password=""):
    clock = Clock(time.time())
    store = AlertStore(str(tmp_path / "a.db"))
    tower = TowerController(MockDriver({}), buzzer_seconds=0, clock=clock)
    eng = Engine([build_rule(STOCK)], tz=IST, sinks=[store, tower], clock=clock)
    eng.handle_message("frigate/stockroom/person", b"1")
    clock.t += 2
    eng.tick()
    app = create_app(eng, tower, store, None, "QA", {"password": password})
    return TestClient(app), eng


def test_actions_need_the_action_header(tmp_path):
    client, eng = _client(tmp_path)
    assert client.post("/api/ack").status_code == 403  # what a cross-site form/fetch can send
    assert client.post("/api/tower/test").status_code == 403
    assert eng.status()["active"][0]["acked_at"] is None
    assert client.post("/api/ack", headers={"X-Arivien-Action": "1"}).json() == {"acknowledged": 1}


def test_alert_limit_validated(tmp_path):
    client, _ = _client(tmp_path)
    assert client.get("/api/alerts?limit=-5").status_code == 422
    assert client.get("/api/alerts?limit=0").status_code == 422
    assert client.get("/api/alerts?limit=5000").status_code == 422
    assert client.get("/api/alerts?limit=10").status_code == 200


def test_optional_password(tmp_path):
    client, _ = _client(tmp_path, password="pw1")
    assert client.get("/").status_code == 401
    assert client.get("/api/status").status_code == 401
    assert client.get("/healthz").status_code == 200  # Docker health check stays open
    assert client.get("/api/status", auth=("admin", "wrong")).status_code == 401
    assert client.get("/api/status", auth=("admin", "pw1")).status_code == 200


class FlakyChannel:
    def __init__(self, fail_times):
        self.fail_times, self.calls = fail_times, 0

    def send(self, event, alert, text, snapshot):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ConnectionError("server down")


def test_notification_retried_until_delivered():
    n = Notifier({"retry_delays": [0.01, 0.01, 0.01]}, None)
    flaky = FlakyChannel(fail_times=2)
    n.channels = [("flaky", flaky)]
    rule = build_rule(STOCK)
    from arivien.engine import Alert
    n.alert_raised(Alert("stock", "S", "restricted_zone", "critical", None, "m", time.time()), rule)
    deadline = time.time() + 3
    while flaky.calls < 3 and time.time() < deadline:
        time.sleep(0.02)
    assert flaky.calls == 3  # failed, failed, delivered


def test_notification_gives_up_only_when_too_old():
    n = Notifier({"retry_delays": [0.01, 0.01], "give_up_after_seconds": 0.3}, None)
    flaky = FlakyChannel(fail_times=10**6)
    n.channels = [("flaky", flaky)]
    from arivien.engine import Alert
    n.alert_raised(Alert("stock", "S", "restricted_zone", "critical", None, "m", time.time()), build_rule(STOCK))
    time.sleep(0.6)
    stopped_at = flaky.calls
    time.sleep(0.3)
    assert stopped_at > 3  # kept trying past the old 5-attempt limit...
    assert flaky.calls == stopped_at  # ...and stopped once the message was too old
    assert n.waiting() == 0


class HangingChannel:
    def __init__(self):
        self.calls = 0

    def send(self, event, alert, text, snapshot):
        self.calls += 1
        time.sleep(5)
        raise TimeoutError("no answer")


def test_hung_channel_does_not_delay_other_channels():
    from arivien.engine import Alert
    n = Notifier({"retry_delays": [0.01]}, None)
    hung, fast = HangingChannel(), FlakyChannel(fail_times=0)
    n.channels = [("hung", hung), ("fast", fast)]
    for i in range(3):
        n.alert_raised(Alert(f"r{i}", "S", "restricted_zone", "critical", None, "m", time.time()),
                       build_rule(dict(STOCK, id=f"r{i}")))
    time.sleep(0.5)
    assert fast.calls == 3  # all three delivered while the other service hangs


def test_ntfy_handles_emoji_and_indian_scripts():
    import httpx
    from arivien.notify import NtfyChannel
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200)
    ch = NtfyChannel({"topic": "t", "server": "http://ntfy.local"}, httpx.Client(transport=httpx.MockTransport(handler)))
    alert = {"rule_name": "स्टॉक रूम", "severity": "critical", "message": "m", "started_at": 0}
    ch.send("raised", alert, "🚨 వర్క్‌షాప్: स्टॉक रूम", b"\xff\xd8jpeg")
    ch.send("cleared", alert, "✅ resolved", None)
    assert seen[0].method == "PUT" and seen[0].url.params["title"] == "Arivien: स्टॉक रूम"
    assert seen[0].url.params["message"].startswith("🚨")
    assert seen[1].method == "POST" and seen[1].url.params["priority"] == "2"


def test_dashboard_escapes_config_values(tmp_path):
    clock = Clock(time.time())
    store = AlertStore(str(tmp_path / "a.db"))
    tower = TowerController(MockDriver({}), clock=clock)
    eng = Engine([build_rule(STOCK)], tz=IST, sinks=[store], clock=clock)
    page = TestClient(create_app(eng, tower, store, "javascript:alert(1)", "<b>Shop</b>")).get("/").text
    assert "<b>Shop</b>" not in page and "&lt;b&gt;Shop&lt;/b&gt;" in page
    assert "javascript:" not in page
