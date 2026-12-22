"""Who is who. Every person gets one lasting ID instead of repeated pictures.

Faces    finds a face and turns it into numbers (YuNet, MIT, and SFace,
         Apache-2.0; both allow commercial use). Runs on the processor.
People   the people you named, the visitors it numbered, where each may be, and
         time spent per camera. Face data is encrypted for this Windows user.
decide   turns several looks at one tracked person into an identity.
"""
import json
import sqlite3
import threading
import time

import cv2
import numpy as np

import vault

# Measured on the LFW research photos, 50 people enrolled with 3 pictures each,
# also darkened and shrunk to 35 pixels. A single look swings a lot in poor
# light, so identities rest on the average of several. With that average, 0.54
# recognised all 50 and none of 201 strangers; 0.48 let 4 strangers through,
# and SFace's own suggested 0.36 let 26 through.
SURE = 0.54              # average of several looks
SAME, OTHER = 0.48, 0.36  # a single good picture; clearly someone else
GAP = 0.05               # needed lead over the next named person
SMALLEST = 30  # face width in camera pixels; below this too many are missed


class Faces:
    def __init__(self, home):
        self.finder = cv2.FaceDetectorYN.create(str(home / "find.onnx"), "", (320, 320), 0.8)
        self.knower = cv2.FaceRecognizerSF.create(str(home / "know.onnx"), "")
        self.lock = threading.Lock()

    def look(self, img, upper=False):
        """The main face as dict(vec, wide, front, pic), or None. upper: img is
        a whole person, so only the top part can hold their own face."""
        if upper:
            img = img[:max(20, int(min(img.shape[0] * 0.6, img.shape[1] * 1.6)))]
        k = min(4, 640 / max(img.shape[:2]))
        big = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC if k > 1 else cv2.INTER_AREA)
        with self.lock:
            self.finder.setInputSize((big.shape[1], big.shape[0]))
            found = self.finder.detect(big)[1]
            if found is None:
                return None
            mid = big.shape[1] / 2
            off = sorted(found, key=(lambda f: abs(f[0] + f[2] / 2 - mid)) if upper else (lambda f: -f[2] * f[3]))
            if upper and len(off) > 1 and abs(off[1][0] + off[1][2] / 2 - mid) < 1.5 * abs(off[0][0] + off[0][2] / 2 - mid) + 10:
                return None  # two faces close together: not clear whose this is
            f = off[0]
            v = self.knower.feature(self.knower.alignCrop(big, f))[0]
        x, y, w, h = f[:4]
        eyes, nose = (f[4:6] + f[6:8]) / 2, f[8:10]
        apart = max(float(np.hypot(*(f[4:6] - f[6:8]))), 1)
        x0, y0 = int(max(0, x - w * 0.35)), int(max(0, y - h * 0.35))
        pic = big[y0:int(y + h * 1.25), x0:int(x + w * 1.35)]
        s = min(1, 200 / max(pic.shape[:2]))
        return dict(vec=(v / np.linalg.norm(v)).astype(np.float32), wide=float(w / k),
                    front=abs(float(nose[0] - eyes[0])) / apart < 0.35 and apart > 0.3 * w,
                    pic=cv2.imencode(".jpg", cv2.resize(pic, None, fx=s, fy=s, interpolation=cv2.INTER_AREA), [1, 88])[1].tobytes())


