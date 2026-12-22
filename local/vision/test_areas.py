"""The 20 industry test cases, and the rules behind areas. No camera or models:
python -m unittest discover -s local/vision

Each case plays movements through the real tracker and the ready-made setup of
that case. It checks who is counted, what raises an alert, and what does not."""
import tempfile
import time
import unittest
from pathlib import Path

from areas import FULL, MAX, PRESETS, SLOTS, Area, Entries, clean, rules
from detector import Forklifts, Tracker, once

SETUP = {p["key"]: p["area"] for p in PRESETS}
SIZE = dict(person=(70, 190), car=(230, 130), truck=(300, 220), forklift=(180, 200), cat=(90, 60))
FLOOR = [[0.3, 0.5], [0.7, 0.5], [0.7, 1], [0.3, 1]]  # x 384 to 896, y 360 to 720
OUT, IN, PAST = (150, 340), (640, 600), (1200, 340)  # where feet or wheels are


class Play:
    """things: [(label, [(second, x, y), ...])]. Each exists from its first to its
    last second and moves in a straight line between the points."""

    def __init__(self, cfg, things, seconds, clock="12:00", who=None, areas=None, fps=8):
        self.areas = areas or [Area(1, clean(cfg))]
        self.entries, self.alarms, on, tr, who = [], [], {}, Tracker(), who or {}
        for i in range(int(seconds * fps)):
            s = i / fps
            found, t = [], 1000 + s
            for label, path in things:
                p = self.at(path, s)
                if p:
                    w, h = SIZE[label]
                    found.append((label, 0.9, (p[0] - w / 2, p[1] - h, p[0] + w / 2, p[1])))
            seen = [dict(id=o["id"], label=o["label"], box=o["box"], **(who if o["label"] == "person" else {})) for o in tr.update(once(found), t)]
            for a in self.areas:
                self.entries += [(a.c["name"], e["label"], round(s, 1)) for e in a.step(seen, t, (720, 1280), clock)]
                for what, n in a.bad.items():  # the engine ends an alert after 3 quiet seconds
                    if n and s - on.get((a.id, what), -9) > 3:
                        self.alarms.append((a.c["name"], what, round(s, 1)))
                    if n:
                        on[a.id, what] = s

    @staticmethod
    def at(path, s):
        if not path[0][0] <= s <= path[-1][0]:
            return None
        for (a, x0, y0), (b, x1, y1) in zip(path, path[1:]):
            if a <= s <= b:
                k = (s - a) / max(b - a, 1e-6)
                return x0 + k * (x1 - x0), y0 + k * (y1 - y0)
        return path[-1][1:]


def by(a=4, b=9):  # passes outside, along the walkway above the area
    return [(a, *OUT), (b, *PAST)]


def goes_in(a=10, stay=4):
    return [(a, *OUT), (a + 3, *IN), (a + 3 + stay, *IN)]


