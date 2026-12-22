"""Video recording: a clip for every alert, starting a few seconds before it,
and optional non-stop recording. Old video is deleted to stay within a limit."""
import shutil
import sqlite3
import threading
import time
from collections import deque
from fractions import Fraction

import av
import cv2

FPS = 10
BEFORE, AFTER = 5, 5  # seconds kept around an alert
LONGEST = 120         # one alert clip; someone who stays all day must not fill the disk
PIECE = 60            # length of one non-stop recording file
FREE = 1.5e9          # always leave this much disk space


class Writer:
    """One H.264 mp4 that browsers can play. It is written under a temporary
    name, so a crash never leaves a broken file in the list."""

    def __init__(self, path, size, live):
        self.path, self.part = path, path.with_suffix(".part")
        k = min(1, (1280 if not live else 960) / size[0])
        self.w, self.h = int(size[0] * k) // 2 * 2, int(size[1] * k) // 2 * 2
        self.file = av.open(str(self.part), "w", format="mp4", options={"movflags": "faststart"})
        self.v = self.file.add_stream("libx264", rate=FPS, options={"preset": "veryfast", "crf": "28" if live else "25"})
        cc = self.v.codec_context
        cc.width, cc.height, cc.pix_fmt = self.w, self.h, "yuv420p"
        self.v.time_base = cc.time_base = Fraction(1, 1000)
        cc.thread_count, cc.gop_size = 2, FPS * 2
        self.t0, self.at = None, -1

    def add(self, img, t):
        if self.t0 is None:
            self.t0 = t
        at = int((t - self.t0) * 1000)
        if at <= self.at:
            return
        self.at = at
        if img.shape[1] != self.w or img.shape[0] != self.h:
            img = cv2.resize(img, (self.w, self.h), interpolation=cv2.INTER_AREA)
        f = av.VideoFrame.from_ndarray(img, format="bgr24")
        f.pts, f.time_base = at, Fraction(1, 1000)
        self.file.mux(self.v.encode(f))

    def close(self):
        self.file.mux(self.v.encode())
        self.file.close()
        self.part.replace(self.path)


