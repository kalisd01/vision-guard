"""Door locks. A person always confirms: the camera recognises someone, Arivien
asks, and only a press on Unlock (screen or phone) opens the door. A face alone
never does, because a photo held up to a camera can pass for the person."""
import json
import re
import sqlite3
import threading
import time
import urllib.error

import vault
from net import HomeAssistant, Trouble, http

KINDS = dict(
    ha="Through Home Assistant",       # Yale, August, Nuki, Schlage, Tuya, Zigbee, Z-Wave, Matter and more
    shelly="Shelly relay",             # wired to any electric strike, magnetic lock or gate motor
    hikvision="Hikvision door station",
    dahua="Dahua door station",
    http="Other, by web address")
OPENS = dict(lock=("unlock", "lock"), switch=("turn_on", "turn_off"), cover=("open_cover", "close_cover"),
             button=("press", None), input_button=("press", None), script=("turn_on", None))
SECRET = ("token", "password", "code", "url_open", "url_close", "headers", "body")
ASK_AGAIN, WAIT = 180, 120  # seconds


def plain_host(v):
    v = str(v or "").strip()
    if not re.fullmatch(r"[\w.\-]+(:\d{1,5})?", v):
        raise Trouble("L1", "Enter the lock's address on your network, for example 192.168.1.80")
    return v


def web(v):
    v = str(v or "").strip()
    if not re.match(r"https?://[^\s/]+", v):
        raise Trouble("L1", "The address must start with http:// or https://")
    return v


def send(method, url, body=None, headers=None, user="", password=""):
    try:
        return http(method, url, body, headers, user, password, 8)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise Trouble("L2", "The lock refused the user name or password.")
        raise Trouble("L3", f"The lock answered with an error ({e.code}).")
    except (OSError, ValueError):
        raise Trouble("L1", "The lock does not answer. Check its power and network.")


def clean(d):
    """Check the settings of one door and keep only what its kind needs."""
    kind = d.get("kind")
    if kind not in KINDS:
        raise ValueError("kind")
    s = lambda k: str(d.get(k) or "").strip()
    seconds = min(60, max(1, int(d.get("seconds") or 5)))
    if kind == "ha":
        if s("entity").split(".")[0] not in OPENS or not re.fullmatch(r"\w+\.\w+", s("entity")):
            raise Trouble("L3", "Choose the lock from the list.")
        return dict(url=web(s("url")), token=s("token"), entity=s("entity"), code=s("code"), seconds=seconds)
    if kind == "shelly":
        return dict(host=plain_host(s("host")), password=s("password"), output=min(7, max(0, int(d.get("output") or 0))), seconds=seconds)
    if kind in ("hikvision", "dahua"):
        return dict(host=plain_host(s("host")), user=s("user") or "admin", password=s("password"), door=min(16, max(1, int(d.get("door") or 1))))
    method = s("method").upper() or "POST"
    if method not in ("GET", "POST", "PUT"):
        raise ValueError("method")
    headers = {}
    for line in str(d.get("headers") or "").splitlines():
        k, _, v = line.partition(":")
        if line.strip() and not re.fullmatch(r"[\w-]+", k.strip()):
            raise Trouble("L3", "Write each header as Name: value")
        if line.strip():
            headers[k.strip()] = v.strip()
    return dict(method=method, url_open=web(s("url_open")), url_close=web(s("url_close")) if s("url_close") else "",
                headers="\n".join(f"{k}: {v}" for k, v in headers.items()), body=str(d.get("body") or ""))


def state(kind, c):
    """What the lock says about itself, or Trouble. Never opens anything."""
    if kind == "ha":
        r = HomeAssistant(c["url"], c["token"]).call("GET", "/api/states/" + c["entity"])
        if r["state"] in ("unavailable", "unknown") and not c["entity"].startswith(("button", "input_button", "script")):
            raise Trouble("L1", "Home Assistant has lost contact with this lock. Check its battery.")
        return dict(locked="Locked", unlocked="Unlocked", jammed="Jammed", open="Open", closed="Closed", on="Open", off="Closed").get(r["state"], "Ready")
    if kind == "shelly":
        json.loads(send("GET", f'http://{c["host"]}/shelly'))
        return "Ready"
    if kind == "hikvision":
        send("GET", f'http://{c["host"]}/ISAPI/System/deviceInfo', user=c["user"], password=c["password"])
        return "Ready"
    if kind == "dahua":
        send("GET", f'http://{c["host"]}/cgi-bin/magicBox.cgi?action=getSystemInfo', user=c["user"], password=c["password"])
        return "Ready"
    return "Not checked"


