"""Object detection plus tracking. No network access; runs on the local GPU/CPU."""
import threading
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

COCO = ("person,bicycle,car,motorcycle,airplane,bus,train,truck,boat,traffic light,fire hydrant,"
        "stop sign,parking meter,bench,bird,cat,dog,horse,sheep,cow,elephant,bear,zebra,giraffe,"
        "backpack,umbrella,handbag,tie,suitcase,frisbee,skis,snowboard,sports ball,kite,baseball bat,"
        "baseball glove,skateboard,surfboard,tennis racket,bottle,wine glass,cup,fork,knife,spoon,bowl,"
        "banana,apple,sandwich,orange,broccoli,carrot,hot dog,pizza,donut,cake,chair,couch,potted plant,"
        "bed,dining table,toilet,tv,laptop,mouse,remote,keyboard,cell phone,microwave,oven,toaster,sink,"
        "refrigerator,book,clock,vase,scissors,teddy bear,hair drier,toothbrush").split(",")
ANIMALS = {"bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"}
VEHICLES = {"bicycle", "car", "motorcycle", "bus", "truck"}
LARGE = {"car", "bus", "truck"}  # the detector often changes its mind between these


# Shared by every model: two running at once crash the NVIDIA driver (DirectML).
GPU = threading.Lock()


def iou(a, b):
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, x1 - x0) * max(0, y1 - y0)
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / area if area > 0 else 0


# RF-DETR numbers its classes with COCO's original ids, which have gaps.
GAPS = {12, 26, 29, 30, 45, 66, 68, 69, 71, 83}
COCO91 = dict(zip([i for i in range(1, 91) if i not in GAPS], COCO))
MEAN = np.array([0.485, 0.456, 0.406], np.float32).reshape(3, 1, 1)
STD = np.array([0.229, 0.224, 0.225], np.float32).reshape(3, 1, 1)


class Detector:
    """RF-DETR or D-FINE (both Apache-2.0) as ONNX: every query gives one best class."""

    def __init__(self, model, cpu=False):
        self.model, self.cpu = model, cpu
        self.load()

    def load(self):
        """Also used to start over after the graphics driver has failed."""
        model, cpu = self.model, self.cpu
        self.rf = "rfdetr" in Path(model).name
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        have, want = ort.get_available_providers(), ["CPUExecutionProvider"]
        if not cpu and "CUDAExecutionProvider" in have:
            ort.preload_dlls(directory="")
            want.insert(0, "CUDAExecutionProvider")
        elif not cpu and "DmlExecutionProvider" in have and self.rf:
            # D-FINE silently returns nothing on DirectML, so it is never used there.
            opts.enable_mem_pattern = False
            want.insert(0, ("DmlExecutionProvider", {"performance_preference": "high_performance"}))
        self.net = ort.InferenceSession(str(model), opts, providers=want)
        self.device = "CPU" if self.net.get_providers()[0].startswith("CPU") else "GPU"
        self.input = self.net.get_inputs()[0].name
        self.size = 576 if self.rf else 640

    def __call__(self, img, conf=0.3):
        """Return [(label, score, (x0, y0, x1, y1))], best first, in pixels of img."""
        h, w = img.shape[:2]
        rgb = cv2.cvtColor(cv2.resize(img, (self.size, self.size)), cv2.COLOR_BGR2RGB)
        blob = rgb.transpose(2, 0, 1).astype(np.float32) / 255
        if self.rf:
            blob = (blob - MEAN) / STD
        with GPU:
            logits, boxes = self.net.run(["logits", "pred_boxes"], {self.input: blob[None]})
        prob = 1 / (1 + np.exp(-logits[0]))
        cls, score = prob.argmax(1), prob.max(1)
        out = []
        for i in np.argsort(-score):
            if score[i] < conf:
                break
            label = COCO91.get(int(cls[i])) if self.rf else COCO[cls[i]]
            if not label:
                continue
            cx, cy, bw, bh = boxes[0][i]
            box = (max(0, (cx - bw / 2) * w), max(0, (cy - bh / 2) * h),
                   min(w, (cx + bw / 2) * w), min(h, (cy + bh / 2) * h))
            # One object gets one label: the strongest class wins, so a chair
            # is not also reported as a weak "person" on the same spot.
            if all(iou(box, o[2]) < 0.75 for o in out):
                out.append((label, float(score[i]), tuple(map(float, box))))
        return out


