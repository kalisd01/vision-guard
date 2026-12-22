"""Fast checks without a camera, models or graphics card:
python -m unittest discover -s local/vision"""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import vault
from detector import Look, Motion, Tracker
from people import People, decide
from recorder import Clips, Recorder, Writer


def walk(speed, fps, **kw):
    """Seconds until someone crossing the view is first counted."""
    t = Tracker(**kw)
    for i in range(int(1200 / speed * fps)):
        x = i / fps * speed
        if t.update([("person", 0.85, (x, 200, x + 60, 380))], i / fps):
            return i / fps


class Tracking(unittest.TestCase):
    def test_runner_is_counted_even_at_one_check_a_second(self):
        for fps in (10, 5, 2.5, 1):
            self.assertLessEqual(walk(400, fps) or 99, 1, fps)

    def test_one_frame_mistake_is_not_counted(self):
        t = Tracker()
        seen = [t.update([("person", 0.9, (0, 0, 50, 150))] if i == 3 else [], i / 10) for i in range(20)]
        self.assertFalse(any(seen))

    def test_weak_guess_never_counts(self):
        t = Tracker()
        self.assertFalse(any(t.update([("person", 0.55, (0, 0, 50, 150))], i / 10) for i in range(50)))

    def test_two_people_passing_keep_their_own_ids(self):
        t = Tracker()
        for i in range(30):
            out = t.update([("person", 0.9, (i * 20, 100, i * 20 + 60, 280)),
                            ("person", 0.9, (600 - i * 20, 420, 660 - i * 20, 600))], i / 10)
        self.assertEqual(sorted(o["id"] for o in out), [1, 2])

    def test_person_who_left_a_still_picture_is_dropped(self):
        t = Tracker()
        for i in range(5):
            t.update([("person", 0.9, (0, 0, 50, 150))], i / 10)
        now, left = 0.5, None
        for _ in range(8):  # nothing moves; one real check a second finds nobody
            now += 0.5
            t.still(now)
            now += 0.5
            if not t.update([], now):
                left = now
                break
        self.assertIsNotNone(left)
        self.assertLess(left, 5)


class Looking(unittest.TestCase):
    def test_far_person_seen_only_close_up_is_placed_correctly(self):
        img = np.zeros((1080, 1920, 3), np.uint8)
        img[500:560, 1500:1520] = 255

        def detect(im, conf):
            ys, xs = np.nonzero(im[:, :, 0])
            return [("person", 0.9, (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))] if im.shape[1] < 1000 else []
        found, _ = Look()(detect, img, [(1490, 490, 1530, 570)])
        self.assertEqual([tuple(map(int, f[2])) for f in found], [(1500, 500, 1520, 560)])

    def test_every_far_spot_gets_its_turn(self):
        look, seen = Look(), set()
        moved = [(50, 50, 90, 130), (900, 500, 940, 580), (1800, 900, 1840, 980)]
        for _ in range(6):
            look(lambda im, conf: seen.add((im.shape, im.__array_interface__["data"][0])) or [], np.zeros((1080, 1920, 3), np.uint8), moved)
        self.assertEqual(len(seen), 4)  # the whole view and three close-ups

    def test_parrot_on_a_shoulder_is_followed_and_let_go(self):
        look, tr, img, there, looks = Look(), Tracker(), np.zeros((720, 1280, 3), np.uint8), True, []

        def detect(im, conf):
            if im.shape[1] == 1280:
                return [("person", 0.9, (400, 200, 700, 700))]
            looks.append(1)
            return [("bird", 0.9, (30, 60, 90, 130))] if there else []
        seen = []
        for i in range(80):
            there = i < 40
            found, skipped = look(detect, img, (), tr.tracks, now=100 + i / 10)
            seen.append("bird" in [t["label"] for t in tr.update(found, 100 + i / 10, skipped)])
        self.assertLessEqual(seen.index(True), 7)       # within 0.7 s
        self.assertTrue(all(seen[7:40]))                # no flicker between looks
        self.assertFalse(any(seen[65:]))                # gone soon after it left
        self.assertLessEqual(len(looks), 14)            # not in every check

    def test_motion(self):
        m, a = Motion(), np.zeros((720, 1280, 3), np.uint8)
        m(a)
        self.assertEqual(m(a), [])
        b = a.copy()
        b[300:400, 600:650] = 255
        (x0, y0, x1, y1), = m(b)
        self.assertTrue(x0 <= 600 and y0 <= 300 and x1 >= 650 and y1 >= 400)


