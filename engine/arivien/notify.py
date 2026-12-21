"""Digital alerting: webhook, WhatsApp (Meta Cloud API) and ntfy push.

Sends happen on a background worker so a slow network never delays the
tower light. A per-rule cooldown stops a flapping rule from spamming phones.

Every message is first written to an outbox table in the alert database, then
sent. If the internet or the receiving service is down, it stays there and is
retried until it is delivered (or is too old to matter), also across a power
cut or reboot. A message that arrives late says so.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import queue
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)


def _fmt_time(ts: float, tz: dt.tzinfo | None) -> str:
    return dt.datetime.fromtimestamp(ts, tz).strftime("%d %b %H:%M:%S")


class Channel:
    def send(self, event: str, alert: dict[str, Any], text: str, snapshot: bytes | None,
             to: Any = None) -> None:
        """`to` overrides the channel's configured recipients for one alert."""
        raise NotImplementedError


class WebhookChannel(Channel):
    def __init__(self, cfg: dict[str, Any], http: httpx.Client) -> None:
        self.url = cfg["url"]
        self.headers = cfg.get("headers", {})
        self.include_snapshot = bool(cfg.get("include_snapshot", False))
        self.http = http

    def send(self, event, alert, text, snapshot, to=None):
        body: dict[str, Any] = {"event": event, "text": text, "alert": alert}
        if self.include_snapshot and snapshot:
            body["snapshot_jpeg_base64"] = base64.b64encode(snapshot).decode()
        self.http.post(self.url, json=body, headers=self.headers).raise_for_status()