class People:
    FORGET = 30  # days until a visitor who was not seen again is deleted
    REPORT = 90  # days that time reports are kept

    def __init__(self, home):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(home / "people.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, role TEXT DEFAULT '',
                known INT, places TEXT, agreed REAL, first REAL, last REAL, slot INT, visits INT DEFAULT 1);
            CREATE TABLE IF NOT EXISTS faces(id INTEGER PRIMARY KEY, person INT, vec BLOB, pic BLOB);
            CREATE TABLE IF NOT EXISTS spent(day TEXT, person INT, slot INT, seconds REAL, phone REAL, first REAL,
                last REAL, PRIMARY KEY(day, person, slot));
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at REAL, person INT, slot INT, kind TEXT, more TEXT);""")
        self.pending, self.improved = {}, {}
        self.forget_old()
        self.load()

    def load(self):
        with self.lock:
            self.all = {r["id"]: dict(r, places=json.loads(r["places"]) if r["places"] else None)
                        for r in self.db.execute("SELECT * FROM people")}
            rows, self.owner, vecs = self.db.execute("SELECT person,vec FROM faces").fetchall(), [], []
            for r in rows:
                try:
                    vecs.append(np.frombuffer(vault.open_bytes(r["vec"]), np.float32))
                    self.owner.append(r["person"])
                except OSError:  # copied from another PC or Windows user
                    pass
            self.bank = np.stack(vecs) if vecs else np.zeros((0, 128), np.float32)

    def scores(self, vec):
        """How alike vec is to each person, best picture first."""
        with self.lock:
            best = {}
            for p, s in zip(self.owner, self.bank @ vec if len(self.bank) else ()):
                best[p] = max(best.get(p, -1), float(s))
            return best

    def match(self, vec, limit=SAME):
        """(id, score) of the closest person, id None when nobody is close
        enough or two named people are about equally close."""
        with self.lock:
            rank = sorted(self.scores(vec).items(), key=lambda t: -t[1])
            if not rank:
                return None, 0.0
            named = [r for r in rank if self.all[r[0]]["known"]]
            if named and named[0][1] >= limit:
                clear = len(named) == 1 or named[0][1] - named[1][1] >= GAP
                return (named[0][0] if clear else None), named[0][1]
            return (rank[0][0] if rank[0][1] >= limit else None), rank[0][1]

    def allowed(self, pid, slot):
        p = self.all.get(pid)
        return bool(p and p["known"] and (p["places"] is None or slot in p["places"]))

    def add(self, name, looks, role="", places=None, known=True, slot=None):
        """looks: [(vec, pic)]. A visitor (known=False) is numbered, not named."""
        now = time.time()
        with self.lock:
            pid = self.db.execute("INSERT INTO people(name,role,known,places,agreed,first,last,slot) VALUES(?,?,?,?,?,?,?,?)",
                                  (name or "", role, int(known), json.dumps(places) if places is not None else None,
                                   now if known else None, now, None if known else now, slot)).lastrowid
            if not known:
                self.db.execute("UPDATE people SET name=? WHERE id=?", (f"Visitor {pid}", pid))
            self.learn(pid, looks)
        return pid

    def learn(self, pid, looks):
        with self.lock:
            for vec, pic in looks:
                self.db.execute("INSERT INTO faces(person,vec,pic) VALUES(?,?,?)",
                                (pid, vault.lock_bytes(vec.tobytes()), vault.lock_bytes(pic)))
            self.db.commit()
            self.load()

    def improve(self, pid, look, vec):
        """Learn someone's face in other light and from other angles while it
        is certain who they are, up to 12 pictures."""
        scores = self.scores(vec)
        own, new = scores.get(pid, 0), self.scores(look["vec"]).get(pid, 0)
        if (own < SURE + 0.03 or not 0.35 < new < 0.62 or not look["front"] or look["wide"] < 45
                or self.owner.count(pid) >= 12 or time.time() - self.improved.get(pid, 0) < 5
                or any(s > OTHER for p, s in scores.items() if p != pid)):
            return False
        self.improved[pid] = time.time()
        self.learn(pid, [(look["vec"], look["pic"])])
        return True

    def change(self, pid, **new):
        """Naming a visitor makes them known. Giving them the name of someone
        already known joins the two."""
        with self.lock:
            if pid not in self.all:
                return None
            if new.get("name"):
                twin = next((p for p in self.all.values() if p["known"] and p["id"] != pid
                             and p["name"].lower() == new["name"].lower()), None)
                if twin:
                    for t in ("faces", "events"):
                        self.db.execute(f"UPDATE {t} SET person=? WHERE person=?", (twin["id"], pid))
                    for r in self.db.execute("SELECT * FROM spent WHERE person=?", (pid,)).fetchall():
                        self._spend(r["day"], twin["id"], r["slot"], r["seconds"], r["phone"], r["first"], r["last"])
                    self.drop(pid)
                    return twin["id"]
            for k, v in new.items():
                if k in ("name", "role", "known", "agreed"):
                    self.db.execute(f"UPDATE people SET {k}=? WHERE id=?", (v, pid))
                elif k == "places":
                    self.db.execute("UPDATE people SET places=? WHERE id=?", (json.dumps(v) if v is not None else None, pid))
            self.db.commit()
            self.load()
            return pid

    def drop(self, pid):
        with self.lock:
            for t in ("faces", "spent", "events"):
                self.db.execute(f"DELETE FROM {t} WHERE person=?", (pid,))
            self.db.execute("DELETE FROM people WHERE id=?", (pid,))
            self.db.commit()
            self.pending = {k: v for k, v in self.pending.items() if k[1] != pid}
            self.load()

    def drop_visitors(self):
        for pid in [p["id"] for p in self.all.values() if not p["known"]]:
            self.drop(pid)

    def forget_old(self):
        with self.lock:
            old = [r[0] for r in self.db.execute("SELECT id FROM people WHERE known=0 AND last<?",
                                                 (time.time() - self.FORGET * 86400,))]
            for t in ("faces", "spent", "events"):
                self.db.executemany(f"DELETE FROM {t} WHERE person=?", [(i,) for i in old])
            self.db.executemany("DELETE FROM people WHERE id=?", [(i,) for i in old])
            cut = time.time() - self.REPORT * 86400
            self.db.execute("DELETE FROM spent WHERE last<?", (cut,))
            self.db.execute("DELETE FROM events WHERE at<?", (cut,))
            self.db.commit()
        if old:
            self.load()

    def pic(self, pid):
        with self.lock:
            r = self.db.execute("SELECT pic FROM faces WHERE person=? ORDER BY id LIMIT 1", (pid,)).fetchone()
        return vault.open_bytes(r[0]) if r else None

    # ---- where and when
    def seen(self, pid, slot, away=600):
        """Note that someone is here now. True when they have just arrived."""
        now = time.time()
        with self.lock:
            p = self.all.get(pid)
            if not p:
                return False
            new = not p["last"] or now - p["last"] > away
            if new or now - p["last"] > 10 or p["slot"] != slot:
                p["visits"] += new and bool(p["last"])
                p["last"], p["slot"] = now, slot
                self.db.execute("UPDATE people SET last=?,slot=?,visits=? WHERE id=?", (now, slot, p["visits"], pid))
                self.db.commit()
            return new

    def event(self, kind, pid, slot, more=""):
        with self.lock:
            self.db.execute("INSERT INTO events(at,person,slot,kind,more) VALUES(?,?,?,?,?)", (time.time(), pid, slot, kind, more))
            self.db.commit()

    def events(self, top=60):
        with self.lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (top,))]
        return [dict(r, name=self.all[r["person"]]["name"], known=self.all[r["person"]]["known"])
                for r in rows if r["person"] in self.all]

    def spend(self, pid, slot, seconds, phone):
        """Add time to the report. Kept in memory and written now and then."""
        with self.lock:
            now = time.time()
            r = self.pending.setdefault((time.strftime("%Y-%m-%d"), pid, slot), [0, 0, now, now])
            r[0] += seconds
            r[1] += phone
            r[3] = now

    def _spend(self, day, pid, slot, seconds, phone, first, last):
        self.db.execute("""INSERT INTO spent VALUES(?,?,?,?,?,?,?) ON CONFLICT(day,person,slot) DO UPDATE SET
            seconds=seconds+excluded.seconds, phone=phone+excluded.phone, first=min(first,excluded.first),
            last=max(last,excluded.last)""", (day, pid, slot, seconds, phone, first, last))

    def flush(self):
        with self.lock:
            for (day, pid, slot), r in self.pending.items():
                if pid in self.all:
                    self._spend(day, pid, slot, *r)
            self.pending = {}
            self.db.commit()

    def report(self, day):
        self.flush()
        with self.lock:
            rows = self.db.execute("SELECT * FROM spent WHERE day=?", (day,)).fetchall()
        out = {}
        for r in rows:
            p = self.all.get(r["person"])
            if not p or not p["known"]:
                continue
            o = out.setdefault(p["id"], dict(id=p["id"], name=p["name"], role=p["role"], seconds=0, phone=0,
                                             first=r["first"], last=r["last"], places={}))
            o["seconds"] += r["seconds"]
            o["phone"] += r["phone"]
            o["first"], o["last"] = min(o["first"], r["first"]), max(o["last"], r["last"])
            o["places"][r["slot"]] = round(r["seconds"])
        return sorted(out.values(), key=lambda o: o["name"].lower())


def average(looks):
    v = np.mean([l["vec"] for l in looks], 0)
    return v / max(float(np.linalg.norm(v)), 1e-6)


def decide(track, look, people, slot, number_visitors=True):
    """Add one look at a tracked person's face. Sets track["pid"] once sure,
    and track["maybe"] to someone named it could be. Returns "visitor" when a
    new visitor was numbered."""
    if look["wide"] < SMALLEST:
        return None
    looks = track.setdefault("looks", [])
    looks.append(look)
    del looks[:-10]
    now = track.get("pid")
    if now is not None and now not in people.all:  # deleted meanwhile
        now = track["pid"] = None
    if now is not None:
        # Two people can swap places while crossing, so keep checking.
        if len(looks) >= 4 and people.scores(average(looks[-4:])).get(now, 0) < 0.3:
            track["pid"] = None
            del looks[:-4]
        else:
            people.improve(now, look, average(looks))
        return None
    if len(looks) < 2:
        return None
    vec = average(looks)
    pid, score = people.match(vec, SURE)
    if pid is not None and (len(looks) >= 3 or score >= 0.62):
        track["pid"], track["maybe"] = pid, None
        return None
    near = max(people.scores(vec).items(), key=lambda t: t[1], default=(None, 0))
    track["maybe"] = near[0] if near[1] >= OTHER and people.all[near[0]]["known"] else None
    clear = [l for l in looks if l["front"]]
    if number_visitors and len(clear) >= 5 and near[1] < OTHER:
        mid = average(clear)
        if min(float(l["vec"] @ mid) for l in clear) < 0.5:
            return None  # the looks do not agree with each other
        best = sorted(clear, key=lambda l: -l["wide"])
        track["pid"] = people.add(None, [(l["vec"], l["pic"]) for l in best[:3]], known=False, slot=slot)
        return "visitor"
    return None
