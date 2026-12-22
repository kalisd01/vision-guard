"""Finer recognition on top of the detector. Everything runs on this computer.

Clip      turns a picture or a sentence into numbers that can be compared, which
          gives search in plain words, bird/animal types and things you teach it.
MiniCPM   describes pictures and answers questions about them.
Memory    keeps what was seen and taught, in SQLite.
"""
import atexit
import base64
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.request

import cv2
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from detector import GPU, iou


def session(path, gpu=False):
    opts = ort.SessionOptions()
    opts.log_severity_level = 3
    opts.intra_op_num_threads = 4
    want = ["CPUExecutionProvider"]
    if gpu and "DmlExecutionProvider" in ort.get_available_providers():
        opts.enable_mem_pattern = False
        want.insert(0, ("DmlExecutionProvider", {"performance_preference": "high_performance"}))
    else:  # the CPU's extended fusions fail on half-precision models
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    return ort.InferenceSession(str(path), opts, providers=want)


def unit(v):
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-6)


# Finer names, only tried on something the detector already calls a bird, dog...
KINDS = {
    "bird": ["parrot", "parakeet", "cockatiel", "macaw", "pigeon", "crow", "sparrow", "chicken",
             "duck", "eagle", "owl", "peacock", "seagull", "swan"],
}


# Working vehicles, told apart by several descriptions each. Only used to check
# a guess: is this really a forklift, does this van look like an ambulance?
WORK = {
    "forklift": ["a photo of a forklift", "a forklift truck lifting pallets", "a yellow forklift in a warehouse"],
    "ambulance": ["a photo of an ambulance", "an emergency ambulance vehicle with a red cross"],
    "truck": ["a photo of a truck", "a lorry"], "pickup truck": ["a photo of a pickup truck"], "car": ["a photo of a car"],
    "van": ["a photo of a delivery van"], "bus": ["a photo of a bus"], "tractor": ["a photo of a farm tractor", "a tractor in a field"],
    "fire engine": ["a photo of a fire engine"], "police car": ["a photo of a police car"], "digger": ["a photo of a bulldozer or excavator"],
    "golf cart": ["a photo of a golf cart"], "cart": ["a photo of a hand cart or trolley"], "motorcycle": ["a photo of a motorcycle"],
    "bicycle": ["a photo of a bicycle"], "tow truck": ["a photo of a tow truck"], "garbage truck": ["a photo of a garbage truck"],
    "train": ["a photo of a train"], "airport vehicle": ["a photo of an airport baggage vehicle"],
    "other": ["a photo of a machine", "a photo of furniture", "a photo of a person"],
}


