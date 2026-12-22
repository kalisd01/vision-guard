"""Named areas in a camera's picture: what each one watches and what it does.

An area works in one of three ways:
  alarm  a red alert when something is where it must not be
  log    every entry is counted and written down, without an alarm
  empty  a red alert when nobody has been there for a while

Run this file to write the engine's rules again after changing MAX or SLOTS."""
import re
import threading
import time
import sqlite3
from pathlib import Path

import cv2
import numpy as np

from detector import ANIMALS, VEHICLES, iou

SLOTS, MAX = 16, 6  # cameras, and areas per camera; the engine has rules for each
FULL = [[0, 0], [1, 0], [1, 1], [0, 1]]
KINDS = {"person": "People", "vehicle": "Vehicles", "forklift": "Forklifts", "animal": "Animals"}
MODES = ("alarm", "log", "empty")
BASE = dict(name="Restricted area", points=FULL, what=["person"], mode="alarm", touch="body", who="strangers", hours=None,
            dwell=0, together=False, inward=False, ambulance=False, tell=False, on=True)
PULSE = 8  # a vehicle that arrives raises an alert this long, then may stay parked


def kind_of(label):
    return label if label in ("person", "forklift") else "vehicle" if label in VEHICLES else "animal" if label in ANIMALS else None


def within(hours, now=None):
    """True inside a daily period such as ["22:00", "06:00"]; None is all day."""
    if not hours:
        return True
    now, (a, b) = now or time.strftime("%H:%M"), hours
    return a <= now < b if a < b else now >= a or now < b


def cover(shapes, box, shape):
    """How much of box (0 to 1) lies inside the drawn shapes."""
    h, w = shape[:2]
    k = 320 / w
    m = np.zeros((max(1, int(h * k)), 320), np.uint8)
    for z in shapes:
        cv2.fillPoly(m, [(np.array(z) * [320, m.shape[0]]).astype(np.int32)], 1)
    x0, y0, x1, y1 = (int(v * k) for v in box)
    part = m[max(0, y0):max(y1, y0 + 1), max(0, x0):max(x1, x0 + 1)]
    return float(part.mean()) if part.size else 0.0


def feet(points, box, shape):
    """The middle of the bottom edge, where something stands on the floor."""
    h, w = shape[:2]
    poly = (np.array(points) * [w, h]).astype(np.float32)
    return cv2.pointPolygonTest(poly, (float((box[0] + box[2]) / 2), float(box[3]) - 0.02 * h), False) >= 0


def standing(points, box, shape):
    """Any of three is enough: part of the body is inside, the feet are inside,
    or the person fills most of a narrow area."""
    if cover([points], box, shape) >= 0.15 or feet(points, box, shape):
        return True
    h, w = shape[:2]
    x0, y0, x1, y1 = box
    m = np.zeros((180, 320), np.uint8)
    cv2.fillPoly(m, [(np.array(points) * [320, 180]).astype(np.int32)], 1)
    part = m[max(0, int(y0 / h * 180)):int(y1 / h * 180) + 1, max(0, int(x0 / w * 320)):int(x1 / w * 320) + 1]
    return bool(m.any() and part.sum() >= 0.4 * m.sum())


def shape_of(points):
    z = [[float(x), float(y)] for x, y in points]
    if not 3 <= len(z) <= 20 or not all(-0.01 <= v <= 1.01 for p in z for v in p):
        raise ValueError("a shape needs 3 to 20 corners inside the picture")
    return [[min(1, max(0, v)) for v in p] for p in z]


def clean(d, old=None):
    """Settings from the page, checked. Raises ValueError before anything changes."""
    c = dict(BASE, **(old or {}))
    if "name" in d:
        c["name"] = re.sub(r"\s+", " ", str(d["name"])).strip()[:40] or c["name"]
    if "points" in d:
        c["points"] = shape_of(d["points"])
    if "what" in d:
        c["what"] = [k for k in KINDS if k in d["what"]]
    for key, allowed in (("mode", MODES), ("touch", ("body", "feet")), ("who", ("strangers", "everyone"))):
        if key in d:
            if d[key] not in allowed:
                raise ValueError(key)
            c[key] = d[key]
    if "hours" in d:
        v = d["hours"] or None
        if v and not (len(v) == 2 and v[0] != v[1] and all(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(x)) for x in v)):
            raise ValueError("hours")
        c["hours"] = v and [str(x) for x in v]
    if "dwell" in d:
        c["dwell"] = min(28800, max(0, int(d["dwell"])))
    for key in ("together", "inward", "ambulance", "tell", "on"):
        if key in d:
            c[key] = bool(d[key])
    if c["mode"] == "empty":
        c["what"], c["dwell"] = ["person"], max(10, c["dwell"])
    if c["together"]:
        c["what"] = [k for k in KINDS if k in c["what"] or k == "person"]
        if not {"vehicle", "forklift"} & set(c["what"]):
            c["what"].append("forklift")
    if not c["what"]:
        raise ValueError("choose what to watch for")
    return {k: c[k] for k in BASE}