class Recording(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.clips = Clips(self.home)

    def tearDown(self):
        self.clips.db.close()
        self.tmp.cleanup()

    def camera(self, **kw):
        c = SimpleNamespace(slot=1, name="Gate", record="alerts", alarm=False, frame=None, frame_no=0, live=lambda: False)
        c.__dict__.update(kw)
        r = Recorder(c, self.clips)
        r.stop.set()
        r.thread.join()  # the test drives it by hand
        return c, r

    def play(self, c, r, seconds, alarm, t=1000.0):
        img = np.random.default_rng(1).integers(0, 255, (360, 640, 3), np.uint8)
        for i in range(int(seconds * 10)):
            at = i / 10
            c.alarm = alarm[0] <= at < alarm[1]
            r.step(img, t + at)
        for kind in list(r.open):
            r.end(kind)

    def test_alert_clip_has_before_and_after(self):
        c, r = self.camera()
        self.play(c, r, 30, (10, 13))
        clip, = self.clips.all
        self.assertAlmostEqual(clip["start"], 1005, delta=0.3)
        self.assertAlmostEqual(clip["end"], 1018, delta=0.4)
        with av.open(str(self.clips.dir / f"{clip['id']}.mp4")) as f:
            self.assertEqual(f.streams.video[0].codec_context.name, "h264")
            self.assertAlmostEqual(f.duration / 1e6, 13, delta=0.6)
        self.assertEqual(self.clips.around(1, 1010.5), clip["id"])

    def test_someone_who_stays_gives_one_limited_clip(self):
        c, r = self.camera()
        self.play(c, r, 200, (10, 200))
        self.assertEqual(len(self.clips.all), 1)
        self.assertLess(self.clips.all[0]["end"] - self.clips.all[0]["start"], 130)

    def test_nothing_is_saved_when_recording_is_off(self):
        c, r = self.camera(record="off")
        self.play(c, r, 20, (5, 10))
        self.assertEqual(self.clips.all, [])

    def test_non_stop_makes_one_minute_files(self):
        c, r = self.camera(record="always")
        self.play(c, r, 130, (999, 999))
        self.assertEqual([k["kind"] for k in self.clips.all], ["always"] * 3)

    def fake(self, kind, start, size, keep=0):
        i, p = self.clips.begin(1, "Gate", kind, start)
        p.write_bytes(b"0" * size)
        self.clips.finish(i, start + 1)
        if keep:
            self.clips.keep(i, True)
        return i

    def test_full_disk_limit_drops_non_stop_first_and_never_kept(self):
        kept, alert = self.fake("always", 1, 400, 1), self.fake("alert", 2, 400)
        self.fake("always", 3, 400)
        self.clips.limit = 900
        self.clips.tidy()
        self.assertEqual({c["id"] for c in self.clips.all}, {kept, alert})

    def test_crash_leftovers_are_cleaned_up(self):
        i, p = self.clips.begin(1, "Gate", "alert", 1)
        p.with_suffix(".part").write_bytes(b"half")
        self.clips.db.close()
        self.clips = Clips(self.home)
        self.assertEqual((self.clips.all, list(self.clips.dir.iterdir())), ([], []))

    def test_eight_cameras_can_record_at_once(self):
        img, problems = np.zeros((720, 1280, 3), np.uint8), []

        def one(n):
            try:
                w = Writer(self.home / f"{n}.mp4", (1280, 720), False)
                for i in range(20):
                    w.add(img, i / 10)
                w.close()
            except Exception as e:
                problems.append(e)
        jobs = [threading.Thread(target=one, args=(n,)) for n in range(8)]
        [j.start() for j in jobs]
        [j.join() for j in jobs]
        self.assertEqual(problems, [])


class Passwords(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_password_is_unreadable_but_comes_back(self):
        url = "rtsp://admin:secret@10.0.0.5/x"
        kept = vault.lock(url)
        self.assertNotIn("secret", kept)
        self.assertEqual(vault.unlock(kept), url)


class Knowing(unittest.TestCase):
    """People logic, with made-up face numbers instead of real faces."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.people = People(self.home)
        self.rng = np.random.default_rng(0)

    def tearDown(self):
        self.people.db.close()
        self.tmp.cleanup()

    def face(self):
        v = self.rng.normal(size=128).astype(np.float32)
        return v / np.linalg.norm(v)

    def look(self, face, wide=80, front=True):
        v = face + self.face() * 0.5  # a slightly different picture of the same face
        return dict(vec=(v / np.linalg.norm(v)).astype(np.float32), wide=wide, front=front, pic=b"pic")

    def test_known_person_needs_two_looks_and_is_allowed_only_in_their_places(self):
        ravi = self.face()
        pid = self.people.add("Ravi", [(ravi, b"p")], places=[1])
        t = {}
        decide(t, self.look(ravi), self.people, 1)
        first = t.get("pid")
        decide(t, self.look(ravi), self.people, 1)
        self.assertEqual((t["pid"], self.people.allowed(pid, 1), self.people.allowed(pid, 2)), (pid, True, False), first)

    def test_stranger_gets_one_id_that_lasts(self):
        who, ids = self.face(), set()
        for _ in range(3):  # three visits
            t = {}
            for _ in range(6):
                decide(t, self.look(who), self.people, 1)
            ids.add(t["pid"])
        self.assertEqual(len(ids), 1)
        self.assertFalse(self.people.allowed(ids.pop(), 1))

    def test_small_or_turned_faces_never_create_visitors(self):
        for kw in (dict(wide=20), dict(front=False)):
            t = {}
            for _ in range(12):
                decide(t, self.look(self.face(), **kw), self.people, 1)
            self.assertIsNone(t.get("pid"))
        self.assertEqual(self.people.all, {})

    def test_swapped_identity_is_corrected(self):
        ravi, other = self.face(), self.face()
        self.people.add("Ravi", [(ravi, b"p")])
        t = {}
        for _ in range(3):
            decide(t, self.look(ravi), self.people, 1)
        self.assertIsNotNone(t["pid"])
        for _ in range(4):
            decide(t, self.look(other), self.people, 1, number_visitors=False)
        self.assertIsNone(t["pid"])

    def test_poor_single_looks_still_add_up_to_the_right_person(self):
        ravi = self.face()
        pid, t = self.people.add("Ravi", [(ravi, b"p")]), {}
        for _ in range(8):  # each look on its own is only about 0.45 alike
            v = ravi + self.face() * 2
            decide(t, dict(vec=v / np.linalg.norm(v), wide=80, front=True, pic=b"p"), self.people, 1)
        self.assertEqual(t["pid"], pid)

    def test_naming_a_visitor_as_someone_known_joins_them(self):
        a = self.people.add("Asha", [(self.face(), b"p")])
        v = self.people.add(None, [(self.face(), b"p")], known=False)
        self.people.spend(v, 1, 60, 5)
        self.people.flush()
        self.assertEqual(self.people.change(v, name="asha", known=1), a)
        self.assertEqual((list(self.people.all), self.people.owner), ([a], [a, a]))
        self.assertEqual(round(self.people.report(time.strftime("%Y-%m-%d"))[0]["seconds"]), 60)

    def test_deleting_someone_leaves_nothing(self):
        pid = self.people.add("Asha", [(self.face(), b"p")])
        self.people.event("arrived", pid, 1)
        self.people.spend(pid, 1, 60, 0)
        self.people.flush()
        self.people.drop(pid)
        left = [self.people.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("people", "faces", "spent", "events")]
        self.assertEqual(left, [0, 0, 0, 0])

    def test_old_visitors_are_forgotten_but_known_people_stay(self):
        a = self.people.add("Asha", [(self.face(), b"p")])
        self.people.add(None, [(self.face(), b"p")], known=False)
        self.people.db.execute("UPDATE people SET last=1")
        self.people.db.commit()
        self.people.forget_old()
        self.assertEqual(list(self.people.all), [a])

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_face_data_is_unreadable_on_disk(self):
        f = self.face()
        self.people.add("Asha", [(f, b"SECRETPICTURE")])
        self.people.db.commit()
        raw = (self.home / "people.db").read_bytes()
        self.assertNotIn(b"SECRETPICTURE", raw)
        self.assertNotIn(f.tobytes(), raw)


if __name__ == "__main__":
    unittest.main()
