"""Arivien live screen: webcams and CCTV streams, local AI detection, zones and
alerts. Detections go to the Arivien engine over MQTT, which owns the alerts.
Serves http://127.0.0.1:8090 on this computer only."""
import argparse
import base64
import json
import os
import queue
import io
import re
import secrets
import shutil
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|timeout;8000000")
import cv2
import numpy as np
import paho.mqtt.client as mqtt
import segno
from flask import Flask, Response, abort, jsonify, request, send_from_directory
from waitress import serve

from brain import Clip, Memory, MiniCPM
from detector import ANIMALS, Detector, Look, Motion, Tracker
from people import Faces, People, decide
from recorder import Clips, Recorder
from doors import KINDS as LOCKS, Doors
from phone import Phone
from net import BRANDS, HomeAssistant, Pictures, Trouble, connect, describe as rtsp_check, find_cameras
from problems import PROBLEMS, SECTIONS
import health
import vault

HERE = Path(__file__).parent
SLOTS = 16  # cameras; must match engine.yml
ap = argparse.ArgumentParser()
ap.add_argument("--home", type=Path, default=Path.home() / "arivien-webcam")
ap.add_argument("--model", type=Path)
ap.add_argument("--port", type=int, default=8090)
ap.add_argument("--engine", default="http://127.0.0.1:8080")
ap.add_argument("--cpu", action="store_true")
args = ap.parse_args()
sys.stdout = sys.stderr = health.Log(args.home / "logs", sys.stdout)
CONFIG = args.home / "cameras.json"
SETTINGS = args.home / "settings.json"
SNAPS = args.home / "snapshots"
SNAPS.mkdir(parents=True, exist_ok=True)
VEHICLES = {"bicycle", "car", "motorcycle", "bus", "truck"}
FULL = [[0, 0], [1, 0], [1, 1], [0, 1]]
lock = threading.RLock()

# ---------------------------------------------------------------- MQTT
sent = {}
watch = dict(ok=True, beat=time.time())  # is detection really running?
bus = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="arivien-vision")
bus.will_set("frigate/available", "offline", qos=1, retain=True)


def on_connect(c, *_):
    c.subscribe("frigate/onConnect")
    c.publish("frigate/available", "online" if watch["ok"] else "offline", qos=1, retain=True)
    sent.clear()


bus.on_connect = on_connect
bus.on_message = lambda *_: sent.clear()


def publish(topic, value):
    if bus.is_connected() and sent.get(topic) != value:
        sent[topic] = value
        bus.publish("frigate/" + topic, str(value), qos=1)


# ---------------------------------------------------------------- recognition
clip = describer = faces = None
memory = Memory(args.home)
try:
    settings = json.loads(SETTINGS.read_text())
except (OSError, ValueError):
    settings = {}
# site: home and work recognise people; public keeps no faces at all.
settings = dict(dict(site=None, place="", limit_gb=3, visitors=True, sightings=True, report=False, phone_minutes=5), **settings)
clips = Clips(args.home, settings["limit_gb"])
people = People(args.home)
phone = Phone(args.home)


def at_door(door, name, others):
    """Someone who may use this door stands in front of it."""
    text = "Unlock only if you expect them." + (f" {others} more {'person is' if others == 1 else 'people are'} with them." if others else "")
    phone.say("doors", f'{name} is at {door["name"]}', text, best_picture(door["slot"]), True,
              unlock=lambda: doors.open(door["id"], "phone", name))


def best_picture(slot):
    c = cameras.get(slot)
    return drawn(c.raw, c.objects) if c and c.raw is not None and c.live() else None


doors = Doors(args.home, at_door)
to_name, to_describe, to_know = queue.Queue(12), queue.Queue(50), queue.Queue(12)


def save_settings():
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings))
    tmp.replace(SETTINGS)


def knows():
    return faces is not None and settings["site"] in ("home", "work")


def crop_of(img, box, margin=0.06):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = box
    mx, my = (x1 - x0) * margin, (y1 - y0) * margin
    return img[int(max(0, y0 - my)):int(min(h, y1 + my)) + 1, int(max(0, x0 - mx)):int(min(w, x1 + mx)) + 1]


def finer(label, vec):
    """A taught name first, then a known type (parrot), else nothing."""
    if label == "person":
        return None
    hit = memory.recognise(label, vec)
    kind = None if hit else clip.kind(label, vec)
    return dict(name=(hit or kind)[0], taught=bool(hit)) if hit or kind else None


def know_loop():
    """Work out who each tracked person is, from several looks at their face."""
    flushed = time.time()
    while True:
        cam, track, crop = to_know.get()
        try:
            look = faces.look(crop, upper=True) if knows() and cam.people else None
            new = look and decide(track, look, people, cam.slot, settings["visitors"]) == "visitor"
            who = people.all.get(track.get("pid"))
            if who and (new or people.seen(who["id"], cam.slot)):
                people.event("arrived" if who["known"] else "unknown", who["id"], cam.slot)
                name = who["name"] if phone.c["names"] else "Someone you know" if who["known"] else "Someone unknown"
                phone.say("people", f"{name} arrived" if who["known"] else f"Someone unknown{': ' + name if phone.c['names'] else ''}",
                          f'{cam.name}, {time.strftime("%H:%M")}', best_picture(cam.slot))
            if who and look:  # only while the face is really in view
                doors.at_camera(cam.slot, who["id"], who["name"], sum(o["label"] == "person" for o in cam.objects) - 1)
            if time.time() - flushed > 20:
                flushed = time.time()
                people.flush()
        except Exception as e:
            print(f"[vision] recognising people: {e}", flush=True)


def name_loop():
    """Name and remember tracked objects without slowing the live picture."""
    last = {}
    while True:
        camera, track, crop = to_name.get()
        if track["label"] == "person" and not settings["sightings"]:
            continue
        try:
            vec, label = clip.image(crop), track["label"]
            got = finer(label, vec)
            if got:
                track["votes"] = track.get("votes", []) + [got["name"]]
                track["name"] = max(set(track["votes"]), key=track["votes"].count)
            if settings["sightings"] and track["asks"] >= 2 and not track.get("saved") and (label == "person" or label in ANIMALS | VEHICLES or got):
                track["saved"] = True
                key = camera, label, track.get("pid")
                old = last.get(key)  # one picture per visit, not one after another
                if not old or time.time() - old[0] > 600 or (not track.get("pid") and float(old[1] @ vec) < 0.85):
                    last[key] = (time.time(), vec)
                    memory.add(camera, label, track.get("name"), crop, vec)
        except Exception as e:
            print(f"[vision] naming: {e}", flush=True)


def describe_loop():
    while True:
        alert, img = to_describe.get()
        try:
            for _ in range(120):  # it takes up to a minute to load after a start
                if describer.ready():
                    break
                time.sleep(1)
            memory.note(alert, describer(img))
        except Exception as e:
            print(f"[vision] describing: {e}", flush=True)


# ---------------------------------------------------------------- cameras
def mask_url(src):
    return re.sub(r"(_password=)[^_]*", r"\1•••", re.sub(r"//[^/@]*@", "//•••@", str(src)))