def once(found):
    """One vehicle is sometimes reported as a car and as a truck. Keep the surer."""
    out = []
    for f in sorted(found, key=lambda f: -f[1]):
        if not (f[0] in LARGE and any(o[0] in LARGE and iou(o[2], f[2]) > 0.6 for o in out)):
            out.append(f)
    return out


class Forklifts:
    """Adds forklifts, which the detector does not know, for one camera. A second
    model looks about once a second (see brain.Seeker); in between, a forklift is
    followed through the truck or car the detector takes it for."""

    def __init__(self):
        self.asked, self.answer, self.missed, self.lock = -99.0, None, {}, threading.Lock()

    def due(self, moved, tracks, now):
        mine = [t for t in tracks if t["label"] == "forklift"]
        unsure = any(t["peak"] < 2 for t in mine)
        return now - self.asked >= (1 if moved or unsure else 10)

    def tell(self, boxes):
        with self.lock:
            self.answer = boxes

    def merge(self, found, tracks):
        """Returns what was found, and forklifts that need not be seen this time."""
        with self.lock:
            new, self.answer = self.answer, None
        mine = [t for t in tracks if t["label"] == "forklift"]
        out, seen = [], []
        for label, score, box in found:
            if label in LARGE | {"motorcycle", "train"} and any(iou(b, box) > 0.45 for b in [t["box"] for t in mine] + (new or [])):
                if any(iou(b, box) > 0.45 for b in seen):
                    continue
                label, score = "forklift", 0.7
                seen.append(box)
            out.append((label, score, box))
        for b in new or []:
            if not any(iou(b, s) > 0.3 for s in seen):
                out.append(("forklift", 0.85, b))
                seen.append(b)
        rest = set()
        for t in mine:
            if any(iou(b, t["box"]) > 0.2 for b in new or []):
                self.missed.pop(t["id"], None)
            elif new is not None:
                self.missed[t["id"]] = self.missed.get(t["id"], 0) + 1
            if self.missed.get(t["id"], 0) < 3:
                rest.add(t["id"])
        self.missed = {t["id"]: self.missed[t["id"]] for t in mine if t["id"] in self.missed}
        # Three looks in a row without it: it was something else, or it left.
        return [f for f in out if f[0] != "forklift" or not any(
            self.missed.get(t["id"], 0) >= 3 and iou(t["box"], f[2]) > 0.45 for t in mine)], rest


