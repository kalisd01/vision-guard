import datetime as dt
import zoneinfo

import pytest

from arivien.engine import Engine
from arivien.outputs import MockDriver, TowerController
from arivien.rules import Debouncer, Window, build_offline_rule, build_rule
from arivien.store import AlertStore

IST = zoneinfo.ZoneInfo("Asia/Kolkata")
# Wednesday 2026-12-16 10:00 IST
T0 = dt.datetime(2026, 12, 16, 10, 0, tzinfo=IST).timestamp()


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class Recorder:
    def __init__(self):
        self.events = []

    def alert_raised(self, alert, rule):
        self.events.append(("raised", rule.id))

    def alert_cleared(self, alert, rule):
        self.events.append(("cleared", rule.id))


def make(rules_cfg, clock=None, offline=False):
    clock = clock or Clock()
    rules = [build_rule(r) for r in rules_cfg]
    if offline:
        rules.append(build_offline_rule({}))
    rec = Recorder()
    tower = TowerController(MockDriver({}), buzzer_seconds=5, clock=clock)
    eng = Engine(rules, tz=IST, sinks=[rec, tower], clock=clock)
    return eng, rec, tower, clock


def run(eng, clock, seconds, step=1.0):
    end = clock.t + seconds
    while clock.t < end:
        clock.t += step
        eng.tick()


# ---------------------------------------------------------------- debouncer

def test_debouncer_needs_continuous_condition():
    d = Debouncer(trigger_after=10, clear_after=3)
    assert d.update(True, 0) is None
    assert d.update(True, 9) is None
    assert d.update(False, 9.5) is None  # blip resets the timer
    assert d.update(True, 10) is None
    assert d.update(True, 19) is None
    assert d.update(True, 20) is True
    assert d.active
    assert d.update(False, 21) is None
    assert d.update(False, 24) is False


def test_debouncer_none_pauses():
    d = Debouncer(trigger_after=5, clear_after=5)
    d.update(True, 0)
    assert d.update(None, 4) is None
    assert d.update(True, 6) is None  # timer restarted at 6
    assert d.update(True, 11) is True


# ---------------------------------------------------------------- absence

ABSENCE = {"id": "packing", "type": "absence", "zone": "packing_station", "camera": "bench",
           "trigger_after": 120, "clear_after": 5}


def test_absence_raises_after_threshold_and_clears():
    eng, rec, tower, clock = make([ABSENCE])
    eng.handle_message("frigate/packing_station/person", b"1")
    run(eng, clock, 300)
    assert rec.events == []

    eng.handle_message("frigate/packing_station/person", b"0")
    run(eng, clock, 119)
    assert rec.events == []
    run(eng, clock, 2)
    assert rec.events == [("raised", "packing")]
    assert tower.state() == {"red": True, "green": False, "buzzer": True}

    run(eng, clock, 6)
    assert tower.state()["buzzer"] is False  # buzzer stops after buzzer_seconds
    assert tower.state()["red"] is True

    eng.handle_message("frigate/packing_station/person", b"1")
    run(eng, clock, 6)
    assert rec.events[-1] == ("cleared", "packing")
    assert tower.state() == {"red": False, "green": True, "buzzer": False}


def test_absence_short_break_does_not_alarm():
    eng, rec, _, clock = make([ABSENCE])
    for _ in range(5):
        eng.handle_message("frigate/packing_station/person", b"0")
        run(eng, clock, 60)
        eng.handle_message("frigate/packing_station/person", b"1")
        run(eng, clock, 10)
    assert rec.events == []


def test_absence_unknown_until_first_count():
    eng, rec, _, clock = make([ABSENCE])
    run(eng, clock, 1000)
    assert rec.events == []


def test_absence_respects_schedule():
    cfg = dict(ABSENCE, schedule=[{"days": ["mon", "tue", "wed", "thu", "fri"], "start": "09:00", "end": "10:01"}])
    eng, rec, _, clock = make([cfg])
    eng.handle_message("frigate/packing_station/person", b"0")
    run(eng, clock, 50)  # 10:00:50, still in shift but under threshold
    assert rec.events == []
    run(eng, clock, 20)  # past 10:01 -> off shift, never alarms
    run(eng, clock, 600)
    assert rec.events == []


def test_overnight_window():
    w = Window(days=["fri"], start=dt.time(22), end=dt.time(6))
    assert w.contains(dt.datetime(2026, 12, 18, 23, 0))  # Fri 23:00
    assert w.contains(dt.datetime(2026, 12, 19, 5, 0))  # Sat 05:00, Friday's shift
    assert not w.contains(dt.datetime(2026, 12, 19, 23, 0))  # Sat 23:00
    assert not w.contains(dt.datetime(2026, 12, 18, 5, 0))  # Fri 05:00, Thursday's shift


# ---------------------------------------------------------------- restricted zone