def cover(shapes, box, shape):
    """How much of box (0 to 1) lies inside the drawn shapes."""
    h, w = shape[:2]
    k = 320 / w
    m = np.zeros((max(1, int(h * k)), 320), np.uint8)
    for z in shapes:
        cv2.fillPoly(m, [(np.array(z) * [320, m.shape[0]]).astype(np.int32)], 1)
    x0, y0, x1, y1 = (int(v * k) for v in box)
    part = m[y0:max(y1, y0 + 1), x0:max(x1, x0 + 1)]
    return float(part.mean()) if part.size else 0.0


def standing(zone, box, shape):
    """Is this box in the area? Any of three is enough: part of the body is
    inside, the feet are inside, or the person fills most of a narrow area."""
    if cover([zone], box, shape) >= 0.15:
        return True
    h, w = shape[:2]
    x0, y0, x1, y1 = box
    poly = (np.array(zone) * [w, h]).astype(np.float32)
    if cv2.pointPolygonTest(poly, (float((x0 + x1) / 2), float(y1) - 0.02 * h), False) >= 0:
        return True
    area = cv2.contourArea(poly)
    if area <= 0:
        return False
    m = np.zeros((180, 320), np.uint8)
    cv2.fillPoly(m, [(np.array(zone) * [320, 180]).astype(np.int32)], 1)
    part = m[int(y0 / h * 180):int(y1 / h * 180) + 1, int(x0 / w * 320):int(x1 / w * 320) + 1]
    return bool(part.sum() >= 0.4 * max(1, m.sum()))


def within(hours, now=None):
    """True inside a daily period such as ["22:00", "06:00"]; None is all day."""
    if not hours:
        return True
    now, (a, b) = now or time.strftime("%H:%M"), hours
    return a <= now < b if a < b else now >= a or now < b


class Camera:
    def __init__(self, slot, name, source, zone=None, armed=True, animals=False, masks=None, record="alerts",
                 dwell=0, hours=None, people=True):
        self.slot, self.name, self.source = slot, name, source
        self.zone, self.armed, self.animals = zone or FULL, armed, animals
        self.frame, self.frame_no, self.done_no = None, 0, 0
        self.shot, self.raw, self.objects, self.inside = None, None, [], 0
        self.online, self.error, self.fps, self.code = False, "Connecting…", 0.0, None
        self.fresh = (None, None)
        self.masks, self.record, self.dwell, self.hours = masks or [], record, dwell, hours
        self.people, self.born = people, time.time()
        self.alarm, self.since, self.fails = False, None, 0  # alarm: something is where it must not be
        self.motion, self.look, self.checked, self.begun = Motion(), Look(), 0, 0
        self.every, self.before = 0.2, time.time()  # seconds between checks
        self.tracker, self.last, self.stop = Tracker(), 0, threading.Event()
        self.recorder = Recorder(self, clips)
        threading.Thread(target=self.read, daemon=True).start()

    def saved(self):
        return dict(slot=self.slot, name=self.name, source=vault.lock(self.source), zone=self.zone,
                    armed=self.armed, animals=self.animals, masks=self.masks, record=self.record,
                    dwell=self.dwell, hours=self.hours, people=self.people)

    def guarding(self):
        return self.armed and within(self.hours)

    def close(self):
        self.stop.set()
        self.recorder.stop.set()

    def open(self):
        if isinstance(self.source, int):
            cap = cv2.VideoCapture(self.source, cv2.CAP_DSHOW)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
            if not cap.isOpened():
                raise Trouble("C5", "Webcam unavailable. Is another app using it?")
            return cap
        if self.source == "unreadable":
            raise Trouble("S13", "This camera's saved address cannot be read here. Remove it and add it again.")
        if self.source.startswith("ha:"):
            h = json.loads(self.source[3:])
            return HomeAssistant(h["url"], h["token"]).camera(h["entity"])
        if self.source.startswith("http"):
            try:
                return Pictures(self.source)
            except Trouble as e:
                if e.code != "C3":
                    raise  # otherwise it may be a video, which FFmpeg can read
        elif self.source.startswith("rtsp://"):
            rtsp_check(self.source)
        cap = cv2.VideoCapture(self.source, cv2.CAP_FFMPEG)
        if not cap.isOpened():
            raise Trouble("C3", "The camera answered, but its video could not be opened.")
        return cap

    def read(self):
        """Keep only the newest picture, and reconnect for ever if it drops."""
        wait = 1
        while not self.stop.is_set():
            try:
                cap = self.open()
            except Exception as e:
                self.online, self.code = False, getattr(e, "code", "C1")
                self.error = str(e) if isinstance(e, Trouble) else "The camera could not be opened."
                # Many cameras lock after a few wrong passwords, so ask rarely.
                self.stop.wait(600 if self.code in ("C2", "L2", "S13") else wait)
                wait = min(wait * 2, 20)
                continue
            bad = 0
            while cap.isOpened() and not self.stop.is_set():
                ok, img = cap.read()
                if ok:
                    bad, wait = 0, 1
                    self.frame, self.frame_no, self.last = img, self.frame_no + 1, time.time()
                    self.online, self.error, self.code = True, "", None
                else:
                    bad += 1
                    if bad > 20:
                        break
                    time.sleep(0.05)
            cap.release()
            self.online = False
            self.code = "C5" if isinstance(self.source, int) else "C7"
            self.error = "The picture stopped. Reconnecting…"
            self.stop.wait(wait)
            wait = min(wait * 2, 20)

    def find(self, detect, img, t):
        """What is in the picture. A picture in which nothing moved is only
        checked once a second, which leaves the graphics card to busy cameras."""
        moved = self.motion(img)
        if not moved and t - self.checked < 1 and self.tracker.settled():
            return self.tracker.still(t)
        found, skipped = self.look(detect, img, moved, self.tracker.tracks, now=t)
        self.checked = t
        if self.masks:
            found = [f for f in found if cover(self.masks, f[2], img.shape) < 0.6]
        return self.tracker.update(found, t, skipped)

    def process(self, detect):
        img, self.done_no, t = self.frame, self.frame_no, time.time()
        self.begun = t
        found = self.find(detect, img, t)
        folk, animals, objs, guard = 0, 0, [], self.guarding()
        h, w = img.shape[:2]
        know, phones = knows() and self.people, [o["box"] for o in found if o["label"] == "cell phone"]
        step = min(t - self.before, 2)
        for o in found:
            person, animal = o["label"] == "person", o["label"] in ANIMALS
            if clip and o.get("asks", 0) < 5 and t - o.get("asked", 0) > 0.7:
                crop = crop_of(img, o["box"])
                if min(crop.shape[:2]) > 24 and not to_name.full():
                    o["asks"], o["asked"] = o.get("asks", 0) + 1, t
                    to_name.put_nowait((self.name, o, crop.copy()))
            if person and know and t - o.get("looked", 0) > (2.5 if o.get("pid") else 0.4) and not to_know.full():
                o["looked"] = t
                to_know.put_nowait((self, o, crop_of(img, o["box"], 0.02).copy()))
            who = people.all.get(o.get("pid")) if person and know else None
            # 15% inside is enough, so leaning or stepping partly in counts,
            # but brushing the edge does not.
            hit = standing(self.zone, o["box"], img.shape)
            if hit:
                o["left"] = t
                o.setdefault("entered", t)
            elif t - o.get("left", 0) > 1.5:
                o.pop("entered", None)
            long = "entered" in o and t - o["entered"] >= self.dwell
            # Give recognition three seconds before treating someone as unknown,
            # and eight when it could be someone who is allowed here.
            checking = person and know and not who and t - o["born"] < (
                8 if people.allowed(o.get("maybe"), self.slot) else 3)
            fine = who and people.allowed(who["id"], self.slot)
            counts = hit and long and not checking and not fine
            bad = guard and counts and (person or (animal and self.animals))
            why = None
            if person and self.armed:
                why = ("outside" if not hit else "hours" if not guard else "allowed" if fine else "checking" if checking
                       else "alert" if long else f"wait {max(1, round(self.dwell - (t - o['entered'])))}")
            folk += person and counts
            animals += animal and counts
            if person and any(o["box"][0] <= (p[0] + p[2]) / 2 <= o["box"][2] and o["box"][1] <= (p[1] + p[3]) / 2 <= o["box"][3]
                              for p in phones):
                o["phone"] = t
            calling = t - o.get("phone", 0) < 3
            o["calls"] = o.get("calls", 0) + step if calling else 0
            if who and who["known"] and settings["site"] == "work" and settings["report"]:
                people.spend(who["id"], self.slot, step, step if calling else 0)
                if o["calls"] > settings["phone_minutes"] * 60 and not o.get("told"):
                    o["told"] = True
                    people.event("phone", who["id"], self.slot, str(settings["phone_minutes"]))
                elif not calling:
                    o["told"] = False
            x0, y0, x1, y1 = o["box"]
            objs.append(dict(label=o["label"], name=who["name"] if who else o.get("name"), score=round(o["score"], 2),
                             inside=bool(hit), bad=bool(bad), pid=who and who["id"], id=o["id"], why=why,
                             who=None if not person or not know else "known" if who and who["known"] else
                             "visitor" if who else "checking" if checking else "unknown",
                             box=[round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)]))
        small = cv2.resize(img, (1280, int(h * 1280 / w)), interpolation=cv2.INTER_AREA) if w > 1280 else img
        jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])[1].tobytes()
        self.raw, self.objects, self.shot = img, objs, (jpeg, objs)  # picture and boxes always belong together
        self.inside = folk if guard else 0
        wrong = self.inside + (animals if guard and self.animals else 0)
        self.since = (self.since or t) if wrong else None
        self.alarm = bool(wrong) and t - self.since >= 0.4
        publish(f"cam{self.slot}_restricted/person", self.inside)
        publish(f"cam{self.slot}_restricted/animal", animals if guard and self.animals else 0)
        self.every = 0.9 * self.every + 0.1 * min(t - self.before, 5)
        self.before, self.fps = t, 1 / max(self.every, 1e-3)

    def public(self):
        return dict(slot=self.slot, name=self.name, kind="webcam" if isinstance(self.source, int) else "cctv",
                    source="Webcam" if isinstance(self.source, int) else "Home Assistant" if self.source.startswith("ha:") else mask_url(self.source),
                    code=self.code if not self.live() else "D2" if self.fails >= 20 else None,
                    zone=self.zone, armed=self.armed, animals=self.animals, online=self.live(),
                    guarding=self.guarding(), masks=self.masks, record=self.record, dwell=self.dwell,
                    hours=self.hours, people=self.people, recording=bool(self.recorder.open),
                    warning="Detection is failing on this camera." if self.fails >= 20 else self.recorder.error,
                    error=self.error, objects=self.objects if self.live() else [], fps=round(self.fps, 1),
                    size=[self.frame.shape[1], self.frame.shape[0]] if self.frame is not None else None)

    def live(self):
        return self.online and time.time() - self.last < 6

    def newest(self, width):
        """The newest picture as JPEG, encoded once however many pages watch."""
        no, img = self.frame_no, self.frame
        if self.fresh[0] != (no, width):
            h, w = img.shape[:2]
            if w > width:
                img = cv2.resize(img, (width, int(h * width / w)), interpolation=cv2.INTER_AREA)
            self.fresh = (no, width), cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])[1].tobytes()
        return self.fresh[1]