def middle(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


class Area:
    """One area of one camera. step() is called for every checked picture."""

    def __init__(self, i, cfg):
        self.id, self.c = i, cfg
        self.reset()

    def reset(self):
        self.inside, self.outside, self.gone = {}, set(), []
        self.pulse, self.since, self.begun = 0, None, None
        self.now, self.bad, self.why, self.wrong = {}, dict(person=0, thing=0), "", []

    def idle(self):
        """No picture: nothing may be left standing from before."""
        entries = self.inside, self.gone
        self.reset()
        self.inside, self.gone = entries

    def guarding(self, clock=None):
        return self.c["on"] and within(self.c["hours"], clock)

    def was_here(self, kind, box, t):
        """Did this thing only get a new number? A parked car that was hidden for
        a while, or a person the tracker lost for a moment, has not just come in."""
        self.gone = [g for g in self.gone if t - g["last"] < (600 if g["kind"] == "vehicle" else 3)]
        for g in self.gone:
            size = max(g["box"][2] - g["box"][0], g["box"][3] - g["box"][1])
            (ax, ay), (bx, by) = middle(g["box"]), middle(box)
            near = t - g["last"] < 3 and abs(ax - bx) + abs(ay - by) < 0.8 * size
            if g["kind"] == kind and (near or (kind == "vehicle" and iou(g["box"], box) > 0.6)):
                self.gone.remove(g)
                return g
        return None

    def step(self, things, t, shape, clock=None):
        """things: dicts with id, label, box and, for people, name, fine (may be
        here) and checking (not sure yet who it is). Returns new entries."""
        c, guard, entries = self.c, self.guarding(clock), []
        self.begun = self.begun or t
        hit = feet if c["touch"] == "feet" else standing
        here, ids = [], {o["id"] for o in things}

        def count(e):
            """Write the entry down once it is certain, or when it is over."""
            if e["seen"] >= 2 and e["last"] - e["first"] >= 0.5 and not e["told"]:
                e["told"] = True
                if e["due"] and not e["old"] and (e["came"] or not c["inward"]):
                    entries.append(e["row"])
        for i in [i for i in self.inside if i not in ids]:
            count(self.inside[i])
            self.gone.append(self.inside.pop(i))
        self.outside &= ids
        for o in things:
            kind = kind_of(o["label"])
            if kind not in c["what"]:
                continue
            e = self.inside.get(o["id"])
            if hit(c["points"], o["box"], shape):
                if not e:
                    e = self.inside[o["id"]] = self.was_here(kind, o["box"], t) or dict(
                        kind=kind, first=t, seen=0, came=o["id"] in self.outside, told=False,
                        # Whatever is there when watching starts did not just enter.
                        old=t - self.begun < 3 and o["id"] not in self.outside)
                e.update(last=t, box=o["box"], seen=e["seen"] + 1, due=guard,
                         row=dict(kind=kind, label=o.get("title") or o["label"], name=o.get("name"), box=o["box"], id=o["id"]))
                if not o.get("checking"):  # else the name is known in a moment
                    count(e)
                here.append((o, e, kind))
            else:
                self.outside.add(o["id"])
                if e and t - e["last"] > 1.5:
                    count(e)
                    del self.inside[o["id"]]
        self.now = {k: sum(kind == k for _, _, kind in here) for k in c["what"]}
        self.judge(here, guard, t)
        return entries

    def judge(self, here, guard, t):
        c, bad, why = self.c, dict(person=0, thing=0), []
        self.wrong = []
        if c["mode"] == "empty":
            if not guard or here:
                self.since = None
            else:
                self.since = self.since or t
                bad["thing"] = int(t - self.since >= c["dwell"])
            self.bad = bad
            self.why = ("Outside the set hours." if not guard else "Somebody is here." if here else "Nobody is here. Alert." if bad["thing"]
                        else f"Nobody is here. Alert in {ago(c['dwell'] - (t - self.since))}.")
            return
        machines = [o["box"] for o, _, k in here if k in ("vehicle", "forklift")]
        walkers = [o for o, _, k in here if k == "person" and not any(
            b[0] <= middle(o["box"])[0] <= b[2] and b[1] <= middle(o["box"])[1] <= b[3] for b in machines)]
        ready = not c["together"] or (machines and walkers)
        for o, e, kind in here:
            who, wait = o.get("name") or dict(person="Someone", forklift="A forklift", animal="An animal").get(kind, "A vehicle"), c["dwell"] - (t - e["first"])
            if c["mode"] == "log":
                continue
            if kind == "person" and c["who"] == "strangers" and not c["together"]:
                if o.get("fine"):
                    why.append((4, f"{who} is allowed here, so no alert."))
                    continue
                if o.get("checking"):
                    why.append((2, "Checking who this is…"))
                    continue
            if not guard:
                why.append((3, "Outside the set hours, so no alert."))
            elif not ready:
                why.append((3, "No person and machine together, so no alert."))
            elif wait > 0:
                why.append((1, f"{who} is here. Alert in {ago(wait)} if they stay."))
            elif kind in ("vehicle", "forklift") and not c["together"]:
                if not e["old"] and "alerted" not in e:
                    e["alerted"] = t
                    self.pulse = t + PULSE
                if t < e.get("alerted", -99) + PULSE:
                    self.wrong.append(o["id"])
                    why.append((0, f"{who} came in. Alert."))
                else:
                    why.append((3, f"{who} has been here since {time.strftime('%H:%M', time.localtime(e['first']))}."))
            else:
                self.wrong.append(o["id"])
                # A person and a machine together are one danger, so one alert.
                bad["person" if kind == "person" or c["together"] else "thing"] += 1
                why.append((0, "A person and a machine are here together. Alert." if c["together"] else f"{who} is here. Alert."))
        if guard and c["mode"] == "alarm" and t < self.pulse:
            bad["thing"] += 1
        self.bad = bad
        self.why = min(why)[1] if why else "Alerts are off." if not c["on"] else "Outside the set hours." if not guard else ""


def ago(s):
    s = max(1, round(s))
    return f"{s} s" if s < 90 else f"{round(s / 60)} min"


class Entries:
    """Who and what came into each area, for 90 days; pictures for the newest 3,000."""

    def __init__(self, home):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(home / "entries.db", check_same_thread=False)
        self.db.executescript("""PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY, at REAL, slot INT, area INT, place TEXT, kind TEXT, label TEXT, name TEXT, pic BLOB);
            CREATE INDEX IF NOT EXISTS entry_at ON entries(at);""")

    def add(self, slot, area, place, kind, label, name=None, pic=None, at=None):
        with self.lock:
            i = self.db.execute("INSERT INTO entries(at,slot,area,place,kind,label,name,pic) VALUES(?,?,?,?,?,?,?,?)",
                                (at or time.time(), slot, area, place, kind, label, name, pic)).lastrowid
            if i % 200 == 0:
                self.db.execute("DELETE FROM entries WHERE at<?", (time.time() - 90 * 86400,))
                self.db.execute("UPDATE entries SET pic=NULL WHERE pic IS NOT NULL AND id<=?", (i - 3000,))
            self.db.commit()
        return i

    def latest(self, since, until, slot=None, area=None, top=100):
        with self.lock:
            rows = self.db.execute("""SELECT id,at,slot,area,place,kind,label,name,pic IS NOT NULL FROM entries WHERE at>=? AND at<?
                AND (? IS NULL OR slot=?) AND (? IS NULL OR area=?) ORDER BY at DESC LIMIT ?""", (since, until, slot, slot, area, area, top)).fetchall()
        return [dict(zip(("id", "at", "slot", "area", "place", "kind", "label", "name", "pic"), r)) for r in rows]

    def counts(self, since, until):
        """{(slot, area): entries in each hour of the day}"""
        out = {}
        with self.lock:
            rows = self.db.execute("SELECT slot,area,CAST(strftime('%H',at,'unixepoch','localtime') AS INT),COUNT(*) FROM entries WHERE at>=? AND at<? GROUP BY 1,2,3", (since, until))
            for slot, area, hour, n in rows:
                out.setdefault((slot, area), [0] * 24)[hour] = n
        return out

    def pic(self, i):
        with self.lock:
            r = self.db.execute("SELECT pic FROM entries WHERE id=?", (i,)).fetchone()
        return r and r[0]

    def forget(self, slot, area=None):
        """A removed area's number is used again, so its history must go."""
        with self.lock:
            self.db.execute("DELETE FROM entries WHERE slot=? AND (? IS NULL OR area=?)", (slot, area, area))
            self.db.commit()

    def forget_names(self, name):
        with self.lock:
            self.db.execute("UPDATE entries SET name=NULL, pic=NULL WHERE name=?", (name,))
            self.db.commit()


# ---------------------------------------------------------------- ready-made setups
NIGHT = ["20:00", "07:00"]


def ready(key, trade, title, draw, **cfg):
    return dict(key=key, trade=trade, title=title, draw=draw, area=clean(dict(dict(name=title), **cfg)))


PRESETS = [
    ready("mall-entrance", "Mall and shop", "Entrance", "Draw the floor just inside the door, not the walkway in front of it.", mode="log", touch="feet", inward=True),
    ready("mall-staff", "Mall and shop", "Staff area", "Draw the whole doorway or floor of the staff area."),
    ready("mall-counter", "Mall and shop", "Cash counter", "Draw the floor around the counter.", mode="log", touch="feet"),
    ready("mall-parking", "Mall and shop", "Reserved parking", "Draw only the reserved spaces, not the lane in front.", what=["vehicle"], touch="feet"),
    ready("factory-machine", "Factory", "Machinery zone", "Draw the machine and the floor around it.", who="everyone"),
    ready("factory-presence", "Factory", "Production section", "Draw the floor of one section. Add one area for each section.", mode="log", touch="feet"),
    ready("factory-forklift", "Factory", "Forklift route", "Draw the floor where forklifts drive.", what=["forklift"], mode="log", touch="feet"),
    ready("factory-boundary", "Factory", "Safety boundary", "Draw the floor behind the safety line.", who="everyone", touch="feet"),
    ready("store-dock", "Warehouse", "Loading dock", "Draw the dock only, not the road beside it.", what=["vehicle"], mode="log", touch="feet"),
    ready("store-night", "Warehouse", "Warehouse at night", "Draw the floor, or keep the whole picture. Then check the hours.", hours=NIGHT),
    ready("store-mixed", "Warehouse", "Forklifts and workers", "Draw the floor that both use. It alerts when a person on foot and a forklift are in it together.",
          what=["person", "forklift"], touch="feet", together=True),
    ready("store-racks", "Warehouse", "Valuable storage", "Draw the floor in front of the racks."),
    ready("care-emergency", "Hospital", "Emergency entrance", "Draw the floor at the entrance, not the corridor.", mode="log", touch="feet"),
    ready("care-room", "Hospital", "Medicine or equipment room", "Draw the doorway or the whole room."),
    ready("care-corridor", "Hospital", "Corridor section", "Draw the part that matters. Use Ignore an area for doors, screens and mirrors.", mode="log", touch="feet"),
    ready("care-ambulance", "Hospital", "Ambulance entrance", "Draw the ground where ambulances stop.", what=["vehicle"], mode="log", touch="feet", ambulance=True, tell=True),
    ready("office-reception", "Office", "Reception", "Draw the floor inside the door, not the pavement outside.", mode="log", touch="feet", inward=True),
    ready("office-server", "Office", "Server room", "Draw the doorway or the whole room. Allow your IT staff on the People screen."),
    ready("office-night", "Office", "Office after hours", "Draw the floor, or keep the whole picture. Then check the hours.", hours=NIGHT),
    ready("office-parking", "Office", "Office parking", "Draw only the reserved spaces.", what=["vehicle"], touch="feet"),
    ready("any-empty", "Any place", "Must not be empty", "Draw where someone should always be, such as a guard post or a till.", name="Guard post", mode="empty", dwell=300, touch="feet"),
]


# ---------------------------------------------------------------- engine rules
def rules():
    out = []
    for n in range(1, SLOTS + 1):
        for a in range(1, MAX + 1):
            for obj, level in (("person", "critical"), ("thing", "warning")):
                out.append(f'  - {{ id: cam{n}_a{a}_{obj}, name: "Camera {n}, area {a}: {obj}", type: restricted_zone, camera: cam{n}, zone: cam{n}_a{a}, '
                           f'object: {obj}, trigger_after: 0.5, clear_after: 3, severity: {level} }}')
        out.append(f'  - {{ id: cam{n}_offline, name: "Camera {n}: offline", type: classification, camera: cam{n}, model: stream, bad_states: [offline], '
                   'good_states: [online], trigger_after: 10, clear_after: 2, severity: critical }')
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    f = Path(__file__).with_name("engine.yml")
    f.write_text(f.read_text(encoding="utf-8").split("rules:\n")[0] + "rules:\n" + rules(), encoding="utf-8", newline="\n")
    print("engine.yml written")