def test_restricted_zone_debounces_single_frame_detection():
    cfg = {"id": "stock", "type": "restricted_zone", "zone": "stockroom", "severity": "critical"}
    eng, rec, _, clock = make([cfg])
    eng.handle_message("frigate/stockroom/person", b"0")
    eng.handle_message("frigate/stockroom/person", b"1")
    clock.t += 1
    eng.handle_message("frigate/stockroom/person", b"0")
    run(eng, clock, 30)
    assert rec.events == []

    eng.handle_message("frigate/stockroom/person", b"1")
    run(eng, clock, 3)
    assert rec.events == [("raised", "stock")]
    eng.handle_message("frigate/stockroom/person", b"0")
    run(eng, clock, 11)
    assert rec.events[-1] == ("cleared", "stock")


# ---------------------------------------------------------------- classification

TRAY = {"id": "tray", "type": "classification", "camera": "bench", "model": "white_tray",
        "bad_states": ["wrong_item"], "good_states": ["correct"], "trigger_after": 3, "clear_after": 3}


def test_classification_wrong_item_alerts():
    eng, rec, _, clock = make([TRAY])
    topic = "frigate/bench/classification/white_tray"
    eng.handle_message(topic, b"correct")
    run(eng, clock, 10)
    eng.handle_message(topic, b"wrong_item")
    run(eng, clock, 4)
    assert rec.events == [("raised", "tray")]
    eng.handle_message(topic, b"correct")
    run(eng, clock, 4)
    assert rec.events == [("raised", "tray"), ("cleared", "tray")]


def test_classification_occlusion_neither_raises_nor_clears():
    eng, rec, _, clock = make([TRAY])
    topic = "frigate/bench/classification/white_tray"
    eng.handle_message(topic, b"correct")
    # A hand over the tray: the model says "occluded" for a long time.
    eng.handle_message(topic, b"occluded")
    run(eng, clock, 60)
    assert rec.events == []
    # Wrong item, then occluded before it's confirmed: no alert yet...
    eng.handle_message(topic, b"wrong_item")
    run(eng, clock, 2)
    eng.handle_message(topic, b"occluded")
    run(eng, clock, 60)
    assert rec.events == []
    # ...and an active alert survives occlusion.
    eng.handle_message(topic, b"wrong_item")
    run(eng, clock, 4)
    eng.handle_message(topic, b"occluded")
    run(eng, clock, 60)
    assert rec.events == [("raised", "tray")]


# ---------------------------------------------------------------- system, ack, store

def test_frigate_offline_rule():
    eng, rec, _, clock = make([], offline=True)
    eng.handle_message("frigate/available", b"online")
    run(eng, clock, 100)
    eng.handle_message("frigate/available", b"offline")
    run(eng, clock, 31)
    assert rec.events == [("raised", "frigate_offline")]


def test_ack_silences_continuous_buzzer(tmp_path):
    clock = Clock()
    rules = [build_rule({"id": "stock", "type": "restricted_zone", "zone": "stockroom"})]
    store = AlertStore(str(tmp_path / "a.db"))
    tower = TowerController(MockDriver({}), buzzer_seconds=0, clock=clock)
    eng = Engine(rules, tz=IST, sinks=[store, tower], clock=clock)
    eng.handle_message("frigate/stockroom/person", b"2")
    run(eng, clock, 3)
    run(eng, clock, 600)
    assert tower.state()["buzzer"] is True  # 0 = until acknowledged
    alert_id = eng.status()["active"][0]["id"]
    assert alert_id is not None
    assert eng.acknowledge(alert_id) == 1
    assert tower.state() == {"red": True, "green": False, "buzzer": False}
    rows = store.recent()
    assert rows[0]["acked_at"] is not None and rows[0]["ended_at"] is None


def test_store_closes_dangling_alerts_on_restart(tmp_path):
    path = str(tmp_path / "a.db")
    clock = Clock()
    rules = [build_rule({"id": "stock", "type": "restricted_zone", "zone": "stockroom"})]
    eng = Engine(rules, tz=IST, sinks=[AlertStore(path)], clock=clock)
    eng.handle_message("frigate/stockroom/person", b"1")
    run(eng, clock, 3)
    assert AlertStore(path).recent()[0]["ended_at"] is not None


def test_status_shape():
    eng, _, _, clock = make([ABSENCE, TRAY], offline=True)
    eng.handle_message("frigate/packing_station/person", b"0")
    run(eng, clock, 30)
    s = eng.status()
    r = {x["id"]: x for x in s["rules"]}
    assert r["packing"]["pending_seconds"] == 30
    assert r["tray"]["value"] is None
    assert set(eng.subscriptions()) == {
        "frigate/packing_station/person",
        "frigate/bench/classification/white_tray",
        "frigate/available",
        "frigate/camera_activity",  # Frigate's live snapshot, used after a restart
    }


@pytest.mark.parametrize("bad", [
    {"id": "x", "type": "nope"},
    {"id": "x", "type": "absence"},
    {"id": "x", "type": "classification", "camera": "c", "model": "m"},
    {"type": "absence", "zone": "z"},
])
def test_invalid_rules_rejected(bad):
    with pytest.raises(ValueError):
        build_rule(bad)


def test_example_config_loads():
    from pathlib import Path
    from arivien import config
    from arivien.rules import build_rule as br
    cfg = config.load(str(Path(__file__).parents[2] / "config" / "arivien.yml"))
    rules = [br(r) for r in cfg["rules"]]
    assert len(rules) >= 3