class Cases(unittest.TestCase):
    def play(self, key, things, seconds=20, **more):
        return Play(dict(SETUP[key], points=FLOOR), things, seconds, **more)

    def only_entering_is_counted(self, key, label="person"):
        p = self.play(key, [(label, by(4, 9)), (label, by(5, 10)), (label, goes_in())])
        self.assertEqual([len(p.entries), p.alarms], [1, []])
        self.assertGreater(p.entries[0][2], 10)

    def only_entering_alerts(self, key, label="person", **more):
        p = self.play(key, [(label, by()), (label, goes_in())], **more)
        self.assertEqual(len(p.alarms), 1, p.alarms)
        self.assertGreater(p.alarms[0][2], 10)

    # ---- 1. mall
    def test_01_mall_entrance_or_walkway(self):
        self.only_entering_is_counted("mall-entrance")

    def test_02_mall_staff_area(self):
        self.only_entering_alerts("mall-staff")

    def test_03_mall_cash_counter(self):
        self.only_entering_is_counted("mall-counter")

    def test_04_mall_reserved_parking(self):
        self.only_entering_alerts("mall-parking", "car")

    # ---- 2. factory
    def test_05_factory_machinery_zone(self):
        self.only_entering_alerts("factory-machine", who=dict(name="Asha", fine=True))  # also for staff

    def test_06_factory_sections_are_kept_apart(self):
        left, right = ([[x, 0.5], [x + 0.35, 0.5], [x + 0.35, 1], [x, 1]] for x in (0.1, 0.55))
        areas = [Area(1, clean(dict(name="Cutting", points=left), SETUP["factory-presence"])),
                 Area(2, clean(dict(name="Packing", points=right), SETUP["factory-presence"]))]
        p = Play(None, [("person", [(4, 100, 340), (7, 350, 600), (12, 350, 600)])], 11, areas=areas)
        self.assertEqual([e[0] for e in p.entries], ["Cutting"])
        self.assertEqual([a.now["person"] for a in areas], [1, 0])

    def test_07_factory_forklift_route(self):
        self.only_entering_is_counted("factory-forklift", "forklift")

    def test_08_factory_safety_boundary(self):
        self.only_entering_alerts("factory-boundary")

    # ---- 3. warehouse
    def test_09_warehouse_loading_dock(self):
        self.only_entering_is_counted("store-dock", "truck")

    def test_10_warehouse_only_at_night(self):
        self.only_entering_alerts("store-night", clock="23:30")
        self.assertEqual(self.play("store-night", [("person", goes_in())], clock="12:00").alarms, [])

    def test_11_warehouse_forklift_and_worker(self):
        lift, walker = ("forklift", [(4, *OUT), (7, 520, 600), (22, 520, 600)]), ("person", [(12, *OUT), (15, 800, 620), (22, 800, 620)])
        p = self.play("store-mixed", [lift, walker], 21)
        self.assertEqual(sorted(e[1] for e in p.entries), ["forklift", "person"])  # both are written down
        self.assertEqual(len(p.alarms), 1)  # and an alert once they share the floor
        self.assertGreater(p.alarms[0][2], 12)

    def test_12_warehouse_valuable_storage(self):
        self.only_entering_alerts("store-racks")

    # ---- 4. hospital
    def test_13_hospital_emergency_entrance(self):
        self.only_entering_is_counted("care-emergency")

    def test_14_hospital_medicine_room(self):
        self.only_entering_alerts("care-room")

    def test_15_hospital_corridor(self):
        self.only_entering_is_counted("care-corridor")

    def test_16_hospital_ambulance_entrance(self):
        self.only_entering_is_counted("care-ambulance", "truck")

    # ---- 5. office
    def test_17_office_reception(self):
        self.only_entering_is_counted("office-reception")

    def test_18_office_server_room(self):
        self.only_entering_alerts("office-server")
        self.assertEqual(self.play("office-server", [("person", goes_in())], who=dict(name="IT", fine=True)).alarms, [])

    def test_19_office_after_hours(self):
        self.only_entering_alerts("office-night", clock="06:59")
        self.assertEqual(self.play("office-night", [("person", goes_in())], clock="07:00").alarms, [])

    def test_20_office_parking(self):
        self.only_entering_alerts("office-parking", "car")


class Rules(unittest.TestCase):
    def test_each_car_alerts_once_and_may_then_stay(self):
        a, b = [(4, *OUT), (7, 520, 600), (60, 520, 600)], [(30, *PAST), (33, 780, 700), (60, 780, 700)]
        p = Play(dict(SETUP["mall-parking"], points=FLOOR), [("car", a), ("car", b)], 58)
        self.assertEqual(len(p.alarms), 2, p.alarms)

    def test_parked_car_behind_a_passing_truck_is_not_new(self):
        parked = [(0, 640, 640), (15, 640, 640)], [(40, 640, 640), (60, 640, 640)]  # hidden for 25 seconds
        p = Play(dict(SETUP["mall-parking"], points=FLOOR), [("car", x) for x in parked], 55)
        self.assertEqual([p.entries, p.alarms], [[], []])

    def test_who_was_there_at_the_start_is_not_counted_but_does_alert(self):
        there = [("person", [(0, *IN), (9, *IN)])]
        self.assertEqual(Play(dict(SETUP["mall-counter"], points=FLOOR), there, 8).entries, [])
        self.assertEqual(len(Play(dict(SETUP["mall-staff"], points=FLOOR), there, 8).alarms), 1)

    def test_coming_out_of_the_shop_is_not_coming_in(self):
        out = [("person", [(5, 640, 500), (8, *IN), (11, *PAST)])]  # first seen inside the area
        self.assertEqual(Play(dict(SETUP["mall-entrance"], points=FLOOR), out, 12).entries, [])
        self.assertEqual(len(Play(dict(SETUP["mall-counter"], points=FLOOR), out, 12).entries), 1)

    def test_quick_walk_through_is_counted_while_the_name_is_unknown(self):
        p = Play(dict(SETUP["mall-counter"], points=FLOOR), [("person", [(4, 300, 600), (6.5, 1000, 600)])], 9, who=dict(checking=True))
        self.assertEqual(len(p.entries), 1)

    def test_lost_for_a_moment_is_counted_once(self):
        p = Play(dict(SETUP["mall-counter"], points=FLOOR), [("person", [(4, *OUT), (7, *IN)]), ("person", [(9, *IN), (14, *IN)])], 13)
        self.assertEqual(len(p.entries), 1)

    def test_waiting_time(self):
        cfg = dict(SETUP["mall-staff"], points=FLOOR, dwell=5)
        self.assertEqual(Play(cfg, [("person", goes_in(4, 1))], 15).alarms, [])
        self.assertEqual(len(Play(cfg, [("person", goes_in(4, 9))], 15).alarms), 1)

    def test_driver_alone_is_not_a_person_beside_the_forklift(self):
        path = [(4, *OUT), (7, *IN), (12, *IN)]
        self.assertEqual(Play(dict(SETUP["store-mixed"], points=FLOOR), [("forklift", path), ("person", path)], 11).alarms, [])

    def test_empty_place(self):
        p = Play(dict(SETUP["any-empty"], points=FLOOR, dwell=10), [("person", [(0, *IN), (5, *IN)])], 20)
        self.assertEqual([a[1] for a in p.alarms], ["thing"])
        self.assertGreater(p.alarms[0][2], 14)

    def test_leaning_in_counts_for_the_body_but_not_for_the_feet(self):
        near = [("person", [(4, *OUT), (6, 370, 640), (10, 370, 640)])]  # an arm over the line, the feet outside
        self.assertEqual(len(Play(dict(SETUP["factory-machine"], points=FLOOR), near, 9).alarms), 1)
        self.assertEqual(Play(dict(SETUP["factory-boundary"], points=FLOOR), near, 9).alarms, [])

    def test_wrong_settings_are_refused(self):
        for bad in (dict(points=[[0, 0], [1, 1]]), dict(mode="x"), dict(hours=["25:00", "06:00"]), dict(hours=["06:00", "06:00"]), dict(what=["ghost"])):
            with self.assertRaises(ValueError):
                clean(bad)
        self.assertEqual(clean({})["points"], FULL)

    def test_twenty_setups_and_the_engine_has_a_rule_for_every_area(self):
        self.assertEqual(len([p for p in PRESETS if p["trade"] != "Any place"]), 20)
        text = (Path(__file__).parent / "engine.yml").read_text(encoding="utf-8")
        self.assertTrue(text.endswith(rules()))
        self.assertEqual(text.count("type: restricted_zone"), SLOTS * MAX * 2)


