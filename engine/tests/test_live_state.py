"""After a restart the engine learns current zone counts from Frigate's live state."""

import json

from arivien.engine import Engine
from arivien.rules import build_rule
from test_engine import IST, Clock, Recorder, run

DESK = {"id": "desk", "type": "absence", "camera": "bench", "zone": "packing_station",
        "trigger_after": 10, "clear_after": 2}
CREW = {"id": "crew", "type": "absence", "camera": "clean", "zone": "cleanroom", "min_count": 2,
        "trigger_after": 5}


def activity(**cams):
    return json.dumps({cam: {"motion": False, "objects": objs, "config": {}} for cam, objs in cams.items()})


def person(*zones, label="person", stationary=True):
    return {"id": "1", "label": label, "stationary": stationary, "current_zones": list(zones)}


def make(*rules):
    clock, rec = Clock(), Recorder()
    return Engine([build_rule(r) for r in rules], tz=IST, sinks=[rec], clock=clock), rec, clock


def test_empty_desk_after_restart_alarms_from_live_state():
    eng, rec, clock = make(DESK)
    assert "frigate/camera_activity" in eng.subscriptions()
    eng.handle_message("frigate/camera_activity", activity(bench=[person("elsewhere")]))
    assert eng.rules[0].last_value == 0
    run(eng, clock, 11)
    assert rec.events == [("raised", "desk")]


def test_occupied_desk_after_restart_stays_quiet():
    eng, rec, clock = make(DESK)
    eng.handle_message("frigate/camera_activity", activity(bench=[person("packing_station")]))
    run(eng, clock, 60)
    assert rec.events == [] and eng.rules[0].last_value == 1


def test_counts_like_frigate_does():
    eng, _, _ = make(CREW)
    eng.handle_message("frigate/camera_activity", activity(clean=[
        person("cleanroom"), person("cleanroom", label="person-verified"),  # a recognised face is still a person
        person("cleanroom", label="dog"), person("corridor")]))
    assert eng.rules[0].last_value == 2


def test_camera_not_processed_yet_stays_unknown():
    eng, rec, clock = make(DESK)
    eng.handle_message("frigate/camera_activity", json.dumps({"bench": {"config": {}}}))
    eng.handle_message("frigate/camera_activity", activity(other=[]))
    assert eng.rules[0].last_value is None
    run(eng, clock, 60)
    assert rec.events == []


def test_garbage_live_state_is_ignored():
    eng, _, _ = make(DESK)
    for bad in ["not json", "[1,2]", '{"bench": {"objects": "x"}}', '{"bench": {"objects": [1, null]}}',
                "x" * 2_000_000]:
        eng.handle_message("frigate/camera_activity", bad)  # must not raise
    assert eng.rules[0].last_value in (None, 0)


def test_live_state_corrects_a_stale_count():
    eng, rec, clock = make(DESK)
    eng.handle_message("frigate/packing_station/person", b"1")  # last thing heard before the link dropped
    eng.handle_message("frigate/camera_activity", activity(bench=[]))  # but the desk is empty now
    run(eng, clock, 11)
    assert rec.events == [("raised", "desk")]


def test_no_zone_rules_no_live_state_subscription():
    tray = {"id": "t", "type": "classification", "camera": "c", "model": "m", "bad_states": ["bad"]}
    eng, _, _ = make(tray)
    assert "frigate/camera_activity" not in eng.subscriptions()