def unlock(kind, c):
    if kind == "ha":
        home, part = HomeAssistant(c["url"], c["token"]), c["entity"].split(".")[0]
        go, back = OPENS[part]
        extra = {"code": c["code"]} if part == "lock" and c["code"] else {}
        home.call("POST", f"/api/services/{part}/{go}", {"entity_id": c["entity"], **extra})
        if part == "switch":  # a relay must not stay on
            def off():
                for _ in range(5):
                    try:
                        return home.call("POST", f"/api/services/switch/{back}", {"entity_id": c["entity"]})
                    except Trouble as e:
                        print(f"[vision] switching the lock back failed: {e}", flush=True)
                        time.sleep(3)
            threading.Timer(c["seconds"], off).start()
    elif kind == "shelly":
        about = json.loads(send("GET", f'http://{c["host"]}/shelly'))
        # The relay itself switches back, even if this computer stops now.
        if about.get("gen", 1) >= 2:
            send("GET", f'http://{c["host"]}/rpc/Switch.Set?id={c["output"]}&on=true&toggle_after={c["seconds"]}', user="admin", password=c["password"])
        else:
            send("GET", f'http://{c["host"]}/relay/{c["output"]}?turn=on&timer={c["seconds"]}', user="admin", password=c["password"])
    elif kind == "hikvision":
        r = send("PUT", f'http://{c["host"]}/ISAPI/AccessControl/RemoteControl/door/{c["door"]}',
                 "<RemoteControlDoor><cmd>open</cmd></RemoteControlDoor>", {"Content-Type": "application/xml"}, c["user"], c["password"])
        code = re.search(rb"<statusCode>(\d+)", r or b"")
        if code and code[1] != b"1":
            raise Trouble("L3", "The door station refused. Allow remote door opening for this user in its settings.")
    elif kind == "dahua":
        r = send("GET", f'http://{c["host"]}/cgi-bin/accessControl.cgi?action=openDoor&channel={c["door"]}&UserID=101&Type=Remote', user=c["user"], password=c["password"])
        if b"error" in (r or b"").lower():
            raise Trouble("L3", "The door station refused. Allow remote door opening for this user in its settings.")
    else:
        headers = dict(x.split(": ", 1) for x in c["headers"].splitlines() if ": " in x)
        send(c["method"], c["url_open"], c["body"] if c["method"] != "GET" else None, headers)