class WhatsAppChannel(Channel):
    """Meta WhatsApp Business Cloud API.

    mode "template" (default): sends an approved template whose body takes
      three parameters: {{1}} rule name, {{2}} message, {{3}} time. Templates
      are required for business-initiated messages outside a 24h window.
    mode "text": sends the snapshot with a caption (or plain text). Only
      delivered if the recipient messaged the business number in the last 24h.
    """

    def __init__(self, cfg: dict[str, Any], http: httpx.Client, tz) -> None:
        api_base = cfg.get("api_base", "https://graph.facebook.com").rstrip("/")
        self.base = f"{api_base}/{cfg.get('api_version', 'v21.0')}/{cfg['phone_number_id']}"
        self.headers = {"Authorization": f"Bearer {cfg['token']}"}
        self.to = cfg["to"] if isinstance(cfg["to"], list) else [cfg["to"]]
        self.mode = cfg.get("mode", "template")
        self.template = cfg.get("template", "arivien_alert")
        self.language = cfg.get("language", "en")
        self.http = http
        self.tz = tz
        self._retry_key: tuple | None = None
        self._retry_to: list[str] = []

    def _upload(self, jpeg: bytes) -> str:
        r = self.http.post(
            f"{self.base}/media",
            headers=self.headers,
            data={"messaging_product": "whatsapp", "type": "image/jpeg"},
            files={"file": ("snapshot.jpg", jpeg, "image/jpeg")},
        )
        r.raise_for_status()
        return r.json()["id"]

    def send(self, event, alert, text, snapshot, to=None):
        if self.mode == "template":
            params = [alert["rule_name"], alert["message"], _fmt_time(alert["started_at"], self.tz)]
            if event == "cleared":
                params[1] = f"Resolved: {alert['message']}"
            msg: dict[str, Any] = {
                "type": "template",
                "template": {
                    "name": self.template,
                    "language": {"code": self.language},
                    "components": [
                        {"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}
                    ],
                },
            }
        elif snapshot:
            msg = {"type": "image", "image": {"id": self._upload(snapshot), "caption": text}}
        else:
            msg = {"type": "text", "text": {"body": text}}

        # On a retry of the same alert, send only to numbers that failed before.
        key = (event, alert["rule_id"], alert["started_at"])
        recipients = [str(n) for n in to] if to else self.to
        targets = self._retry_to if getattr(self, "_retry_key", None) == key else recipients
        temporary = []
        for number in targets:
            payload = {"messaging_product": "whatsapp", "to": str(number), **msg}
            r = self.http.post(f"{self.base}/messages", headers=self.headers, json=payload)
            if r.status_code >= 400:
                log.error("WhatsApp send to %s failed: %s %s", number, r.status_code, r.text[:300])
                if r.status_code >= 500 or r.status_code == 429:
                    temporary.append(str(number))
        if temporary:
            self._retry_key, self._retry_to = key, temporary
            raise RuntimeError(f"WhatsApp temporarily failed for {len(temporary)} recipient(s)")
        self._retry_key, self._retry_to = None, []


class NtfyChannel(Channel):
    """Push notifications through ntfy (self-hosted or ntfy.sh)."""

    def __init__(self, cfg: dict[str, Any], http: httpx.Client) -> None:
        self.server = cfg.get("server", "https://ntfy.sh").rstrip("/")
        self.url = f"{self.server}/{cfg['topic']}"
        self.token = cfg.get("token")
        self.click = cfg.get("click_url")
        self.http = http

    def send(self, event, alert, text, snapshot, to=None):
        url = f"{self.server}/{to}" if to else self.url
        # Title, message and tags go in the URL query, not in HTTP headers:
        # headers must be plain ASCII, so an emoji or a Hindi/Telugu rule name
        # there makes every push fail. ntfy reads the same fields from the query.
        params = {
            "title": f"Arivien: {alert['rule_name']}",
            "priority": {"critical": "5", "warning": "4"}.get(alert["severity"], "3") if event == "raised" else "2",
            "tags": "rotating_light" if event == "raised" else "white_check_mark",
        }
        if self.click:
            params["click"] = self.click
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        if snapshot and event == "raised":
            params.update({"filename": "snapshot.jpg", "message": text})
            self.http.put(url, params=params, content=snapshot, headers=headers).raise_for_status()
        else:
            self.http.post(url, params=params, content=text.encode(), headers=headers).raise_for_status()


OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    event TEXT NOT NULL,
    alert TEXT NOT NULL,
    text TEXT NOT NULL,
    recipients TEXT,
    snapshot BLOB,
    created_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS outbox_channel ON outbox(channel, id);
"""
MAX_SNAPSHOT_BYTES = 3_000_000
MAX_WAITING_PER_CHANNEL = 2000
LATE_AFTER = 120  # seconds: later than this, the message says it was delayed


def _ago(seconds: float) -> str:
    s = int(seconds)
    if s < 3600:
        return f"{s // 60} min"
    return f"{s // 3600} h {s % 3600 // 60} min"


class Outbox:
    """Messages waiting to be sent, one queue per channel, kept in SQLite."""

    def __init__(self, path: str | None) -> None:
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path or ":memory:", check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.executescript(OUTBOX_SCHEMA)

    def add(self, channel: str, event: str, alert: dict, text: str, to: Any, snapshot: bytes | None,
            now: float) -> None:
        if snapshot is not None and len(snapshot) > MAX_SNAPSHOT_BYTES:
            snapshot = None
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO outbox (channel, event, alert, text, recipients, snapshot, created_at, next_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (channel, event, json.dumps(alert, ensure_ascii=False), text,
                 json.dumps(to) if to else None, snapshot, now, now),
            )
            waiting = self.db.execute("SELECT COUNT(*) FROM outbox WHERE channel = ?", (channel,)).fetchone()[0]
            if waiting > MAX_WAITING_PER_CHANNEL:
                self.db.execute(
                    "DELETE FROM outbox WHERE id IN (SELECT id FROM outbox WHERE channel = ? ORDER BY id LIMIT ?)",
                    (channel, waiting - MAX_WAITING_PER_CHANNEL))
                log.error("%s: more than %d messages waiting; dropped the oldest", channel, MAX_WAITING_PER_CHANNEL)

    def first(self, channel: str) -> sqlite3.Row | None:
        """Oldest waiting message: messages go out in the order they happened."""
        with self.lock:
            return self.db.execute("SELECT * FROM outbox WHERE channel = ? ORDER BY id LIMIT 1",
                                   (channel,)).fetchone()

    def done(self, msg_id: int) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM outbox WHERE id = ?", (msg_id,))

    def retry(self, msg_id: int, attempts: int, next_at: float) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE outbox SET attempts = ?, next_at = ? WHERE id = ?", (attempts, next_at, msg_id))

    def waiting(self, channel: str | None = None) -> int:
        with self.lock:
            if channel is None:
                return self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
            return self.db.execute("SELECT COUNT(*) FROM outbox WHERE channel = ?", (channel,)).fetchone()[0]

    def forget_channels_except(self, names: set[str]) -> None:
        with self.lock, self.db:
            rows = self.db.execute("SELECT channel, COUNT(*) FROM outbox GROUP BY channel").fetchall()
            for channel, n in rows:
                if channel not in names:
                    log.warning("dropping %d waiting %s message(s): that channel is no longer set up", n, channel)
                    self.db.execute("DELETE FROM outbox WHERE channel = ?", (channel,))


def _permanent(error: Exception) -> bool:
    """A 4xx answer (bad token, unknown number, wrong URL) will not fix itself
    by waiting; retrying it would only hold up the messages behind it."""
    if isinstance(error, httpx.HTTPStatusError):
        code = error.response.status_code
        return 400 <= code < 500 and code not in (408, 425, 429)
    return False


class Notifier:
    """Alert sink that fans alerts out to the configured channels."""

    def __init__(self, cfg: dict[str, Any], frigate_url: str | None, tz=None, site: str = "Arivien",
                 db_path: str | None = None) -> None:
        self.http = httpx.Client(timeout=15)
        self.tz = tz
        self.site = site
        self.frigate_url = frigate_url.rstrip("/") if frigate_url else None
        self.cooldown = float(cfg.get("cooldown_seconds", 300))
        self.notify_on_clear = bool(cfg.get("notify_on_clear", True))
        self.attach_snapshot = bool(cfg.get("attach_snapshot", True))
        self.channels: list[tuple[str, Channel]] = []
        if cfg.get("webhook", {}).get("url"):
            self.channels.append(("webhook", WebhookChannel(cfg["webhook"], self.http)))
        wa = cfg.get("whatsapp", {})
        if wa.get("phone_number_id") and wa.get("token") and wa.get("to"):
            self.channels.append(("whatsapp", WhatsAppChannel(wa, self.http, tz)))
        if cfg.get("ntfy", {}).get("topic"):
            self.channels.append(("ntfy", NtfyChannel(cfg["ntfy"], self.http)))
        self.last_sent: dict[str, float] = {}
        # (rule_id, started_at) of alerts whose "raised" message was skipped
        self.suppressed: set[tuple[str, float]] = set()
        # Seconds to wait before each retry when a channel fails (network
        # blip, router reboot, server restarting). After the list runs out the
        # last delay repeats, until the message is `give_up_after_seconds` old.
        self.retry_delays = [float(x) for x in cfg.get("retry_delays", [2, 5, 15, 30, 60])] or [60.0]
        self.give_up_after = float(cfg.get("give_up_after_seconds", 24 * 3600))
        self.outbox = Outbox(db_path)
        self.q: queue.Queue = queue.Queue(maxsize=100)
        self._workers: dict[str, threading.Event] = {}
        self._workers_lock = threading.Lock()
        threading.Thread(target=self._worker, daemon=True, name="notifier").start()
        log.info("notification channels: %s", [n for n, _ in self.channels] or "none")
        # Messages left from before a reboot or power cut go out now.
        self.outbox.forget_channels_except({n for n, _ in self.channels})
        for name, ch in self.channels:
            left = self.outbox.waiting(name)
            if left:
                log.info("%s: %d message(s) from before the restart still to send", name, left)
                self._wake(name, ch)

    # AlertSink interface
    def alert_raised(self, alert, rule) -> None:
        if not rule.notify or not self.channels:
            return
        now = time.time()
        if now - self.last_sent.get(rule.id, 0) < self.cooldown:
            log.info("notification for %s suppressed (cooldown)", rule.id)
            self.suppressed.add((alert.rule_id, alert.started_at))
            return
        self.last_sent[rule.id] = now
        self._enqueue("raised", alert, rule)

    def alert_cleared(self, alert, rule) -> None:
        if not rule.notify or not self.channels or not self.notify_on_clear:
            return
        key = (alert.rule_id, alert.started_at)
        if key in self.suppressed:  # never told anyone it started
            self.suppressed.discard(key)
            return
        self._enqueue("cleared", alert, rule)

    def _enqueue(self, event: str, alert, rule=None) -> None:
        # Which channels and recipients this rule's alerts go to: e.g. line
        # alerts to the shift supervisors, after-hours entry to the owner.
        route = {
            "channels": getattr(rule, "notify_channels", None),
            "to": dict(getattr(rule, "notify_to", None) or {}),
        }
        try:
            self.q.put_nowait((event, alert.to_dict(), route))
        except queue.Full:
            log.error("notification queue full; dropping %s for %s", event, alert.rule_id)

    def _text(self, event: str, alert: dict[str, Any]) -> str:
        when = _fmt_time(alert["started_at"], self.tz)
        if event == "raised":
            return f"🚨 {self.site}: {alert['rule_name']}\n{alert['message']}\nSince {when}"
        dur = (alert["ended_at"] or time.time()) - alert["started_at"]
        return f"✅ {self.site}: {alert['rule_name']} resolved after {int(dur // 60)}m {int(dur % 60)}s"

    def _snapshot(self, camera: str | None) -> bytes | None:
        if not (self.attach_snapshot and self.frigate_url and camera):
            return None
        try:
            r = self.http.get(f"{self.frigate_url}/api/{camera}/latest.jpg", params={"height": 720})
            r.raise_for_status()
            return r.content
        except httpx.HTTPError as e:
            log.warning("could not fetch snapshot for %s: %s", camera, e)
            return None

    def waiting(self) -> int:
        """Messages not delivered yet (shown on the dashboard)."""
        return self.outbox.waiting()

    def _worker(self) -> None:
        """Prepare each alert once, then put it in every channel's outbox.

        Each channel has its own thread, so one slow or hung service (a
        WhatsApp outage, an unreachable webhook) can never delay alerts on the
        other channels or later alerts on fast channels.
        """
        while True:
            event, alert, route = self.q.get()
            try:
                wanted = route.get("channels")
                channels = [(n, c) for n, c in self.channels if wanted is None or n in wanted]
                if not channels:
                    log.warning("no configured channel for %s (rule asks for %s)", alert["rule_id"], wanted)
                    continue
                text = self._text(event, alert)
                snapshot = self._snapshot(alert["camera"]) if event == "raised" else None
                now = time.time()
                for name, ch in channels:
                    self.outbox.add(name, event, alert, text, route.get("to", {}).get(name), snapshot, now)
                    self._wake(name, ch)
            except Exception:
                log.exception("could not prepare notification for %s", alert.get("rule_id"))

    def _wake(self, name: str, ch: Channel) -> None:
        with self._workers_lock:
            ev = self._workers.get(name)
            if ev is None:
                ev = self._workers[name] = threading.Event()
                threading.Thread(target=self._channel_worker, args=(name, ch, ev), daemon=True,
                                 name=f"notify-{name}").start()
        ev.set()

    def _channel_worker(self, name: str, ch: Channel, ev: threading.Event) -> None:
        while True:
            ev.clear()
            try:
                msg = self.outbox.first(name)
            except Exception:
                log.exception("%s: could not read the outbox", name)
                ev.wait(5)
                continue
            if msg is None:
                ev.wait(5)
                continue
            wait = msg["next_at"] - time.time()
            if wait > 0:
                ev.wait(min(wait, 5))
                continue
            self._attempt(name, ch, msg)

    def _attempt(self, name: str, ch: Channel, msg: sqlite3.Row) -> None:
        alert = json.loads(msg["alert"])
        to = json.loads(msg["recipients"]) if msg["recipients"] else None
        now = time.time()
        age = now - msg["created_at"]
        text = msg["text"]
        if age > LATE_AFTER:
            text = f"⏱ Sent {_ago(age)} late: the connection was down.\n{text}"
        attempts = msg["attempts"] + 1
        try:
            if to:
                ch.send(msg["event"], alert, text, msg["snapshot"], to=to)
            else:
                ch.send(msg["event"], alert, text, msg["snapshot"])
        except Exception as e:
            if _permanent(e):
                log.error("%s notification for %s refused (%s); not retrying", name, alert["rule_id"], e)
                self.outbox.done(msg["id"])
            elif age >= self.give_up_after:
                log.error("%s notification for %s given up after %d attempts over %s",
                          name, alert["rule_id"], attempts, _ago(age))
                self.outbox.done(msg["id"])
            else:
                delay = self.retry_delays[min(attempts - 1, len(self.retry_delays) - 1)]
                log.error("%s notification failed (attempt %d): %s; retrying in %.0f s", name, attempts, e, delay)
                self.outbox.retry(msg["id"], attempts, now + delay)
            return
        self.outbox.done(msg["id"])
        if attempts > 1:
            log.info("%s notification delivered on retry %d%s", name, attempts - 1,
                     f" ({_ago(age)} late)" if age > LATE_AFTER else "")