class Vehicles(unittest.TestCase):
    def test_car_that_is_also_called_a_truck_is_one_thing(self):
        self.assertEqual(once([("truck", 0.6, (0, 0, 100, 60)), ("car", 0.8, (2, 0, 101, 60))]), [("car", 0.8, (2, 0, 101, 60))])
        tr = Tracker()
        for i in range(12):
            got = tr.update([("truck" if i % 3 == 0 else "car", 0.8, (i, 0, 100 + i, 60))], i / 10)
        self.assertEqual([(t["id"], t["label"]) for t in got], [(1, "car")])

    def test_forklift_is_followed_between_slow_looks_and_let_go(self):
        f, tr, names = Forklifts(), Tracker(), []
        for i in range(120):
            t, box = i / 10, (100 + 8 * i, 200, 280 + 8 * i, 400)
            if i % 10 == 5:
                f.tell([box] if i < 60 else [])
            found, rest = f.merge([("truck", 0.5, box)] if i < 60 else [], tr.tracks)
            names.append([o["label"] for o in tr.update(found, t, rest)])
        self.assertIn(["forklift"], names[:20])
        self.assertTrue(all(n == ["forklift"] for n in names[20:60]), names[20:60])
        self.assertEqual(names[-1], [])

    def test_ordinary_truck_stays_a_truck(self):
        f, tr = Forklifts(), Tracker()
        for i in range(40):
            if i % 10 == 5:
                f.tell([])
            found, rest = f.merge([("truck", 0.9, (100, 100, 400, 300))], tr.tracks)
            got = tr.update(found, i / 10, rest)
        self.assertEqual([o["label"] for o in got], ["truck"])


class Book(unittest.TestCase):
    def test_entries_are_kept_counted_and_forgotten(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            b, now = Entries(Path(d)), time.time()
            for name in ("Asha", None, None):
                b.add(1, 2, "Door", "person", "person", name, b"pic", now)
            b.add(1, 3, "Dock", "vehicle", "truck", at=now)
            hours = b.counts(now - 5, now + 5)
            self.assertEqual([sum(hours[1, 2]), sum(hours[1, 3])], [3, 1])
            b.forget_names("Asha")
            self.assertNotIn("Asha", [e["name"] for e in b.latest(now - 5, now + 5)])
            b.forget(1, 2)
            self.assertEqual([e["place"] for e in b.latest(now - 5, now + 5)], ["Dock"])
            b.db.close()


if __name__ == "__main__":
    unittest.main()