class Look:
    """Detects on the whole picture and, in a large picture, once more on a
    close-up of a spot where something small moved or is being followed.
    Far-away people are only a few pixels tall in the whole view, and most of
    them are missed there. With several spots, each check takes the next one."""

    def __init__(self):
        self.turn = self.held = 0
        self.looked, self.gone = 0, {}  # last look for carried pets; pets not found again

    def carried(self, detect, img, found, tracks, now):
        """A parrot on a shoulder or a cat in someone's arms is often missed in
        the whole picture, so look closely at one person now and then. Returns
        the ids of pets that need not be seen in this check."""
        h, w = img.shape[:2]
        folk = []
        for label, score, (x0, y0, x1, y1) in found:
            if label == "person" and score >= 0.5 and min(x1 - x0, y1 - y0) >= 90:
                mx, my = 0.15 * (x1 - x0), 0.08 * (y1 - y0)
                folk.append((int(max(0, x0 - mx)), int(max(0, y0 - my)), int(min(w, x1 + mx)), int(min(h, y1 + my))))

        def inside(box, a):
            return a[0] <= (box[0] + box[2]) / 2 <= a[2] and a[1] <= (box[1] + box[3]) / 2 <= a[3]

        def seen(t):
            return any(f[0] == t["label"] and iou(f[2], t["box"]) > 0.2 for f in found)
        pets = [t for t in tracks if t["label"] in ANIMALS and any(inside(t["box"], a) for a in folk)]
        if folk and now - self.looked >= 0.6:
            self.looked = now
            self.held += 1
            area = folk[self.held % len(folk)]
            for label, score, b in detect(img[area[1]:area[3], area[0]:area[2]], 0.6):
                box = (b[0] + area[0], b[1] + area[1], b[2] + area[0], b[3] + area[1])
                if label in ANIMALS and not any(iou(f[2], box) > 0.5 and f[0] in ANIMALS for f in found):
                    found.append((label, score, box))
            for t in pets:
                if seen(t):
                    self.gone.pop(t["id"], None)
                elif inside(t["box"], area):
                    self.gone[t["id"]] = self.gone.get(t["id"], 0) + 1
        self.gone = {t["id"]: self.gone[t["id"]] for t in tracks if t["id"] in self.gone}
        return {t["id"] for t in pets if not seen(t) and self.gone.get(t["id"], 0) < 2}

    def spots(self, shape, moved, tracks):
        """Square close-ups that together cover everything small."""
        h, w = shape[:2]
        if min(h, w) < 700:
            return []
        small = [b for b in list(moved) + [t["box"] for t in tracks]
                 if max(b[2] - b[0], b[3] - b[1]) < 0.4 * min(h, w)]
        out = []
        for x0, y0, x1, y1 in sorted(small, key=lambda b: b[0]):
            side = int(max(576, 1.5 * max(x1 - x0, y1 - y0)))
            if side > 0.75 * min(h, w):
                continue  # the close-up would hardly be closer
            if any(a <= x0 - 8 and b <= y0 - 8 and a + n >= x1 + 8 and b + n >= y1 + 8 for a, b, n in out):
                continue
            # Start a little left of it, so things further right share the square.
            x = int(min(max(0, x0 - 0.15 * side), w - side))
            y = int(min(max(0, (y0 + y1) / 2 - side / 2), h - side))
            out.append((x, y, side))
        return out

    def __call__(self, detect, img, moved=(), tracks=(), conf=0.4, now=None):
        """Return what was found, and the ids of followed things that were too
        small to judge this time because their spot was not looked at."""
        found, spots = detect(img, conf), self.spots(img.shape, moved, tracks)
        small_missed = self.carried(detect, img, found, tracks, now) if now is not None else set()
        if not spots:
            return found, small_missed
        self.turn += 1
        x, y, side = spots[self.turn % len(spots)]
        h, w = img.shape[:2]
        for t in tracks:
            cx, cy = (t["box"][0] + t["box"][2]) / 2, (t["box"][1] + t["box"][3]) / 2
            if (max(t["box"][2] - t["box"][0], t["box"][3] - t["box"][1]) < 0.4 * min(h, w)
                    and not (x <= cx <= x + side and y <= cy <= y + side) and len(spots) > 1):
                small_missed.add(t["id"])
        for label, score, b in detect(img[y:y + side, x:x + side], conf):
            # A thing cut off by the close-up's edge is only half a thing.
            if ((b[0] < 3 and x > 0) or (b[1] < 3 and y > 0) or (b[2] > side - 3 and x + side < w)
                    or (b[3] > side - 3 and y + side < h)):
                continue
            box = (b[0] + x, b[1] + y, b[2] + x, b[3] + y)
            same = next((k for k, o in enumerate(found) if iou(o[2], box) > 0.5), None)
            if same is None:
                found.append((label, score, box))
            elif score > found[same][1]:
                found[same] = (label, score, box)
        return found, small_missed


class Motion:
    """Boxes around the places that changed since the last call."""

    def __init__(self):
        self.old = None

    def __call__(self, img):
        h, w = img.shape[:2]
        k = 320 / w
        now = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(img, (320, max(1, int(h * k))), interpolation=cv2.INTER_AREA),
                                            cv2.COLOR_BGR2GRAY), (5, 5), 0)
        old, self.old = self.old, now
        if old is None or old.shape != now.shape:
            return [(0, 0, w, h)]
        diff = (cv2.absdiff(old, now) > 18).astype(np.uint8)
        n, _, st, _ = cv2.connectedComponentsWithStats(cv2.dilate(diff, np.ones((9, 9), np.uint8)))
        big = sorted((st[i] for i in range(1, n) if st[i][4] >= 90), key=lambda r: -r[4])[:6]
        return [(x / k, y / k, (x + a) / k, (y + b) / k) for x, y, a, b, _ in big]