cameras = {}


def save():
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps([c.saved() for c in cameras.values()], indent=2))
    tmp.replace(CONFIG)


def detect_loop(detect):
    retry = 0
    while True:
        worked, seen = False, list(cameras.values())
        for c in seen:
            publish(f"cam{c.slot}/classification/stream", "online" if c.live() and c.fails < 20 else "offline")
            if not c.live():  # never leave a stale count behind
                c.objects, c.inside, c.alarm, c.since = [], 0, False, None
                publish(f"cam{c.slot}_restricted/person", 0)
                publish(f"cam{c.slot}_restricted/animal", 0)
            elif c.frame_no != c.done_no and time.time() - c.begun > 0.08:
                try:
                    c.process(detect)
                    c.fails = 0
                except Exception as e:  # one bad frame must not stop the others
                    c.fails += 1
                    if c.fails in (1, 20) or c.fails % 500 == 0:
                        print(f"[vision] {c.name}: detection failed {c.fails} times: {e}", flush=True)
                worked = True
        live = [c for c in seen if c.live()]
        if not live or any(c.fails < 20 for c in live):
            watch["beat"] = time.time()
        elif time.time() - retry > 10:  # nothing works any more: start the model again
            retry = time.time()
            try:
                detect.load()
                print("[vision] detector started again", flush=True)
            except Exception as e:
                print(f"[vision] detector could not start again: {e}", flush=True)
        time.sleep(0.005 if worked else 0.03)


def watch_loop():
    """Tell the engine when detection has stopped or hangs, so it raises an
    alert. Without this the screen would look fine while nothing is watched."""
    while True:
        time.sleep(1)
        ok = time.time() - watch["beat"] < 10
        if ok != watch["ok"]:
            watch["ok"] = ok
            print("[vision] detection is", "running again" if ok else "NOT RUNNING", flush=True)
            bus.publish("frigate/available", "online" if ok else "offline", qos=1, retain=True)


# ---------------------------------------------------------------- engine
engine = dict(up=False)


class Alerts:
    """Every alert, kept on disk. The engine itself forgets them when it restarts."""

    def __init__(self, home):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(home / "alerts.db", check_same_thread=False)
        self.db.executescript("""PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS alerts(key TEXT PRIMARY KEY, id INT, rule_id TEXT, rule_name TEXT, severity TEXT,
                started_at REAL, ended_at REAL, acked_at REAL);
            CREATE INDEX IF NOT EXISTS at ON alerts(started_at);""")

    def follow(self, active, history):
        rows = {f'{int(a["started_at"])}-{a["id"]}': a for a in history + active}
        with self.lock:
            self.db.executemany("""INSERT INTO alerts VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET
                ended_at=excluded.ended_at, acked_at=excluded.acked_at""",
                                [(k, a["id"], a["rule_id"], a["rule_name"], a["severity"], a["started_at"], a["ended_at"], a["acked_at"]) for k, a in rows.items()])
            # An alert the engine no longer knows ended while it was restarting.
            known = [f'{int(a["started_at"])}-{a["id"]}' for a in active]
            self.db.execute(f"UPDATE alerts SET ended_at=? WHERE ended_at IS NULL AND key NOT IN ({','.join('?' * len(known))})", (time.time(), *known))
            self.db.execute("DELETE FROM alerts WHERE started_at<?", (time.time() - 90 * 86400,))
            self.db.commit()

    def latest(self, top=40, since=0):
        with self.lock:
            return [dict(zip(("id", "rule_id", "rule_name", "severity", "started_at", "ended_at", "acked_at"), r)) for r in
                    self.db.execute("SELECT id,rule_id,rule_name,severity,started_at,ended_at,acked_at FROM alerts WHERE started_at>=? ORDER BY started_at DESC LIMIT ?", (since, top))]


