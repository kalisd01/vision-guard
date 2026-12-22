"""Notifications on phones, through the free ntfy app or a Telegram bot. Works
from anywhere without opening a port: this computer only makes outgoing calls,
and an Unlock press comes back as a one-time code on a second secret channel."""
import base64
import json
import queue
import secrets
import threading
import time
import urllib.error
import urllib.request

import vault

KINDS = dict(alerts=True, people=True, doors=True, problems=True)
DAY_LIMIT = 230  # ntfy.sh allows 250 messages a day


def header(text):
    """Any language in an HTTP header (RFC 2047)."""
    return "=?UTF-8?B?" + base64.b64encode(text.encode()).decode() + "?="


def words(e):
    if isinstance(e, urllib.error.HTTPError):
        return {401: "N3", 403: "N3", 404: "N3", 413: "N4", 429: "N4"}.get(e.code, "N2"), f"The message service answered with error {e.code}."
    return "N1", "The message service cannot be reached. Check the internet connection."


class Phone:
    def __init__(self, home):
        self.file, self.jobs, self.codes, self.lock = home / "phone.json", queue.Queue(200), {}, threading.RLock()
        self.last_ok, self.error, self.code, self.sent, self.seen, self.offset, self.pairing = 0, "", "", [], {}, 0, None
        self.skew, self.wake = None, threading.Event()
        self.c = dict(way=None, server="https://ntfy.sh", topic="", reply="", token="", chat=None, names=True,
                      pictures=False, unlock=False, daily="", kinds=dict(KINDS))
        try:
            self.c.update(json.loads(vault.open_bytes(base64.b64decode(self.file.read_text()))))
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            print("[vision] phone settings cannot be read here. Connect the phone again.", flush=True)
        threading.Thread(target=self.work, daemon=True).start()
        threading.Thread(target=self.answers, daemon=True).start()

    def save(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(base64.b64encode(vault.lock_bytes(json.dumps(self.c).encode())).decode())
        tmp.replace(self.file)

    def on(self):
        return self.c["way"] == "ntfy" or (self.c["way"] == "telegram" and self.c["chat"] is not None)

    def public(self):
        c = self.c
        return dict(on=self.on(), **{k: c[k] for k in ("way", "names", "pictures", "unlock", "daily", "kinds", "server")},
                    topic=c["topic"] if c["way"] == "ntfy" else "", link=c["server"].split("://")[1] + "/" + c["topic"] if c["way"] == "ntfy" else "",
                    pairing=self.pairing, last=self.last_ok, error=self.error, code=self.code, waiting=self.jobs.qsize())

    # ---- setting up
    def use_ntfy(self, server="https://ntfy.sh"):
        server = (server or "https://ntfy.sh").strip().rstrip("/")
        if not server.startswith(("https://", "http://")) or "/" in server.split("://")[1] or "@" in server:
            raise ValueError("server")
        with self.lock:  # the channel names are long random secrets
            self.c.update(way="ntfy", server=server, topic="arivien-" + secrets.token_hex(12), reply="arivien-" + secrets.token_hex(20), token="", chat=None)
            self.pairing, self.error, self.code = None, "", ""
            self.save()

    def use_telegram(self, token):
        """The user makes a bot with @BotFather, then sends it a code once."""
        token = token.strip()
        if not token or any(ch not in "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ:_-" for ch in token):
            raise ValueError("token")
        me = self.telegram("getMe", token=token)
        with self.lock:
            self.c.update(way="telegram", token=token, chat=None, topic="", reply="")
            self.offset, self.error, self.code = 0, "", ""
            self.pairing = dict(bot=me["username"], text="arivien " + secrets.token_hex(3))
            self.save()
        self.wake.set()

    def off(self):
        with self.lock:
            self.c.update(way=None, topic="", reply="", token="", chat=None, unlock=False)
            self.pairing, self.codes, self.error, self.code = None, {}, "", ""
            self.save()

    def change(self, d):
        with self.lock:
            for k in ("names", "pictures", "unlock"):
                if k in d:
                    self.c[k] = bool(d[k])
            if "daily" in d:
                if d["daily"]:
                    time.strptime(d["daily"], "%H:%M")
                self.c["daily"] = str(d["daily"] or "")
            if "kinds" in d:
                self.c["kinds"] = {k: bool(d["kinds"].get(k, self.c["kinds"].get(k, True))) for k in KINDS}
            self.save()

    # ---- sending
    def say(self, kind, title, text="", picture=None, urgent=False, unlock=None, same=None, test=False):
        """Queue one message. unlock is called if Unlock is pressed in time.
        same: messages with the same key are sent at most once a minute."""
        if not self.on() or not (test or self.c["kinds"].get(kind, True)):
            return False
        now = time.time()
        if same and now - self.seen.get(same, 0) < 60:
            return False
        self.sent = [t for t in self.sent if now - t < 86400]
        if len(self.sent) >= DAY_LIMIT and not urgent:
            return False
        if same:
            self.seen = {k: t for k, t in self.seen.items() if now - t < 60} | {same: now}
        code = None
        if unlock and self.c["unlock"]:
            code = secrets.token_urlsafe(24)
            with self.lock:
                self.codes[code] = (unlock, now + 120)
            self.wake.set()
        try:
            self.jobs.put_nowait(dict(title=title, text=text, picture=picture if self.c["pictures"] else None, urgent=urgent, code=code, at=now))
        except queue.Full:
            return False
        self.sent.append(now)
        return True

    def work(self):
        """Send in order; keep trying for up to two hours while the internet is down."""
        while True:
            m, wait = self.jobs.get(), 2
            while True:
                try:
                    if self.on():
                        self.deliver(m)
                        self.last_ok, self.error, self.code = time.time(), "", ""
                    break
                except Exception as e:
                    self.code, self.error = words(e)
                    print(f"[vision] phone message not sent: {type(e).__name__}", flush=True)
                    if self.code == "N4" and m["picture"]:
                        m["picture"] = None  # try again without the picture
                    elif self.code == "N3" or time.time() - m["at"] > 7200:
                        break
                    time.sleep(wait)
                    wait = min(wait * 2, 60)

    def deliver(self, m):
        late = time.time() - m["at"] > 60
        text = m["text"] + (("\n" if m["text"] else "") + time.strftime("Happened at %H:%M, sent late.", time.localtime(m["at"])) if late else "")
        code = m["code"] if m["code"] and not late else None
        if self.c["way"] == "telegram":
            keys = {"reply_markup": json.dumps({"inline_keyboard": [[{"text": "Unlock", "callback_data": code}]]})} if code else {}
            body = m["title"] + ("\n" + text if text else "")
            if m["picture"]:
                self.telegram("sendPhoto", dict(chat_id=self.c["chat"], caption=body[:1000], **keys), m["picture"])
            else:
                self.telegram("sendMessage", dict(chat_id=self.c["chat"], text=body[:4000], **keys))
            return
        c = self.c
        head = {"Title": header(m["title"]), "Priority": "5" if m["urgent"] else "3", "Tags": "rotating_light" if m["urgent"] else "eye"}
        if code:
            head["Actions"] = json.dumps([dict(action="http", label="Unlock", url=f'{c["server"]}/{c["reply"]}', method="POST", body=code, clear=True)])
        if m["picture"]:
            head.update(Filename="camera.jpg", Message=header(text or m["title"]))
            r = urllib.request.Request(f'{c["server"]}/{c["topic"]}', m["picture"], head, method="PUT")
        else:
            r = urllib.request.Request(f'{c["server"]}/{c["topic"]}', (text or m["title"]).encode(), head, method="POST")
        with urllib.request.urlopen(r, timeout=20) as got:
            from email.utils import parsedate_to_datetime
            if got.headers.get("Date"):  # a wrong clock spoils recordings and logins
                self.skew = parsedate_to_datetime(got.headers["Date"]).timestamp() - time.time()

    def telegram(self, what, d=None, photo=None, token=None, timeout=20):
        url, d = f'https://api.telegram.org/bot{token or self.c["token"]}/{what}', d or {}
        if photo:
            mark = secrets.token_hex(16)
            body = b"".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in d.items())
            body += f'--{mark}\r\nContent-Disposition: form-data; name="photo"; filename="camera.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + photo + f"\r\n--{mark}--\r\n".encode()
            r = urllib.request.Request(url, body, {"Content-Type": "multipart/form-data; boundary=" + mark})
        else:
            r = urllib.request.Request(url, json.dumps(d).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=timeout) as got:
            return json.load(got)["result"]

    # ---- answers from the phone
    def press(self, code):
        """Use a one-time code. Unknown, used and old codes do nothing."""
        with self.lock:
            do, until = self.codes.pop(str(code).strip(), (None, 0))
        if do and time.time() < until:
            try:
                do()
                return "Unlocked"
            except Exception as e:
                self.say("doors", "The door did not unlock", str(e), urgent=True, test=True)
                return str(e)[:180]
        return "This button is too old. Use the Doors screen."

    def answers(self):
        """Listen only while an Unlock button is out or a phone is being paired."""
        while True:
            with self.lock:
                self.codes = {k: v for k, v in self.codes.items() if v[1] > time.time()}
                busy = bool(self.codes) or (self.pairing and self.c["way"] == "telegram")
            if not busy:
                self.wake.wait(20)
                self.wake.clear()
                continue
            try:
                if self.c["way"] == "telegram":
                    self.telegram_answers()
                else:
                    self.ntfy_answers()
            except Exception as e:
                print(f"[vision] listening for the phone: {type(e).__name__}", flush=True)
                time.sleep(3)

    def ntfy_answers(self):
        c = self.c
        with urllib.request.urlopen(f'{c["server"]}/{c["reply"]}/json?since=2m', timeout=60) as r:
            for line in r:  # ntfy sends a sign of life every 45 seconds
                m = json.loads(line)
                if m.get("event") == "message" and m.get("message", "") in self.codes:
                    self.press(m["message"])
                if not any(v[1] > time.time() for v in list(self.codes.values())):
                    return

    def telegram_answers(self):
        for u in self.telegram("getUpdates", dict(offset=self.offset, timeout=20, allowed_updates=["message", "callback_query"]), timeout=30):
            self.offset = u["update_id"] + 1
            m, q = u.get("message"), u.get("callback_query")
            if m and self.pairing and secrets.compare_digest(m.get("text", "").strip().lower().encode(), self.pairing["text"].encode()):
                with self.lock:
                    self.c["chat"], self.pairing = m["chat"]["id"], None
                    self.save()
                self.say("alerts", "This phone is connected", "Arivien Vision will send its alerts here.", test=True)
            elif q and q.get("message", {}).get("chat", {}).get("id") == self.c["chat"]:
                self.telegram("answerCallbackQuery", dict(callback_query_id=q["id"], text=self.press(q.get("data", ""))))
