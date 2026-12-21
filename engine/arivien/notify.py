"""Digital alerting: webhook, WhatsApp (Meta Cloud API) and ntfy push.

Sends happen on a background worker so a slow network never delays the
tower light. A per-rule cooldown stops a flapping rule from spamming phones.
"""

from __future__ import annotations

import base64
import datetime as dt
import logging
import queue
import threading
import time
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


class Notifier:
    """Alert sink that fans alerts out to the configured channels."""

    def __init__(self, cfg: dict[str, Any], frigate_url: str | None, tz=None, site: str = "Arivien") -> None:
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
        # blip, router reboot, server restarting). After the last one, give up.
        self.retry_delays = [float(x) for x in cfg.get("retry_delays", [2, 5, 15, 30])]
        self.q: queue.Queue = queue.Queue(maxsize=100)
        threading.Thread(target=self._worker, daemon=True, name="notifier").start()
        log.info("notification channels: %s", [n for n, _ in self.channels] or "none")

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

    def _worker(self) -> None:
        """Prepare each alert once, then hand it to every channel's own queue.

        Each channel has its own thread, so one slow or hung service (a
        WhatsApp outage, an unreachable webhook) can never delay alerts on the
        other channels or later alerts on fast channels.
        """
        while True:
            event, alert, route = self.q.get()
            wanted = route.get("channels")
            channels = [(n, c) for n, c in self.channels if wanted is None or n in wanted]
            if not channels:
                log.warning("no configured channel for %s (rule asks for %s)", alert["rule_id"], wanted)
                continue
            text = self._text(event, alert)
            snapshot = self._snapshot(alert["camera"]) if event == "raised" else None
            for name, ch in channels:
                to = route.get("to", {}).get(name)
                try:
                    self._channel_queue(name, ch).put_nowait((event, alert, text, snapshot, to))
                except queue.Full:
                    log.error("%s queue full; dropping %s for %s", name, event, alert["rule_id"])

    def _channel_queue(self, name: str, ch: Channel) -> queue.Queue:
        queues = self.__dict__.setdefault("_queues", {})
        if id(ch) not in queues:
            q: queue.Queue = queue.Queue(maxsize=100)
            queues[id(ch)] = q
            threading.Thread(target=self._channel_worker, args=(name, ch, q), daemon=True,
                             name=f"notify-{name}").start()
        return queues[id(ch)]

    def _channel_worker(self, name: str, ch: Channel, q: queue.Queue) -> None:
        while True:
            event, alert, text, snapshot, to = q.get()
            for attempt in range(len(self.retry_delays) + 1):
                try:
                    if to:
                        ch.send(event, alert, text, snapshot, to=to)
                    else:
                        ch.send(event, alert, text, snapshot)
                    if attempt:
                        log.info("%s notification delivered on retry %d", name, attempt)
                    break
                except Exception as e:
                    log.error("%s notification failed (attempt %d): %s", name, attempt + 1, e)
                    if attempt < len(self.retry_delays):
                        time.sleep(self.retry_delays[attempt])
            else:
                log.error("%s notification for %s given up after %d attempts",
                          name, alert["rule_id"], len(self.retry_delays) + 1)