alerts = Alerts(args.home)


def engine_loop():
    """Follow the engine's alerts and keep one picture per new alert."""
    seen, mark = None, None
    while True:
        try:
            with urllib.request.urlopen(args.engine + "/api/status", timeout=3) as r:
                s = json.load(r)
            ids = {a["id"] for a in s["active"]}
            for a in s["active"]:
                slot = re.match(r"cam(\d+)_", a["rule_id"])
                cam = cameras.get(int(slot[1])) if slot else None
                snap = SNAPS / f'{int(a["started_at"])}-{a["id"]}.jpg'
                if (seen is None or a["id"] not in seen) and cam and cam.shot and cam.live() and not snap.exists():
                    raw, objs = cam.raw, cam.objects
                    if memory.room():
                        snap.write_bytes(drawn(raw, objs))
                    names = [o["name"] for o in objs if o["bad"] and o["who"] in ("known", "visitor")]
                    if names or knows():
                        memory.note(snap.stem + "#who", json.dumps(names))
                    if describer and cam.raw is not None and not to_describe.full():
                        to_describe.put_nowait((snap.stem, cam.raw.copy()))
                if (seen is None or a["id"] not in seen) and time.time() - a["started_at"] < 60 and slot and not a["rule_id"].endswith("_offline"):
                    d = describe(a)
                    what = d["what"] if phone.c["names"] else "Someone in a restricted area"
                    phone.say("alerts", what, f'{d["camera"]}, {time.strftime("%H:%M:%S", time.localtime(a["started_at"]))}',
                              snap.read_bytes() if snap.exists() else None, True, same=a["rule_id"])
            seen, now = ids, [(a["started_at"], a["ended_at"], a["acked_at"]) for a in s["active"] + s["history"]]
            if now != mark:  # write only when something changed
                alerts.follow(s["active"], s["history"])
                mark = now
            for old in sorted(SNAPS.glob("*.jpg"))[:-300]:
                old.unlink()
            s["up"] = True
        except Exception:
            s = dict(up=False)
        globals()["engine"] = s
        time.sleep(0.4)


def drawn(img, objs):
    """A JPEG of the picture with boxes, for alert pictures."""
    view, (h, w) = img.copy(), img.shape[:2]
    s = max(w / 1280, 0.5)
    for o in objs:
        x0, y0, x1, y1 = (int(v * k) for v, k in zip(o["box"], (w, h, w, h)))
        colour = (60, 60, 240) if o["bad"] else (170, 170, 170)
        cv2.rectangle(view, (x0, y0), (x1, y1), colour, max(1, round((3 if o["bad"] else 1) * s)))
    if w > 1280:
        view = cv2.resize(view, (1280, int(h * 1280 / w)), interpolation=cv2.INTER_AREA)
    return cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()


def describe(a):
    m = re.match(r"cam(\d+)_(\w+)", a["rule_id"])
    cam = cameras.get(int(m[1])) if m else None
    what = dict(person="Person in restricted area", animal="Animal in restricted area",
                offline="Camera not watched",
                frigate_offline="Detection stopped, no cameras watched").get(m[2] if m else a["rule_id"], a["rule_name"])
    snap = f'{int(a["started_at"])}-{a["id"]}.jpg'
    names = memory.note(snap[:-4] + "#who") if m and m[2] == "person" else None
    if names is not None:
        names = json.loads(names)
        what = f"{' and '.join(names)} in restricted area" if names else "Unknown person in restricted area"
    return dict(id=a["id"], what=what, camera=cam.name if cam else (f"Camera {m[1]}" if m else "System"),
                slot=int(m[1]) if m else None, severity=a["severity"], started=a["started_at"],
                ended=a["ended_at"], clip=clips.around(int(m[1]), a["started_at"]) if m and m[2] != "offline" else None,
                acked=a["acked_at"], text=memory.note(snap[:-4]), snapshot=snap if (SNAPS / snap).exists() else None)


# ---------------------------------------------------------------- web
web = Flask(__name__, static_folder=None)
web.config["MAX_CONTENT_LENGTH"] = 60 * 1024 * 1024
offers, found = {}, dict(running=False, rows=[], at=0)


@web.before_request
def guard():
    if request.host.split(":")[0] not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.method != "GET" and request.headers.get("X-Arivien-Action") != "1":
        abort(403)


@web.errorhandler(Trouble)
def trouble(e):
    return jsonify(error=str(e), code=e.code), 400


@web.errorhandler(ValueError)
@web.errorhandler(TypeError)
@web.errorhandler(KeyError)
def wrong_input(e):
    print(f"[vision] {request.path}: {e!r}", flush=True)
    return jsonify(error="That value is not valid."), 400


@web.get("/")
def index():
    return send_from_directory(HERE, "index.html", max_age=0)


@web.get("/logo.svg")
def logo():
    return send_from_directory(HERE, "logo.svg", max_age=86400)


@web.get("/ui.<ext>")
def ui(ext):
    if ext not in ("css", "js"):
        abort(404)
    return send_from_directory(HERE, "ui." + ext, max_age=0)


@web.get("/api/state")
def state():
    e = engine
    with lock:
        day = time.mktime((*time.localtime()[:3], 0, 0, 0, 0, 0, -1))
        level = [c["level"] for c in checks["list"]]
        return jsonify(cameras=[c.public() for c in cameras.values()], device=detector.device, place=settings["place"],
                       asks=doors.waiting(), phone=dict(on=phone.on(), ok=not phone.error), today=len(alerts.latest(999, day)),
                       health=dict(bad=level.count("bad"), warn=level.count("warn")), now=time.time(),
                       engine=e["up"], detecting=watch["ok"], site=settings["site"], knows=knows(),
                       events=people.events(30) if knows() else [], active=[describe(a) for a in e.get("active", [])],
                       history=[describe(a) for a in alerts.latest()])


@web.get("/api/cameras/<int:slot>/frame.jpg")
def frame(slot):
    """The clean picture, with what is in it in a header, so the page can draw
    sharp labels that match exactly this picture."""
    c = cameras.get(slot)
    if not c or not c.shot or not c.live():
        abort(404)
    jpeg, objs = c.shot
    if request.args.get("w"):  # the newest picture with the latest boxes, for smooth video
        jpeg, objs = c.newest(min(1920, max(320, int(request.args["w"])))), c.objects
    return Response(jpeg, mimetype="image/jpeg", headers={
        "Cache-Control": "no-store", "X-Objects": base64.b64encode(json.dumps(objs).encode()).decode()})


@web.get("/snapshots/<name>")
def snapshot(name):
    return send_from_directory(SNAPS, name)