class Doors:
    def __init__(self, home, say=lambda *a, **k: None):
        self.say, self.lock, self.asks, self.last, self.states = say, threading.RLock(), {}, {}, {}
        self.db = sqlite3.connect(home / "doors.db", check_same_thread=False)
        self.db.executescript("""PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS doors(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, kind TEXT, slot INT, people TEXT, config BLOB);
            CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY, at REAL, door TEXT, how TEXT, person TEXT, result TEXT);""")

    def rows(self):
        with self.lock:
            got = self.db.execute("SELECT id,name,kind,slot,people,config FROM doors ORDER BY id").fetchall()
        out = {}
        for i, name, kind, slot, folk, config in got:
            try:
                c, readable = json.loads(vault.open_bytes(config)), True
            except (OSError, ValueError):  # copied from another computer
                c, readable = {}, False
            out[i] = dict(id=i, name=name, kind=kind, slot=slot, people=json.loads(folk), config=c, readable=readable)
        return out

    def public(self):
        """For the screen: never contains a password, token or code."""
        return [dict(id=d["id"], name=d["name"], kind=d["kind"], label=KINDS[d["kind"]], slot=d["slot"], people=d["people"],
                     config={k: v for k, v in d["config"].items() if k not in SECRET},
                     state=self.states.get(d["id"], dict(text="Checking…", ok=None)) if d["readable"] else
                     dict(text="Its saved settings cannot be read here. Edit it and enter them again.", ok=False, code="L4"))
                for d in self.rows().values()]

    def save(self, d, door=None):
        old = self.rows().get(door) if door else None
        if door and not old:
            raise KeyError(door)
        name = str(d.get("name") or "").strip()[:40]
        if not name:
            raise Trouble("L3", "Give the door a name.")
        if old and old["kind"] == d.get("kind"):  # an empty secret field means: keep it
            d = {**{k: v for k, v in old["config"].items() if k in SECRET and not d.get(k)}, **{k: v for k, v in d.items() if v != "" or k not in SECRET}}
        config = clean(d)
        now = state(d["kind"], config)  # refuses a door that does not answer
        row = (name, d["kind"], int(d["slot"]) if d.get("slot") else None, json.dumps(sorted({int(p) for p in d.get("people") or []})),
               vault.lock_bytes(json.dumps(config).encode()))
        with self.lock:
            if door:
                self.db.execute("UPDATE doors SET name=?,kind=?,slot=?,people=?,config=? WHERE id=?", (*row, door))
            else:
                door = self.db.execute("INSERT INTO doors(name,kind,slot,people,config) VALUES(?,?,?,?,?)", row).lastrowid
            self.db.commit()
        self.states[door] = dict(text=now, ok=True)
        return door

    def remove(self, door):
        with self.lock:
            self.db.execute("DELETE FROM doors WHERE id=?", (door,))
            self.db.commit()
        self.asks.pop(door, None)
        self.states.pop(door, None)

    def note(self, door, how, person, result):
        with self.lock:
            self.db.execute("INSERT INTO log(at,door,how,person,result) VALUES(?,?,?,?,?)", (time.time(), door, how, person, result))
            self.db.execute("DELETE FROM log WHERE at<?", (time.time() - 90 * 86400,))
            self.db.commit()

    def log(self, top=100):
        with self.lock:
            return [dict(at=a, door=d, how=h, person=p, result=r) for a, d, h, p, r in
                    self.db.execute("SELECT at,door,how,person,result FROM log ORDER BY id DESC LIMIT ?", (top,))]

    def open(self, door, how, person=""):
        """Unlock now. Everything is logged, also a failure."""
        d = self.rows().get(door)
        if not d:
            raise KeyError(door)
        if not d["readable"]:
            raise Trouble("L4", "This door's saved settings cannot be read here.")
        ask = self.asks.pop(door, None)
        person = person or (ask or {}).get("name", "")
        try:
            unlock(d["kind"], d["config"])
        except Trouble as e:
            self.states[door] = dict(text=str(e), ok=False, code=e.code)
            self.note(d["name"], how, person, str(e))
            raise
        self.note(d["name"], how, person, "Unlocked")
        self.states[door] = dict(text="Unlocked just now", ok=True)

    def at_camera(self, slot, pid, name, others=0):
        """Someone the cameras know is at a door: ask whether to open it."""
        now = time.time()
        for d in self.rows().values():
            if d["slot"] != slot or pid not in d["people"] or now - self.last.get((d["id"], pid), 0) < ASK_AGAIN:
                continue
            self.last[d["id"], pid] = now
            self.asks[d["id"]] = dict(door=d["id"], name=name, at=now, until=now + WAIT, others=others)
            self.say(d, name, others)

    def waiting(self):
        now, names = time.time(), {i: d["name"] for i, d in self.rows().items()} if self.asks else {}
        self.asks = {k: v for k, v in list(self.asks.items()) if v["until"] > now and k in names}
        return [dict(v, title=names[k]) for k, v in self.asks.items()]

    def forget_person(self, pid):
        for d in self.rows().values():
            if pid in d["people"]:
                with self.lock:
                    self.db.execute("UPDATE doors SET people=? WHERE id=?", (json.dumps([p for p in d["people"] if p != pid]), d["id"]))
                    self.db.commit()

    def check(self):
        for d in self.rows().values():
            if d["readable"]:
                try:
                    self.states[d["id"]] = dict(text=state(d["kind"], d["config"]), ok=True)
                except (Trouble, KeyError, ValueError) as e:
                    self.states[d["id"]] = dict(text=str(e), ok=False, code=getattr(e, "code", "L3"))
