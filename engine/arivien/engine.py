"""The alert engine: routes Frigate MQTT messages to rules and acts on changes.

Thread-safe: the MQTT thread calls `handle_message`, a ticker thread calls
`tick` once a second, and the web thread calls `acknowledge` / `status`.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Protocol

from paho.mqtt.client import topic_matches_sub

from .rules import FrigateOfflineRule, LinkRule, Rule, ZoneCountRule

log = logging.getLogger(__name__)

# Frigate's payloads are counts, class names or "online"/"offline". Anything
# longer is garbage; keeping it would bloat every dashboard refresh.
MAX_PAYLOAD_CHARS = 256
# Frigate's live snapshot of every tracked object (see `request_live_state`)
# lists every camera, so it is allowed to be much bigger.
MAX_ACTIVITY_CHARS = 1_000_000


@dataclass
class Alert:
    rule_id: str
    rule_name: str
    rule_type: str
    severity: str
    camera: str | None
    message: str
    started_at: float
    ended_at: float | None = None
    acked_at: float | None = None
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AlertSink(Protocol):
    def alert_raised(self, alert: Alert, rule: Rule) -> None: ...
    def alert_cleared(self, alert: Alert, rule: Rule) -> None: ...


class Engine:
    def __init__(
        self,
        rules: list[Rule],
        topic_prefix: str = "frigate",
        tz: dt.tzinfo | None = None,
        sinks: list[AlertSink] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        ids = [r.id for r in rules]
        if len(ids) != len(set(ids)):
            raise ValueError("rule ids must be unique")
        self.rules = rules
        self.prefix = topic_prefix
        self.tz = tz
        self.sinks = sinks or []
        self.clock = clock
        self.active: dict[str, Alert] = {}
        self.history: list[Alert] = []  # recent alerts, newest last
        self.history_size = 200
        self.lock = threading.RLock()
        self._routes = [(t, r) for r in rules for t in r.topics(topic_prefix)]
        self.started_at = clock()
        self.last_message_at: float | None = None

    # ---- inputs --------------------------------------------------------

    def subscriptions(self) -> list[str]:
        topics = {t for t, _ in self._routes}
        if self._zone_rules():
            topics.add(self.activity_topic)
        return sorted(topics)

    # Frigate publishes zone counts only when they change and does not keep
    # them on the broker, so after the engine (or its broker link) restarts
    # it would not know that a desk is already empty. Publishing anything to
    # `<prefix>/onConnect` makes Frigate answer on `<prefix>/camera_activity`
    # with every object it is tracking right now and the zones it is in.
    @property
    def live_state_request_topic(self) -> str:
        return f"{self.prefix}/onConnect"

    @property
    def activity_topic(self) -> str:
        return f"{self.prefix}/camera_activity"

    def _zone_rules(self) -> list[ZoneCountRule]:
        return [r for r in self.rules if isinstance(r, ZoneCountRule)]

    def _apply_live_state(self, text: str, now: float) -> None:
        """Set every zone rule's count from Frigate's live snapshot."""
        try:
            cameras = json.loads(text)
        except ValueError:
            log.warning("ignoring unreadable camera_activity message")
            return
        if not isinstance(cameras, dict):
            return
        # Only cameras Frigate has processed a frame for carry an object list;
        # right after Frigate starts there may be none yet (it then publishes
        # every zone count itself).
        objects_by_camera = {
            cam: [o for o in data["objects"] if isinstance(o, dict)]
            for cam, data in cameras.items()
            if isinstance(data, dict) and isinstance(data.get("objects"), list)
        }
        if not objects_by_camera:
            return
        everything = [o for objs in objects_by_camera.values() for o in objs]
        with self.lock:
            self.last_message_at = now
            for rule in self._zone_rules():
                if rule.camera and rule.camera not in objects_by_camera:
                    continue  # that camera's state is not known yet
                count = sum(
                    1 for o in everything
                    if rule.zone in (o.get("current_zones") or [])
                    and str(o.get("label", "")).replace("-verified", "") == rule.object
                )
                if rule.last_value != count:
                    log.info("%s: %d %s in '%s' (from Frigate's live state)", rule.id, count, rule.object, rule.zone)
                rule.last_value, rule.last_value_at = count, now
                try:
                    self._evaluate(rule, now)
                except Exception:
                    log.exception("rule %s failed on live state", rule.id)

    def handle_message(self, topic: str, payload: bytes | str, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else payload
        if topic == self.activity_topic:
            if len(text) > MAX_ACTIVITY_CHARS:
                log.warning("ignoring oversized camera_activity (%d chars)", len(text))
                return
            self._apply_live_state(text, now)
            return
        if len(text) > MAX_PAYLOAD_CHARS:
            log.warning("ignoring oversized payload (%d chars) on %s", len(text), topic)
            return
        with self.lock:
            self.last_message_at = now
            for sub, rule in self._routes:
                if topic_matches_sub(sub, topic):
                    try:
                        rule.on_message(topic, text, now)
                        self._evaluate(rule, now)
                    except Exception:  # one bad message must never stop monitoring
                        log.exception("rule %s failed on %s=%r", rule.id, topic, text[:60])

    def set_link(self, connected: bool, now: float | None = None) -> None:
        """Report the MQTT broker connection state (from the MQTT thread)."""
        now = self.clock() if now is None else now
        with self.lock:
            for rule in self.rules:
                if isinstance(rule, LinkRule):
                    rule.set_connected(connected, now)
                    self._evaluate(rule, now)
                if connected and isinstance(rule, FrigateOfflineRule) and rule.watch_since is None:
                    rule.watch_since = now

    def tick(self, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        with self.lock:
            for rule in self.rules:
                self._evaluate(rule, now)
        for sink in self.sinks:  # e.g. the tower switching the buzzer off
            if hasattr(sink, "tick"):
                sink.tick()

    def acknowledge(self, alert_id: int | None = None) -> int:
        """Acknowledge one active alert (or all). Silences the buzzer."""
        now = self.clock()
        count = 0
        with self.lock:
            for alert in self.active.values():
                if alert.acked_at is None and (alert_id is None or alert.id == alert_id):
                    alert.acked_at = now
                    count += 1
                    for sink in self.sinks:
                        if hasattr(sink, "alert_acked"):
                            sink.alert_acked(alert)
        return count

    # ---- core ----------------------------------------------------------

    def _evaluate(self, rule: Rule, now: float) -> None:
        change = rule.debouncer.update(rule.raw(now, self.tz), now)
        if change is True:
            alert = Alert(
                rule_id=rule.id,
                rule_name=rule.name,
                rule_type=rule.type,
                severity=rule.severity,
                camera=rule.camera,
                message=rule.describe(),
                # Backdate to when the condition actually started.
                started_at=now - rule.debouncer.trigger_after,
            )
            self.active[rule.id] = alert
            self.history.append(alert)
            del self.history[: -self.history_size]
            log.warning("ALERT raised: %s - %s", rule.name, alert.message)
            self._emit("alert_raised", alert, rule)
        elif change is False:
            alert = self.active.pop(rule.id, None)
            if alert is not None:
                alert.ended_at = now
                log.info("ALERT cleared: %s", rule.name)
                self._emit("alert_cleared", alert, rule)

    def _emit(self, method: str, alert: Alert, rule: Rule) -> None:
        for sink in self.sinks:
            try:
                getattr(sink, method)(alert, rule)
            except Exception:  # one broken output must not stop the others
                log.exception("%s failed in %s", method, type(sink).__name__)

    # ---- introspection -------------------------------------------------

    def status(self) -> dict[str, Any]:
        now = self.clock()
        with self.lock:
            rules = []
            for r in self.rules:
                rules.append(
                    {
                        "id": r.id,
                        "name": r.name,
                        "type": r.type,
                        "camera": r.camera,
                        "severity": r.severity,
                        "in_schedule": r.in_schedule(now, self.tz),
                        "value": r.last_value,
                        "value_age": None if r.last_value_at is None else round(now - r.last_value_at, 1),
                        "condition": r.raw(now, self.tz),
                        "active": r.debouncer.active,
                        "pending_seconds": _round(r.debouncer.seconds_pending(now)),
                        "trigger_after": r.debouncer.trigger_after,
                        "clear_after": r.debouncer.clear_after,
                    }
                )
            return {
                "now": now,
                "uptime": round(now - self.started_at),
                "last_message_age": None if self.last_message_at is None else round(now - self.last_message_at, 1),
                "rules": rules,
                "active": [a.to_dict() for a in self.active.values()],
                "history": [a.to_dict() for a in reversed(self.history[-50:])],
            }


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 1)