@web.post("/api/cameras")
def add():
    d = request.get_json()
    name = str(d.get("name", "")).strip()[:40]
    if d.get("offer"):  # found a moment ago by /api/find; the login never went to the page
        source = offers.get(str(d["offer"]))
        if not source:
            return jsonify(error="That took too long. Search again."), 400
    elif d.get("kind") == "webcam":
        source = int(d.get("index", 0))
        if not 0 <= source <= 9:
            raise ValueError("webcam number")
    elif d.get("url"):
        source = str(d["url"]).strip()
        if urlsplit(source).scheme not in ("rtsp", "rtsps", "http", "https"):
            return jsonify(error="The address must start with rtsp:// or http://"), 400
    else:
        raise ValueError("camera")
    with lock:
        if any(c.source == source for c in cameras.values()):
            return jsonify(error="That camera is already added."), 400
        slot = next((i for i in range(1, SLOTS + 1) if i not in cameras), None)
        if slot is None:
            return jsonify(error=f"All {SLOTS} camera places are in use."), 400
        cameras[slot] = Camera(slot, name or f"Camera {slot}", source)
        save()
    return jsonify(slot=slot)


# ---- finding cameras
@web.post("/api/find")
def find_start():
    def go():
        try:
            mine = {urlsplit(c.source).hostname for c in cameras.values() if isinstance(c.source, str) and "://" in c.source}
            found.update(rows=[dict(r, added=r["host"] in mine) for r in find_cameras()])
        except Exception as e:
            print(f"[vision] looking for cameras: {e!r}", flush=True)
        finally:
            found.update(running=False, at=time.time())
    if not found["running"]:
        found.update(running=True, rows=[])
        threading.Thread(target=go, daemon=True).start()
    return jsonify(ok=True)


@web.get("/api/find")
def find_result():
    return jsonify(**found, brands=[[k, v[0]] for k, v in BRANDS.items()])


def offer(url):
    if len(offers) > 200:
        offers.clear()
    key = secrets.token_hex(8)
    offers[key] = url
    return key


@web.post("/api/find/connect")
def find_connect():
    d = request.get_json()
    host, _, port = str(d.get("host") or "").strip().partition(":")
    streams = connect(host, str(d.get("user") or "").strip(), str(d.get("password") or ""), str(d.get("brand") or ""),
                      min(64, max(1, int(d.get("channel") or 1))), bool(d.get("sharp")), int(port) if port else d.get("port"))
    return jsonify(streams=[dict(name=o["name"], size=o["size"], offer=offer(o["url"])) for o in streams])


@web.post("/api/find/ha")
def find_ha():
    d = request.get_json()
    url, token = str(d.get("url") or "").strip(), str(d.get("token") or "").strip()
    if not re.match(r"https?://[^\s/@]+", url):
        return jsonify(error="The address must start with http://, for example http://homeassistant.local:8123"), 400
    kinds = ("camera",) if d.get("what") == "camera" else ("lock", "switch", "cover", "button", "input_button", "script")
    rows = HomeAssistant(url, token).list(kinds)
    if d.get("what") == "camera":
        rows = [dict(name=x["name"], size=None, offer=offer("ha:" + json.dumps(dict(url=url, token=token, entity=x["id"])))) for x in rows]
        return jsonify(streams=rows)
    return jsonify(locks=sorted(rows, key=lambda x: (not x["id"].startswith("lock."), x["name"])))


def shape(points):
    z = [[float(x), float(y)] for x, y in points]
    if not 3 <= len(z) <= 20 or not all(-0.01 <= v <= 1.01 for p in z for v in p):
        raise ValueError("a shape needs 3 to 20 corners inside the picture")
    return [[min(1, max(0, v)) for v in p] for p in z]


@web.post("/api/cameras/<int:slot>")
def change(slot):
    d = request.get_json()
    with lock:
        c = cameras.get(slot) or abort(404)
        new = {}
        if "zone" in d:
            new["zone"] = shape(d["zone"])
        if "masks" in d:
            new["masks"] = [shape(z) for z in d["masks"]][:10]
        if "record" in d:
            if d["record"] not in ("off", "alerts", "always"):
                raise ValueError("record")
            new["record"] = d["record"]
        if "dwell" in d:
            new["dwell"] = min(3600, max(0, int(d["dwell"])))
        if "hours" in d:
            if d["hours"] and not (len(d["hours"]) == 2 and d["hours"][0] != d["hours"][1]
                                   and all(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(x)) for x in d["hours"])):
                return jsonify(error="Give a different start and end time."), 400
            new["hours"] = d["hours"] or None
        for k, v in new.items():  # only once everything has been checked
            setattr(c, k, v)
        for k in ("armed", "animals", "people"):
            if k in d:
                setattr(c, k, bool(d[k]))
        if d.get("name"):
            c.name = str(d["name"])[:40]
        save()
    return jsonify(ok=True)


@web.delete("/api/cameras/<int:slot>")
def remove(slot):
    with lock:
        c = cameras.pop(slot, None) or abort(404)
        c.close()
        save()
    publish(f"cam{slot}_restricted/person", 0)
    publish(f"cam{slot}_restricted/animal", 0)
    publish(f"cam{slot}/classification/stream", "online")
    return jsonify(ok=True)


def picture(f):
    img = cv2.imdecode(np.frombuffer(f.read(), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"{f.filename}: this is not a picture I can open. Use JPG or PNG.")
    k = 1600 / max(img.shape[:2])
    return cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img


@web.post("/api/test")
def test_photo():
    try:
        img = picture(request.files["photo"])
    except ValueError as e:
        return jsonify(error=str(e)), 400
    view, objs = img.copy(), []
    s = max(img.shape[:2]) / 1000
    for label, score, box in detector(img, 0.5):
        got = finer(label, clip.image(crop_of(img, box))) if clip else None
        x0, y0, x1, y1 = map(int, box)
        colour = (120, 200, 60) if label == "person" else (60, 180, 240)
        text = f'{got["name"] if got else label} {score:.0%}'
        cv2.rectangle(view, (x0, y0), (x1, y1), colour, max(2, round(2.5 * s)))
        (tw, th), _ = cv2.getTextSize(text, 0, 0.7 * s, max(1, round(1.6 * s)))
        ty = max(y0, th + 12)
        cv2.rectangle(view, (x0, ty - th - 12), (x0 + tw + 10, ty), colour, -1)
        cv2.putText(view, text, (x0 + 5, ty - 6), 0, 0.7 * s, (20, 20, 20), max(1, round(1.6 * s)), cv2.LINE_AA)
        objs.append(dict(label=label, name=got and got["name"], taught=bool(got and got["taught"]), score=round(score, 2)))
    jpg = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()
    text = "" if describer.ready() else "MiniCPM is still loading. Try again in a minute."
    try:
        text = text or describer(img, str(request.form.get("question", "")).strip()[:300] or None)
    except Exception as e:
        print(f"[vision] describing: {e}", flush=True)
    return jsonify(objects=objs, text=text,
                   picture="data:image/jpeg;base64," + base64.b64encode(jpg).decode())


@web.post("/api/cameras/<int:slot>/ask")
def ask(slot):
    c = cameras.get(slot) or abort(404)
    q = str(request.get_json().get("question", "")).strip()[:300]
    if not c.live() or c.raw is None:
        return jsonify(error="This camera has no picture right now."), 400
    if not describer.ready():
        return jsonify(error="MiniCPM is still loading. Try again in a minute."), 503
    return jsonify(answer=describer(c.raw.copy(), q and q + " Answer briefly, using only what is visible."))


@web.post("/api/teach")
def teach():
    name = request.form.get("name", "").strip()[:40]
    if not name:
        return jsonify(error="Give it a name first."), 400
    done, problems, kinds = 0, [], []
    for f in request.files.getlist("photos")[:30]:
        try:
            img = picture(f)
        except ValueError as e:
            problems.append(str(e))
            continue
        found = detector(img, 0.4)
        things = [o for o in found if o[0] != "person"]
        if not things:
            problems.append(f"{f.filename}: " + ("only a person was found. Add people on the People screen."
                                                 if found else "nothing clear was found. Try a closer picture."))
            continue
        # An animal or vehicle is almost always the subject, not the sofa it is on.
        label, _, box = max(things, key=lambda o: (o[0] in ANIMALS | VEHICLES, (o[2][2] - o[2][0]) * (o[2][3] - o[2][1])))
        crop = crop_of(img, box)
        k = min(1, 240 / max(crop.shape[:2]))
        pic = cv2.imencode(".jpg", cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_AREA))[1].tobytes()
        memory.teach(name, label, clip.image(crop), pic)
        done += 1
        kinds.append(label)
    return jsonify(learned=done, kinds=sorted(set(kinds)), problems=problems), 200 if done else 400