class Tracker:
    """Follows objects between checks. An object only counts once it has been
    seen several times with good confidence, which removes one-off mistakes."""

    def __init__(self, start=0.6, keep=0.4, hits=3, hold=0.8):
        self.start, self.keep, self.hits, self.hold = start, keep, hits, hold
        self.tracks, self.next_id, self.last, self.gap = [], 1, None, 0.1  # last = last real check

    @staticmethod
    def match(t, box, now):
        """How well box continues track t: overlap, or failing that, being
        within reach of someone running. Above 0 means it can be the same."""
        over = iou(t["box"], box)
        if over > 0.25:
            return 1 + over
        dt, (a0, b0, a1, b1), (x0, y0, x1, y1) = min(now - t["seen"], 1), t["box"], box
        vx, vy = t.get("speed", (0, 0))
        size, new = ((a1 - a0) * (b1 - b0)) ** 0.5, ((x1 - x0) * (y1 - y0)) ** 0.5
        if not 0.5 < new / max(size, 1) < 2:
            return 0
        far = (((x0 + x1 - a0 - a1) / 2 - vx * dt) ** 2 + ((y0 + y1 - b0 - b1) / 2 - vy * dt) ** 2) ** 0.5
        reach = max(size, new) * (0.5 + 4 * dt)
        return max(0, 1 - far / reach)

    def settled(self):
        """True when nothing is still waiting to be confirmed."""
        return all(self.counts(t) and not t["lost"] for t in self.tracks)

    def counts(self, t):
        # Two very sure sightings are as good as three ordinary ones, which
        # matters when many cameras share the graphics card.
        return t["peak"] >= self.hits or t["sure"] >= 2

    def still(self, now):
        """Nothing moved, so everything is where it was."""
        for t in self.tracks:
            t["seen"] = now
        return [t for t in self.tracks if self.counts(t)]

    def update(self, found, now, skipped=()):
        """skipped: ids that could not be judged this time, so not a miss."""
        gap = min(now - self.last, 3) if self.last is not None else 0.1
        self.gap = 0.7 * self.gap + 0.3 * gap
        self.last = now
        found = [f for f in found if f[1] >= self.keep]
        pairs = sorted(((self.match(t, f[2], now), i, j) for i, t in enumerate(self.tracks)
                        for j, f in enumerate(found) if t["label"] == f[0] or {t["label"], f[0]} <= LARGE), reverse=True)
        used, taken = set(), set()
        for good, i, j in pairs:
            if good <= 0 or i in used or j in taken:
                continue
            used.add(i)
            taken.add(j)
            t, (label, score, box) = self.tracks[i], found[j]
            if label in LARGE:  # call it what it was called most often
                votes = t.setdefault("called", {t["label"]: 1})
                votes[label] = votes.get(label, 0) + score
                t["label"] = max(votes, key=votes.get)
            dt = max(now - t["seen"], 1e-3)
            move = [((box[k] + box[k + 2]) - (t["box"][k] + t["box"][k + 2])) / 2 / dt for k in (0, 1)]
            old = t.get("speed", move)
            t.update(box=box, seen=now, lost=0, hits=t["hits"] + 1, score=0.7 * t["score"] + 0.3 * score,
                     speed=tuple(0.5 * a + 0.5 * b for a, b in zip(old, move)))
            t["peak"] += score >= self.start
            t["sure"] += score >= 0.8
        for j, (label, score, box) in enumerate(found):
            if j not in taken and score >= self.start:
                self.tracks.append(dict(id=self.next_id, label=label, score=score, box=box, seen=now, lost=0, hits=1, born=now,
                                        peak=1, sure=int(score >= 0.8)))
                self.next_id += 1
        hold = max(self.hold, 2.2 * self.gap)
        for t in self.tracks:
            if t["seen"] < now and t["id"] not in skipped:
                t["lost"] += min(gap, hold / 2)
        self.tracks = [t for t in self.tracks if t["lost"] < hold]
        return [t for t in self.tracks if self.counts(t)]