class Clips:
    """The list of saved videos."""

    def __init__(self, home, limit_gb=3):
        self.dir, self.limit, self.lock = home / "recordings", limit_gb * 1e9, threading.RLock()
        self.dir.mkdir(exist_ok=True)
        for p in self.dir.glob("*.part"):
            p.unlink()
        self.db = sqlite3.connect(home / "clips.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS clips(id INTEGER PRIMARY KEY AUTOINCREMENT, slot INT, camera TEXT,
                           kind TEXT, start REAL, end REAL, size INT DEFAULT 0, keep INT DEFAULT 0)""")
        self.db.execute("DELETE FROM clips WHERE end IS NULL")
        self.db.commit()
        for p in self.dir.glob("*.mp4"):  # a video whose record was lost
            if not self.db.execute("SELECT 1 FROM clips WHERE id=?", (int(p.stem) if p.stem.isdigit() else -1,)).fetchone():
                p.unlink()
        self.refresh()

    def refresh(self):
        with self.lock:
            self.all = [dict(r) for r in self.db.execute("SELECT * FROM clips WHERE end IS NOT NULL ORDER BY start DESC")]

    def begin(self, slot, camera, kind, start):
        with self.lock:
            i = self.db.execute("INSERT INTO clips(slot,camera,kind,start) VALUES(?,?,?,?)", (slot, camera, kind, start)).lastrowid
            self.db.commit()
        return i, self.dir / f"{i}.mp4"

    def finish(self, i, end):
        with self.lock:
            self.db.execute("UPDATE clips SET end=?,size=? WHERE id=?", (end, (self.dir / f"{i}.mp4").stat().st_size, i))
            self.db.commit()
            self.refresh()
        self.tidy()

    def drop(self, i):
        """Delete one video. Returns False when Windows still has it open."""
        for p in (self.dir / f"{i}.mp4", self.dir / f"{i}.jpg"):
            try:
                p.unlink(missing_ok=True)
            except OSError:  # being watched right now; the next tidy tries again
                return False
        with self.lock:
            self.db.execute("DELETE FROM clips WHERE id=?", (i,))
            self.db.commit()
            self.refresh()
        return True

    def keep(self, i, on):
        with self.lock:
            self.db.execute("UPDATE clips SET keep=? WHERE id=?", (int(on), i))
            self.db.commit()
            self.refresh()

    def used(self):
        return sum(c["size"] for c in self.all)

    def tidy(self):
        """Oldest non-stop video goes first, then the oldest alert clips.
        Anything marked Keep is never deleted."""
        with self.lock:
            for c in sorted((c for c in self.all if not c["keep"]), key=lambda c: (c["kind"] == "alert", c["start"])):
                if self.used() <= self.limit and shutil.disk_usage(self.dir).free > FREE:
                    break
                self.drop(c["id"])

    def room(self):
        return shutil.disk_usage(self.dir).free > FREE * 0.8

    def around(self, slot, t):
        """The alert clip that covers moment t on a camera."""
        return next((c["id"] for c in self.all if c["slot"] == slot and c["kind"] == "alert"
                     and c["start"] - 1 <= t <= c["end"]), None)


class Recorder:
    """Records one camera. cam needs: frame, frame_no, live(), slot, name,
    record ("off", "alerts" or "always"), alarm (set while an alert is active)."""

    def __init__(self, cam, clips):
        self.cam, self.clips, self.error = cam, clips, ""
        self.before = deque(maxlen=BEFORE * FPS)
        self.open = {}  # kind -> [id, writer, last time]
        self.quiet, self.spent = 0, False
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def begin(self, kind, img, t):
        i, path = self.clips.begin(self.cam.slot, self.cam.name, kind, t)
        self.open[kind] = [i, Writer(path, (img.shape[1], img.shape[0]), kind == "always"), t]
        return self.open[kind]

    def add(self, kind, img, t):
        self.open[kind][1].add(img, t)
        self.open[kind][2] = t

    def end(self, kind):
        if kind in self.open:
            i, w, t = self.open.pop(kind)
            w.close()
            self.clips.finish(i, t)

    def picture(self, i, img):
        k = 400 / img.shape[1]
        cv2.imwrite(str(self.clips.dir / f"{i}.jpg"), cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA))

    def step(self, img, t):
        c = self.cam
        alarm = c.alarm and c.record != "off"
        if alarm:
            self.quiet = t
        elif t - self.quiet > AFTER:
            self.spent = False
        # An alert clip: a few seconds before, during, and a few seconds after.
        if "alert" in self.open:
            self.add("alert", img, t)
            i, w, _ = self.open["alert"]
            if t - self.quiet > AFTER or t - self.started > LONGEST:
                self.spent = alarm
                self.end("alert")
        elif alarm and not self.spent and self.clips.room():
            old = list(self.before)
            i = self.begin("alert", img, old[0][0] if old else t)[0]
            self.started = t
            self.picture(i, img)
            for at, jpg in old:
                self.add("alert", cv2.imdecode(jpg, cv2.IMREAD_COLOR), at)
            self.add("alert", img, t)
        # Non-stop recording, in one-minute files.
        if "always" in self.open and (c.record != "always" or t - self.piece >= PIECE):
            self.end("always")
        if c.record == "always" and self.clips.room():
            if "always" not in self.open:
                self.picture(self.begin("always", img, t)[0], img)
                self.piece = t
            self.add("always", img, t)
        if c.record == "off":
            self.before.clear()
        else:
            k = min(1, 1280 / img.shape[1])
            small = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img
            self.before.append((t, cv2.imencode(".jpg", small, [1, 88])[1]))

    def run(self):
        last, due = -1, time.time()
        while not self.stop.is_set():
            due = max(due + 1 / FPS, time.time() - 0.5)
            self.stop.wait(max(0, due - time.time()))
            c = self.cam
            img, no = c.frame, c.frame_no
            try:
                if not c.live():
                    self.before.clear()
                    for kind in list(self.open):
                        self.end(kind)
                elif no != last:
                    last = no
                    self.step(img, time.time())
                    self.error = ""
            except Exception as e:  # a failed clip must not stop later ones
                self.error = "Recording failed: " + str(e)
                print(f"[vision] recording {c.name}: {e}", flush=True)
                self.open.clear()
                self.stop.wait(2)
        for kind in list(self.open):
            self.end(kind)