class Clip:
    MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32).reshape(3, 1, 1)
    STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32).reshape(3, 1, 1)

    def __init__(self, home, gpu=True):
        self.vision, self.words = session(home / "vision.onnx", gpu), session(home / "text.onnx")
        self.tok = Tokenizer.from_file(str(home / "tokenizer.json"))
        self.kinds = {k: (v, self.text([f"a photo of a {n}, a type of {k}" for n in v]))
                      for k, v in KINDS.items()}
        self.work = unit(np.stack([self.text(v).mean(0) for v in WORK.values()]))

    def image(self, img):
        h, w = img.shape[:2]
        side = max(h, w)  # pad to a square so tall people are not cut off
        pad = np.full((side, side, 3), 127, np.uint8)
        pad[(side - h) // 2:(side - h) // 2 + h, (side - w) // 2:(side - w) // 2 + w] = img
        x = cv2.cvtColor(cv2.resize(pad, (224, 224), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
        x = (x.transpose(2, 0, 1).astype(np.float32) / 255 - self.MEAN) / self.STD
        with GPU:
            out = self.vision.run(["image_embeds"], {"pixel_values": x[None]})[0][0]
        return unit(out.astype(np.float32))

    def text(self, lines):
        end = self.tok.token_to_id("<|endoftext|>")
        rows = [self.tok.encode(t.lower()).ids for t in lines]
        rows = [r if len(r) <= 77 else r[:76] + [end] for r in rows]
        n = max(map(len, rows))
        ids = np.array([r + [end] * (n - len(r)) for r in rows], np.int64)
        feed = {"input_ids": ids}
        if any(i.name == "attention_mask" for i in self.words.get_inputs()):
            feed["attention_mask"] = np.array([[1] * len(r) + [0] * (n - len(r)) for r in rows], np.int64)
        return unit(self.words.run(["text_embeds"], feed)[0].astype(np.float32))

    def kind(self, label, vec):
        """A finer name such as parrot, or None when it is not clear."""
        if label not in self.kinds:
            return None
        names, table = self.kinds[label]
        p = np.exp(100 * (table @ vec))
        p /= p.sum()
        i = int(p.argmax())
        return (names[i], float(p[i])) if p[i] >= 0.6 else None

    def like(self, name, vec):
        """How much this looks like one of WORK, from 0 to 1."""
        p = np.exp(100 * (self.work @ vec))
        return float(p[list(WORK).index(name)] / p.sum())


class Seeker:
    """Finds forklifts with OWLv2 (Apache-2.0), a detector that is told in words
    what to look for. It is slow, so it only runs for areas that ask for
    forklifts, and is loaded the first time one does."""
    ASK = ["a photo of a forklift", "a photo of a truck", "a photo of a car", "a photo of a bus", "a photo of a van", "a photo of a tractor",
           "a photo of a fire truck", "a photo of a cart", "a photo of a golf cart", "a photo of a motorcycle", "a photo of a pallet jack"]

    def __init__(self, home, clip, gpu=True):
        self.home, self.clip, self.gpu, self.net = home, clip, gpu, None
        self.error = ""

    def there(self):
        return (self.home / "model.onnx").exists()

    def load(self):
        tok = Tokenizer.from_file(str(self.home / "tokenizer.json"))
        rows = [tok.encode(q).ids for q in self.ASK]
        n = max(map(len, rows))
        self.words = dict(input_ids=np.array([r + [0] * (n - len(r)) for r in rows], np.int64),
                          attention_mask=np.array([[1] * len(r) + [0] * (n - len(r)) for r in rows], np.int64))
        self.net = session(self.home / "model.onnx", self.gpu)

    def __call__(self, img, sure=0.3, agree=0.3):
        """Boxes of forklifts. Both models must agree."""
        try:
            if self.net is None:
                self.load()
            side = max(img.shape[:2])
            pad = np.full((side, side, 3), 127, np.uint8)
            pad[:img.shape[0], :img.shape[1]] = img
            x = cv2.cvtColor(cv2.resize(pad, (960, 960), interpolation=cv2.INTER_AREA if side > 960 else cv2.INTER_LINEAR), cv2.COLOR_BGR2RGB)
            x = (x.transpose(2, 0, 1).astype(np.float32) / 255 - Clip.MEAN) / Clip.STD
            with GPU:
                logits, boxes = self.net.run(["logits", "pred_boxes"], dict(self.words, pixel_values=x[None]))
        except Exception:
            self.net = None  # start again next time, for example after a graphics driver fault
            raise
        p = 1 / (1 + np.exp(-logits[0].astype(np.float32)))
        score, out = np.where(p.argmax(1) == 0, p[:, 0], 0), []
        for i in np.argsort(-score)[:12]:
            cx, cy, w, h = (float(v) * side for v in boxes[0][i])
            box = (max(0, cx - w / 2), max(0, cy - h / 2), min(img.shape[1], cx + w / 2), min(img.shape[0], cy + h / 2))
            if score[i] < sure or min(box[2] - box[0], box[3] - box[1]) < 16 or any(iou(box, b) > 0.4 for b in out):
                continue
            mx, my = 0.08 * w, 0.08 * h
            crop = img[int(max(0, box[1] - my)):int(box[3] + my) + 1, int(max(0, box[0] - mx)):int(box[2] + mx) + 1]
            if self.clip.like("forklift", self.clip.image(crop)) >= agree:
                out.append(box)
        return out


def end_with_us(proc):
    """Windows only: make proc stop when this program stops for any reason,
    even when its window is simply closed, so it never lingers unseen."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes as w

    class Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", w.DWORD), ("sizes", ctypes.c_size_t * 2),
                    ("active", w.DWORD), ("affinity", ctypes.c_size_t), ("priority", w.DWORD * 2),
                    ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    job, limits = k.CreateJobObjectW(None, None), Limits()
    limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and k.AssignProcessToJobObject(job, int(proc._handle))):
        print("[vision] could not tie MiniCPM-V to this window", ctypes.get_last_error(), flush=True)
    proc.job = job  # Windows closes this handle, and so the job, when we exit


class MiniCPM:
    """MiniCPM-V 4.7 1B (Apache-2.0) in its own local llama.cpp process. It
    describes pictures and answers questions about them."""
    ASK = ("Describe this security camera picture in one short factual sentence. Say who or what is there, "
           "clothing colours and what they are doing. Only say what is clearly visible.")

    def __init__(self, home, port=9931):
        exe = next((home / "runner").rglob("llama-server.exe"), None) or next((home / "runner").rglob("llama-server"))
        self.url, self.key, self.lock = f"http://127.0.0.1:{port}", secrets.token_hex(16), threading.Lock()
        self.log = open(home / "minicpm.log", "w")
        env = {**os.environ, "LLAMA_API_KEY": self.key}
        if exe.suffix != ".exe":
            libdir = str(exe.parent)
            env["LD_LIBRARY_PATH"] = libdir + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        self.proc = subprocess.Popen(
            [str(exe), "-m", str(home / "models/minicpm/model.gguf"), "--mmproj", str(home / "models/minicpm/eyes.gguf"),
             "--host", "127.0.0.1", "--port", str(port), "-ngl", "99", "-c", "4096", "-np", "1"],
            stdout=self.log, stderr=self.log, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        end_with_us(self.proc)
        atexit.register(self.proc.terminate)
        self.warm = False
        threading.Thread(target=self.warm_up, daemon=True).start()

    def warm_up(self):
        """The first picture after a start can take 40 s, so spend it here
        rather than on the first alert."""
        while self.proc.poll() is None:
            try:
                urllib.request.urlopen(self.url + "/health", timeout=2)
                self(np.full((448, 448, 3), 127, np.uint8), "Hi", 2)
                self.warm = True
                print("[vision] MiniCPM-V ready", flush=True)
                return
            except OSError:
                time.sleep(1)
        print("[vision] MiniCPM-V did not start, see minicpm.log", flush=True)

    def ready(self):
        return self.warm and self.proc.poll() is None

    def __call__(self, img, question=None, limit=90):
        k = min(1, 896 / max(img.shape[:2]))
        small = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        pic = base64.b64encode(cv2.imencode(".jpg", small, [1, 90])[1].tobytes()).decode()
        body = dict(max_tokens=limit, temperature=0, messages=[dict(role="user", content=[
            dict(type="image_url", image_url=dict(url="data:image/jpeg;base64," + pic)),
            dict(type="text", text=question or self.ASK)])])
        req = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": "Bearer " + self.key})
        with self.lock, urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)["choices"][0]["message"]["content"].strip()


class Memory:
    KEEP = 3000  # newest sightings kept

    def __init__(self, home):
        self.pics = home / "sightings"
        self.pics.mkdir(exist_ok=True)
        self.home, self.lock = home, threading.RLock()
        self.db = sqlite3.connect(home / "memory.db", check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS seen(id INTEGER PRIMARY KEY, at REAL, camera TEXT, label TEXT, name TEXT,
                                            vec BLOB);
            CREATE TABLE IF NOT EXISTS taught(id INTEGER PRIMARY KEY, name TEXT, label TEXT, vec BLOB, pic BLOB);
            CREATE TABLE IF NOT EXISTS notes(alert TEXT PRIMARY KEY, text TEXT);""")
        self.load()

    def load(self):
        with self.lock:
            self.examples = [(n, l, np.frombuffer(v, np.float32)) for n, l, v in
                             self.db.execute("SELECT name,label,vec FROM taught")]

    def room(self):
        return shutil.disk_usage(self.home).free > 700e6

    def add(self, camera, label, name, crop, vec):
        """Save one sighting. Stops saving, rather than filling, a nearly full disk."""
        if not self.room():
            return
        with self.lock:
            i = self.db.execute("INSERT INTO seen(at,camera,label,name,vec) VALUES(?,?,?,?,?)",
                                (time.time(), camera, label, name, vec.tobytes())).lastrowid
            k = 360 / max(crop.shape[:2])
            small = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else crop
            (self.pics / f"{i}.jpg").write_bytes(cv2.imencode(".jpg", small, [1, 85])[1].tobytes())
            for (old,) in self.db.execute("SELECT id FROM seen WHERE id<=?", (i - self.KEEP,)).fetchall():
                (self.pics / f"{old}.jpg").unlink(missing_ok=True)
            self.db.execute("DELETE FROM seen WHERE id<=?", (i - self.KEEP,))
            self.db.commit()

    def search(self, vec, since=0, label=None, top=24):
        q = "SELECT id,at,camera,label,name,vec FROM seen WHERE at>=?" + (" AND label=?" if label else "")
        with self.lock:
            rows = self.db.execute(q, (since, label) if label else (since,)).fetchall()
        if not rows:
            return []
        score = np.stack([np.frombuffer(r[5], np.float32) for r in rows]) @ vec
        order = np.argsort(-score)[:top]
        return [dict(id=rows[i][0], at=rows[i][1], camera=rows[i][2], label=rows[i][3], name=rows[i][4],
                     score=round(float(score[i]), 3)) for i in order]

    def recent(self, top=24):
        with self.lock:
            return [dict(id=a, at=b, camera=c, label=d, name=e) for a, b, c, d, e in self.db.execute(
                "SELECT id,at,camera,label,name FROM seen ORDER BY id DESC LIMIT ?", (top,))]

    def forget_seen(self):
        with self.lock:
            self.db.execute("DELETE FROM seen")
            self.db.commit()
            for p in self.pics.glob("*.jpg"):
                p.unlink()

    def teach(self, name, label, vec, pic):
        with self.lock:
            self.db.execute("INSERT INTO taught(name,label,vec,pic) VALUES(?,?,?,?)", (name, label, vec.tobytes(), pic))
            self.db.commit()
        self.load()

    def unteach(self, name):
        with self.lock:
            self.db.execute("DELETE FROM taught WHERE name=?", (name,))
            self.db.commit()
        self.load()

    def taught(self):
        with self.lock:
            return [dict(name=n, count=c, id=i) for n, c, i in
                    self.db.execute("SELECT name,COUNT(*),MIN(id) FROM taught GROUP BY name ORDER BY name")]

    def taught_pic(self, i):
        with self.lock:
            r = self.db.execute("SELECT pic FROM taught WHERE id=?", (i,)).fetchone()
        return r and r[0]

    def recognise(self, label, vec):
        """Name of the closest taught thing of the same type, if close enough.
        Limits come from evaluate_brain.py. Cats look much more alike to the
        model than dogs or birds do, so they need a stricter one."""
        limit = 0.95 if label == "cat" else 0.88
        best = {}
        for n, l, v in self.examples:
            if l == label:
                best[n] = max(best.get(n, 0), float(v @ vec))
        if not best:
            return None
        rank = sorted(best.items(), key=lambda t: -t[1])
        if rank[0][1] < limit or (len(rank) > 1 and rank[0][1] - rank[1][1] < 0.02):
            return None
        return rank[0]

    def note(self, alert, text=None):
        with self.lock:
            if text is None:
                r = self.db.execute("SELECT text FROM notes WHERE alert=?", (alert,)).fetchone()
                return r and r[0]
            self.db.execute("INSERT OR REPLACE INTO notes VALUES(?,?)", (alert, text))
            self.db.commit()