@web.get("/api/taught")
def taught():
    return jsonify(memory.taught())


@web.get("/taught/<int:i>.jpg")
def taught_pic(i):
    return Response(memory.taught_pic(i) or abort(404), mimetype="image/jpeg")


@web.post("/api/unteach")
def unteach():
    memory.unteach(str(request.get_json().get("name", "")))
    return jsonify(ok=True)


@web.get("/api/search")
def search():
    q, hours = request.args.get("q", "").strip()[:200], request.args.get("hours", 0, float)
    if not q:
        return jsonify(memory.recent())
    since = time.time() - hours * 3600 if hours else 0
    return jsonify(memory.search(clip.text([f"a photo of {q}"])[0], since))


@web.get("/sightings/<int:i>.jpg")
def sighting(i):
    return send_from_directory(memory.pics, f"{i}.jpg")


@web.post("/api/forget")
def forget():
    memory.forget_seen()
    return jsonify(ok=True)


@web.get("/api/settings")
def get_settings():
    return jsonify(**settings, faces=faces is not None, autostart=health.starts_itself(), phone=phone.public())


@web.post("/api/settings")
def set_settings():
    d = request.get_json()
    if d.get("site", "home") not in ("home", "work", "public"):
        raise ValueError("site")
    minutes = int(d.get("phone_minutes", settings["phone_minutes"]))
    if not 1 <= minutes <= 120:
        raise ValueError("phone_minutes")
    if d.get("report") and not settings["report"] and not d.get("told"):
        return jsonify(error="Confirm that your staff have been told about this first."), 400
    if "place" in d:
        settings["place"] = str(d["place"]).strip()[:60]
    if "autostart" in d:
        health.starts_itself(bool(d["autostart"]), HERE.parent / "start.bat")
    settings.update({k: d[k] for k in ("site",) if k in d}, phone_minutes=minutes,
                    **{k: bool(d[k]) for k in ("visitors", "sightings", "report") if k in d})
    save_settings()
    if settings["site"] == "public":  # no face data of passers-by is kept
        people.drop_visitors()
    return jsonify(ok=True)


# ---- phone
@web.get("/api/phone")
def phone_state():
    return jsonify(phone.public())


@web.post("/api/phone")
def phone_change():
    d = request.get_json()
    if d.get("connect") == "ntfy":
        phone.use_ntfy(d.get("server"))
    elif d.get("connect") == "telegram":
        try:
            phone.use_telegram(str(d.get("token") or ""))
        except urllib.error.HTTPError:
            raise Trouble("N3", "Telegram does not know this token. Copy it again from @BotFather.")
        except OSError:
            raise Trouble("N1", "Telegram cannot be reached. Check the internet connection.")
    elif d.get("connect") == "off":
        phone.off()
    phone.change(d)
    return jsonify(phone.public())


@web.post("/api/phone/test")
def phone_test():
    if not phone.on():
        return jsonify(error="Connect a phone first.", code="N8"), 400
    phone.error = ""
    slot = next((c.slot for c in cameras.values() if c.live()), None)
    phone.say("alerts", "Test from Arivien Vision", "Your phone is connected. Real alerts look like this.",
              best_picture(slot) if slot else None, urgent=True, test=True)
    before = time.time()
    while time.time() - before < 12:
        if phone.last_ok >= before:
            return jsonify(ok=True)
        if phone.error:
            raise Trouble(phone.code, phone.error)
        time.sleep(0.1)
    raise Trouble("N1", "No answer from the message service yet. It will be sent when the internet is back.")


@web.get("/phone.svg")
def phone_code():
    """The code to scan. Android opens the app, other phones the web page."""
    c = phone.c
    if c["way"] != "ntfy":
        abort(404)
    host = c["server"].split("://")[1]
    text = f'ntfy://{host}/{c["topic"]}?display=Arivien' + ("" if c["server"].startswith("https") else "&secure=false")
    if request.args.get("web"):
        text = f'{c["server"]}/{c["topic"]}'
    out = io.BytesIO()
    segno.make(text, error="m").save(out, kind="svg", scale=5, border=3, dark="#0a1416", light="#ffffff", xmldecl=False)
    return Response(out.getvalue(), mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})


# ---- doors
@web.get("/api/doors")
def door_list():
    return jsonify(doors=doors.public(), log=doors.log(), kinds=LOCKS)


@web.post("/api/doors")
def door_add():
    return jsonify(id=doors.save(request.get_json()))


@web.post("/api/doors/<int:i>")
def door_change(i):
    return jsonify(id=doors.save(request.get_json(), i))


@web.delete("/api/doors/<int:i>")
def door_drop(i):
    doors.remove(i)
    return jsonify(ok=True)


@web.post("/api/doors/<int:i>/open")
def door_open(i):
    doors.open(i, "screen")
    return jsonify(ok=True)


@web.post("/api/doors/<int:i>/dismiss")
def door_dismiss(i):
    doors.asks.pop(i, None)
    return jsonify(ok=True)


# ---- health
checks = dict(list=[], at=0)


def examine():
    """Every check for the Health screen, worst first."""
    out, add = [], lambda *a: out.append(health.item(*a))
    add("System", "Alert engine", *(("ok", "Running") if engine.get("up") else ("bad", "Not running. Restricted areas raise no alerts.", "S5")))
    live = [c for c in cameras.values() if c.live()]
    if not watch["ok"]:
        add("System", "Detection", "bad", "Stopped. Nothing is being watched.", "D1")
    else:
        slow = [c for c in live if 0 < c.fps < 3 and time.time() - c.born > 60]
        add("System", "Detection", *(("warn", f"Slow on {', '.join(c.name for c in slow)}: under 3 checks a second.", "D3") if slow else
                                     ("ok", f"Running on the {'graphics card' if detector.device == 'GPU' else 'processor'}")
                                     if detector.device == "GPU" else ("warn", "Running without a graphics card, so it is slow.", "D3")))
    for c in list(cameras.values()):
        p = c.public()
        if not c.live():
            if time.time() - c.born > 15:
                add("Cameras", c.name, "bad", c.error or "No picture.", c.code or "C1")
        elif c.fails >= 20:
            add("Cameras", c.name, "bad", "Detection is failing on this camera.", "D2")
        elif c.recorder.error:
            add("Cameras", c.name, "warn", c.recorder.error, "R1")
        else:
            add("Cameras", c.name, "ok", f'{p["size"][0]} × {p["size"][1]}, {p["fps"]} checks a second')
    if not cameras:
        add("Cameras", "Cameras", "note", "No camera added yet.", "C9")
    free = shutil.disk_usage(args.home).free / 1e9
    add("System", "Disk", *(("bad", f"Only {free:.1f} GB free. New videos are not saved.", "R1") if free < 1.3 else
                            ("warn", f"Only {free:.1f} GB free.", "R1") if free < 5 else ("ok", f"{free:.0f} GB free")))
    battery, percent = health.power()
    if battery:
        add("System", "Power", "bad", f"Running on battery{f', {percent}% left' if percent is not None else ''}. Is there a power cut?", "S9")
    else:
        minutes = checks.setdefault("sleep", health.sleeps_after())
        add("System", "Power", *(("warn", f"This computer goes to sleep after {minutes} minutes.", "S8") if minutes else ("ok", "Plugged in, never sleeps")))
    used, total = health.memory()
    if used > 92:
        add("System", "Memory", "warn", f"{used}% of {total:.0f} GB used. Close other programs.", "S14")
    if phone.skew is not None:
        add("System", "Clock", *(("warn", f"The clock is wrong by {abs(phone.skew) / 60:.0f} minutes.", "S11") if abs(phone.skew) > 120 else ("ok", "Correct")))
    if settings["site"] in ("home", "work"):
        add("Helpers", "Recognising people", *(("ok", "Ready") if faces else ("warn", "The face models are missing.", "P3")))
    if describer:
        add("Helpers", "Picture descriptions", *(("ok", "Ready") if describer.ready() else ("note", "Not running, or still starting.", "R6")))
    if not phone.on():
        add("Phone", "Phone", "warn", "No phone is connected.", "N8")
    else:
        add("Phone", "Phone", *(("bad", phone.error, phone.code) if phone.error else
                                ("ok", "Connected" + (time.strftime(", last message %d %b %H:%M", time.localtime(phone.last_ok)) if phone.last_ok else ""))))
    for d in doors.public():
        s = d["state"]
        if s["ok"] is not None:
            add("Doors", d["name"], *(("ok", s["text"]) if s["ok"] else ("bad", s["text"], s.get("code"))))
    return out


def health_loop():
    watcher = health.Watch(lambda title, text, bad: phone.say("problems", title, text, urgent=bad))
    beat = daily = 0
    if os.environ.get("ARIVIEN_AGAIN"):
        print("[vision] started again after a fault", flush=True)
        phone.say("problems", "Arivien restarted after a fault", "It is running again. If this happens often, see handbook S7.")
    while True:
        try:
            if time.time() - beat > 60:
                beat = time.time()
                doors.check()
                checks["sleep"] = health.sleeps_after()
            checks.update(list=examine(), at=time.time())
            # The phone cannot report its own fault; the screen does.
            watcher([c for c in checks["list"] if c["area"] != "Phone"])
            if phone.c["daily"] == time.strftime("%H:%M") and time.time() - daily > 120:
                daily = time.time()
                bad = [c["name"] for c in checks["list"] if c["level"] == "bad"]
                phone.say("problems", "Daily check: " + ("needs attention" if bad else "everything works"),
                          f'{sum(c.live() for c in cameras.values())} of {len(cameras)} cameras live, {len(alerts.latest(999, time.time() - 86400))} alerts in 24 hours.'
                          + (f" Look at: {', '.join(bad)}." if bad else ""))
        except Exception as e:
            print(f"[vision] health check: {e!r}", flush=True)
        time.sleep(3)


@web.get("/api/health")
def health_list():
    rank = dict(bad=0, warn=1, note=2, ok=3)
    return jsonify(checks=sorted(checks["list"], key=lambda c: rank[c["level"]]), at=checks["at"])


@web.get("/api/problems")
def problem_list():
    return jsonify(sections=[[k, *v] for k, v in SECTIONS.items()], problems=PROBLEMS)


@web.get("/support.zip")
def support_file():
    facts = [dict(kind=c.public()["kind"], size=c.public()["size"], fps=c.public()["fps"], online=c.live(), code=c.code, record=c.record) for c in cameras.values()]
    keep = {k: v for k, v in settings.items() if k != "place"}
    return Response(health.support(args.home, checks["list"], keep, facts), mimetype="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="arivien-support-{time.strftime("%Y-%m-%d")}.zip"'})


@web.get("/handbook.pdf")
def handbook():
    return send_from_directory(HERE.parent, "Arivien-Handbook.pdf", max_age=0)


@web.get("/fonts/<name>")
def font(name):
    return send_from_directory(HERE / "fonts", name, max_age=86400)


# ---- people
def places_of(value):
    """None means everywhere; otherwise a list of camera numbers."""
    return None if value is None else sorted({int(v) for v in value if 1 <= int(v) <= SLOTS})


def looks_in(files):
    good, problems = [], []
    for f in files[:20]:
        try:
            look = faces.look(picture(f))
        except ValueError as e:
            problems.append(str(e))
            continue
        if not look:
            problems.append(f"{f.filename}: no face found. Use a clear picture from the front.")
        elif look["wide"] < 60:
            problems.append(f"{f.filename}: the face is too small. Use a closer picture.")
        else:
            good.append(look)
    # Every picture must show the same person as most of the others do.
    if len(good) > 1:
        v = np.stack([g["vec"] for g in good])
        near = [(row >= 0.36).sum() * 2 > len(good) for row in v @ v.T]
        if not all(near):
            problems.append("Some pictures show someone else and were left out." if any(near)
                            else "These pictures do not look like the same person.")
        good = [g for g, ok in zip(good, near) if ok]
    return [(g["vec"], g["pic"]) for g in good], problems


@web.get("/api/people")
def people_list():
    rows = sorted(people.all.values(), key=lambda p: (-p["known"], p["name"].lower() if p["known"] else -(p["last"] or 0)))
    return jsonify([{k: p[k] for k in ("id", "name", "role", "known", "places", "first", "last", "slot", "visits")}
                    | dict(pictures=people.owner.count(p["id"])) for p in rows])


@web.post("/api/people")
def people_add():
    f = request.form
    name = f.get("name", "").strip()[:60]
    if not name:
        return jsonify(error="Enter a name."), 400
    if f.get("agreed") != "1":
        return jsonify(error="Confirm that this person agreed to be recognised."), 400
    if any(p["known"] and p["name"].lower() == name.lower() for p in people.all.values()):
        return jsonify(error=f"{name} is already in the list. Open them to add pictures."), 400
    if faces is None:
        return jsonify(error="The face models are missing. Run install.bat again."), 503
    looks, problems = looks_in(request.files.getlist("photos"))
    if not looks:
        return jsonify(error="\n".join(problems) or "Choose at least one picture."), 400
    twin, _ = people.match(looks[0][0])
    if twin and people.all[twin]["known"]:
        return jsonify(error=f"This looks like {people.all[twin]['name']}, who is already in the list."), 400
    places = places_of(json.loads(f.get("places", "null")))
    if twin:  # they were numbered as a visitor before
        people.learn(twin, looks)
        pid = people.change(twin, name=name, role=f.get("role", "").strip()[:60], known=1, places=places, agreed=time.time())
    else:
        pid = people.add(name, looks, f.get("role", "").strip()[:60], places)
    return jsonify(id=pid, learned=len(looks), problems=problems)


@web.post("/api/people/<int:pid>")
def people_change(pid):
    p, d = people.all.get(pid) or abort(404), request.get_json()
    new = {}
    if "places" in d:
        new["places"] = places_of(d["places"])
    if "role" in d:
        new["role"] = str(d["role"]).strip()[:60]
    if str(d.get("name", "")).strip():
        new["name"] = str(d["name"]).strip()[:60]
    if not p["known"]:
        if "name" not in new or new["name"] == p["name"]:
            return jsonify(error="Enter this person's name."), 400
        if not d.get("agreed"):
            return jsonify(error="Confirm that this person agreed to be recognised."), 400
        new.update(known=1, agreed=time.time())
    return jsonify(id=people.change(pid, **new))


@web.post("/api/people/<int:pid>/photos")
def people_photos(pid):
    p = people.all.get(pid) or abort(404)
    looks, problems = looks_in(request.files.getlist("photos"))
    for vec, _ in looks:
        other, _ = people.match(vec)
        if other and other != pid and people.all[other]["known"]:
            return jsonify(error=f"A picture looks like {people.all[other]['name']}, not {p['name']}."), 400
    if not looks:
        return jsonify(error="\n".join(problems) or "Choose at least one picture."), 400
    people.learn(pid, looks)
    return jsonify(learned=len(looks), problems=problems)


@web.delete("/api/people/<int:pid>")
def people_drop(pid):
    people.drop(pid)
    doors.forget_person(pid)
    return jsonify(ok=True)


@web.post("/api/people/forget-visitors")
def people_forget():
    people.drop_visitors()
    return jsonify(ok=True)


@web.get("/faces/<int:pid>.jpg")
def face_pic(pid):
    return Response(people.pic(pid) or abort(404), mimetype="image/jpeg", headers={"Cache-Control": "no-store"})


@web.get("/api/report")
def report():
    day = request.args.get("day") or time.strftime("%Y-%m-%d")
    time.strptime(day, "%Y-%m-%d")
    return jsonify(day=day, on=settings["report"], rows=people.report(day))


@web.get("/api/clips")
def clip_list():
    slot, kind, day = request.args.get("slot", type=int), request.args.get("kind"), request.args.get("day")
    a = time.mktime(time.strptime(day, "%Y-%m-%d")) if day else 0
    rows = [c for c in clips.all if (not slot or c["slot"] == slot) and (not kind or c["kind"] == kind)
            and (not day or a <= c["start"] < a + 86400)]
    return jsonify(clips=rows[:200], more=max(0, len(rows) - 200), used=clips.used(), limit=clips.limit,
                   free=shutil.disk_usage(clips.dir).free)


@web.post("/api/clips/limit")
def clip_limit():
    gb = float(request.get_json()["gb"])
    if not 0.5 <= gb <= 20000:
        raise ValueError("limit")
    settings["limit_gb"], clips.limit = gb, gb * 1e9
    save_settings()
    threading.Thread(target=clips.tidy, daemon=True).start()
    return jsonify(ok=True)


@web.post("/api/clips/<int:i>")
def clip_keep(i):
    clips.keep(i, bool(request.get_json().get("keep")))
    return jsonify(ok=True)


@web.delete("/api/clips/<int:i>")
def clip_drop(i):
    if not clips.drop(i):
        return jsonify(error="That video is being played. Close it and try again."), 409
    return jsonify(ok=True)


@web.get("/clips/<int:i>.<ext>")
def clip_file(i, ext):
    c = next((c for c in clips.all if c["id"] == i), None)
    if not c or ext not in ("mp4", "jpg"):
        abort(404)
    name = re.sub(r"[^\w-]+", "-", c["camera"]) + time.strftime("-%Y-%m-%d-%H%M%S.", time.localtime(c["start"])) + ext
    return send_from_directory(clips.dir, f"{i}.{ext}", as_attachment="download" in request.args, download_name=name)


@web.post("/api/ack")
def ack():
    r = urllib.request.Request(args.engine + "/api/ack", method="POST", headers={"X-Arivien-Action": "1"})
    urllib.request.urlopen(r, timeout=5).read()
    return jsonify(ok=True)


def load_cameras():
    if not CONFIG.exists():
        cameras[1] = Camera(1, "Webcam", 0)
        return save()
    try:
        rows = json.loads(CONFIG.read_text())
    except ValueError:  # keep the damaged file for repair instead of losing it
        CONFIG.replace(CONFIG.with_suffix(".damaged"))
        print("[vision] cameras.json was damaged, kept as cameras.damaged. Add your cameras again.", flush=True)
        return
    readable = True
    for d in rows:
        try:
            d["source"] = vault.unlock(d["source"])
        except OSError:  # copied from another PC or Windows user
            print(f"[vision] {d['name']}: saved address cannot be read here. Remove and add it again.", flush=True)
            d["source"], readable = "unreadable", False
        cameras[d["slot"]] = Camera(**d)
    if readable:
        save()  # also encrypts passwords saved by older versions


if __name__ == "__main__":
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", args.port)) == 0:
            print(f"Arivien is already running: http://localhost:{args.port}", flush=True)
            raise SystemExit(3)  # start.bat does not try again
    detector = Detector(args.model or args.home / "models" / "rfdetr_m.onnx", args.cpu)
    print(f"[vision] detector ready on {detector.device}", flush=True)
    clip = Clip(args.home / "models" / "clip", not args.cpu)
    try:
        faces = Faces(args.home / "models" / "face")
    except cv2.error:
        print("[vision] face models missing, people are not recognised. Run install.bat again.", flush=True)
    describer = MiniCPM(args.home)
    print("[vision] recognition ready, MiniCPM-V loading", flush=True)
    for job in (name_loop, describe_loop, know_loop):
        threading.Thread(target=job, daemon=True).start()
    load_cameras()
    bus.connect_async("127.0.0.1", 1883)
    bus.loop_start()
    threading.Thread(target=detect_loop, args=(detector,), daemon=True).start()
    threading.Thread(target=engine_loop, daemon=True).start()
    threading.Thread(target=watch_loop, daemon=True).start()
    threading.Thread(target=health_loop, daemon=True).start()
    print(f"[vision] live screen: http://localhost:{args.port}", flush=True)
    serve(web, host="127.0.0.1", port=args.port, threads=16, _quiet=True)
