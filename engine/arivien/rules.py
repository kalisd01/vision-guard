"""Rule types and the debounce state machine.

Everything here is pure: no MQTT, no I/O, no wall clock. Callers pass `now`
(epoch seconds) in, which keeps the logic testable with a fake clock.

A rule turns the latest Frigate data into a *raw condition* per evaluation:
  True  -> the bad thing is happening right now
  False -> all clear right now
  None  -> can't tell (unknown / neutral state such as "occluded"); timers pause

A `Debouncer` turns the noisy raw condition into a stable alert state:
the condition must hold for `trigger_after` seconds before the alert is
raised and be clear for `clear_after` seconds before it is cleared. This is
the main defence against false alarms from a hand over a tray, a worker
leaning out of frame for a moment, or a single bad detection.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


# --------------------------------------------------------------------------
# Debounce state machine
# --------------------------------------------------------------------------


@dataclass
class Debouncer:
    trigger_after: float
    clear_after: float
    active: bool = False
    # When the raw condition first disagreed with `active`; None if it agrees.
    pending_since: float | None = None

    def update(self, raw: bool | None, now: float) -> bool | None:
        """Feed the latest raw condition. Returns the new state on a change."""
        if raw is None or raw == self.active:
            self.pending_since = None
            return None
        if self.pending_since is None:
            self.pending_since = now
        needed = self.trigger_after if raw else self.clear_after
        if now - self.pending_since >= needed:
            self.active = raw
            self.pending_since = None
            return raw
        return None

    def seconds_pending(self, now: float) -> float | None:
        return None if self.pending_since is None else now - self.pending_since


# --------------------------------------------------------------------------
# Schedules (e.g. only watch the packing station during shift hours)
# --------------------------------------------------------------------------


@dataclass
class Window:
    days: list[str]
    start: dt.time
    end: dt.time

    def contains(self, t: dt.datetime) -> bool:
        day = DAYS[t.weekday()]
        now = t.time()
        if self.start <= self.end:
            return day in self.days and self.start <= now < self.end
        # Overnight window, e.g. 22:00-06:00: the part after midnight belongs
        # to the previous day's shift.
        if now >= self.start:
            return day in self.days
        prev_day = DAYS[(t.weekday() - 1) % 7]
        return prev_day in self.days and now < self.end


def parse_schedule(raw: list[dict[str, Any]] | None) -> list[Window]:
    windows = []
    for w in raw or []:
        days = [d.lower()[:3] for d in w.get("days", DAYS)]
        for d in days:
            if d not in DAYS:
                raise ValueError(f"unknown day {d!r} in schedule")
        windows.append(
            Window(
                days=days,
                start=dt.time.fromisoformat(w.get("start", "00:00")),
                end=dt.time.fromisoformat(w.get("end", "23:59:59")),
            )
        )
    return windows


# --------------------------------------------------------------------------
# Rules
# --------------------------------------------------------------------------


@dataclass
class Rule:
    id: str
    name: str
    camera: str | None
    severity: str  # "critical" | "warning" | "info"
    tower: bool  # drive the red light / buzzer
    notify: bool  # send webhook / WhatsApp / push
    debouncer: Debouncer
    schedule: list[Window] = field(default_factory=list)
    type: str = "base"
    last_value: Any = None
    last_value_at: float | None = None

    # Subclasses implement these.
    def topics(self, prefix: str) -> list[str]:
        raise NotImplementedError

    def on_message(self, topic: str, payload: str, now: float) -> None:
        raise NotImplementedError

    def condition(self) -> bool | None:
        raise NotImplementedError

    def describe(self) -> str:
        raise NotImplementedError

    # Shared behaviour.
    def in_schedule(self, now: float, tz: dt.tzinfo | None) -> bool:
        if not self.schedule:
            return True
        t = dt.datetime.fromtimestamp(now, tz)
        return any(w.contains(t) for w in self.schedule)

    def raw(self, now: float, tz: dt.tzinfo | None) -> bool | None:
        if not self.in_schedule(now, tz):
            return False
        return self.condition()


def _human(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    return f"{m} min" if s == 0 else f"{m} min {s} s"


def _int(payload: str) -> int | None:
    """Parse an object count. Anything that isn't a sane count is ignored.

    Frigate only ever sends small non-negative integers; "inf", "nan", huge or
    negative numbers mean a broken or hostile publisher, never a real count.
    """
    try:
        value = float(payload)
    except ValueError:
        return None
    if value != value or value < 0 or value > 10_000:  # NaN, negative, absurd
        return None
    return int(value)


@dataclass
class ZoneCountRule(Rule):
    """Base for rules driven by Frigate's per-zone object counts.

    Frigate publishes `frigate/<zone>/<object>` with the number of tracked
    objects (moving or stationary) currently in the zone, on every change and
    once at startup.
    """

    zone: str = ""
    object: str = "person"

    def topics(self, prefix: str) -> list[str]:
        return [f"{prefix}/{self.zone}/{self.object}"]

    def on_message(self, topic: str, payload: str, now: float) -> None:
        count = _int(payload)
        if count is not None:
            self.last_value, self.last_value_at = count, now


@dataclass
class AbsenceRule(ZoneCountRule):
    """Station absence: nobody in the workstation zone for too long."""

    type: str = "absence"

    def condition(self) -> bool | None:
        return None if self.last_value is None else self.last_value == 0

    def describe(self) -> str:
        return f"No {self.object} at '{self.zone}' for over {_human(self.debouncer.trigger_after)}"


@dataclass
class RestrictedZoneRule(ZoneCountRule):
    """Unauthorized entry: someone inside a zone that should stay empty."""

    type: str = "restricted_zone"
    max_count: int = 0

    def condition(self) -> bool | None:
        return None if self.last_value is None else self.last_value > self.max_count

    def describe(self) -> str:
        return f"{self.object.capitalize()} detected in restricted zone '{self.zone}'"


@dataclass
class ClassificationRule(Rule):
    """Right-vs-wrong check driven by a Frigate state classification model.

    Frigate publishes `frigate/<camera>/classification/<model>` with the class
    name whenever the predicted state of the cropped region changes. States in
    `bad_states` raise the alert, states in `good_states` clear it, and any
    other state (e.g. an `occluded` class trained on images of a hand over the
    tray) pauses the timers so occlusion can neither raise nor clear an alert.
    If `good_states` is empty, every state that isn't bad counts as good.
    """

    type: str = "classification"
    model: str = ""
    bad_states: list[str] = field(default_factory=list)
    good_states: list[str] = field(default_factory=list)

    def topics(self, prefix: str) -> list[str]:
        return [f"{prefix}/{self.camera}/classification/{self.model}"]

    def on_message(self, topic: str, payload: str, now: float) -> None:
        self.last_value, self.last_value_at = payload.strip(), now

    def condition(self) -> bool | None:
        state = self.last_value
        if state is None:
            return None
        if state in self.bad_states:
            return True
        if not self.good_states or state in self.good_states:
            return False
        return None

    def describe(self) -> str:
        return f"'{self.model}' on {self.camera} reports {self.last_value or 'a wrong state'}"


@dataclass
class FrigateOfflineRule(Rule):
    """Built-in health check: Frigate (and so all monitoring) is down.

    Frigate keeps `frigate/available` retained on the broker, so a running
    Frigate always answers as soon as we subscribe. If nothing has arrived
    `startup_grace` seconds after the broker link came up, Frigate never
    started (or uses another topic prefix), which is treated as offline.
    """

    type: str = "system"
    startup_grace: float = 60.0
    watch_since: float | None = None  # set by the engine when the link is up

    def raw(self, now: float, tz: dt.tzinfo | None) -> bool | None:
        if self.last_value is None:
            if self.watch_since is not None and now - self.watch_since >= self.startup_grace:
                return True
            return None
        return self.condition()

    def topics(self, prefix: str) -> list[str]:
        return [f"{prefix}/available"]

    def on_message(self, topic: str, payload: str, now: float) -> None:
        self.last_value, self.last_value_at = payload.strip().lower(), now

    def condition(self) -> bool | None:
        if self.last_value is None:
            return None
        return self.last_value != "online"

    def describe(self) -> str:
        if self.last_value is None:
            return "Frigate has not reported since startup: cameras are NOT being monitored"
        return "Frigate is offline: cameras are NOT being monitored"


@dataclass
class LinkRule(Rule):
    """Built-in health check: the engine has lost the MQTT broker.

    Without the broker no camera data arrives at all, so every other rule is
    blind. The engine feeds this rule its connection state directly.
    """

    type: str = "system"

    def topics(self, prefix: str) -> list[str]:
        return []

    def on_message(self, topic: str, payload: str, now: float) -> None:
        pass

    def set_connected(self, connected: bool, now: float) -> None:
        self.last_value, self.last_value_at = ("connected" if connected else "disconnected"), now

    def condition(self) -> bool | None:
        if self.last_value is None:
            return None
        return self.last_value != "connected"

    def describe(self) -> str:
        return "Lost connection to the camera message broker: cameras are NOT being monitored"


# --------------------------------------------------------------------------
# Construction from config
# --------------------------------------------------------------------------

RULE_TYPES = {
    "absence": AbsenceRule,
    "restricted_zone": RestrictedZoneRule,
    "classification": ClassificationRule,
}

# Per-type defaults for (trigger_after, clear_after) in seconds.
DEFAULT_TIMING = {
    "absence": (120.0, 5.0),
    "restricted_zone": (2.0, 10.0),
    "classification": (3.0, 3.0),
}


def build_rule(cfg: dict[str, Any]) -> Rule:
    rtype = cfg.get("type")
    if rtype not in RULE_TYPES:
        raise ValueError(f"rule {cfg.get('id')!r}: unknown type {rtype!r}")
    rid = cfg.get("id")
    if not rid:
        raise ValueError("every rule needs an id")

    trig_default, clear_default = DEFAULT_TIMING[rtype]
    debouncer = Debouncer(
        trigger_after=float(cfg.get("trigger_after", trig_default)),
        clear_after=float(cfg.get("clear_after", clear_default)),
    )
    common = dict(
        id=rid,
        name=cfg.get("name", rid),
        camera=cfg.get("camera"),
        severity=cfg.get("severity", "warning"),
        tower=bool(cfg.get("tower", True)),
        notify=bool(cfg.get("notify", True)),
        debouncer=debouncer,
        schedule=parse_schedule(cfg.get("schedule")),
    )

    if rtype in ("absence", "restricted_zone"):
        if not cfg.get("zone"):
            raise ValueError(f"rule {rid!r}: 'zone' is required")
        extra: dict[str, Any] = dict(zone=cfg["zone"], object=cfg.get("object", "person"))
        if rtype == "restricted_zone":
            extra["max_count"] = int(cfg.get("max_count", 0))
        return RULE_TYPES[rtype](**common, **extra)

    # classification
    for key in ("camera", "model", "bad_states"):
        if not cfg.get(key):
            raise ValueError(f"rule {rid!r}: {key!r} is required")
    return ClassificationRule(
        **common,
        model=cfg["model"],
        bad_states=list(cfg["bad_states"]),
        good_states=list(cfg.get("good_states", [])),
    )


def build_link_rule(cfg: dict[str, Any]) -> LinkRule:
    return LinkRule(
        id="broker_link",
        name="Monitoring link lost",
        camera=None,
        severity="critical",
        tower=bool(cfg.get("tower", True)),
        notify=bool(cfg.get("notify", True)),
        debouncer=Debouncer(
            trigger_after=float(cfg.get("trigger_after", 30)),
            clear_after=float(cfg.get("clear_after", 5)),
        ),
    )


def build_offline_rule(cfg: dict[str, Any]) -> FrigateOfflineRule:
    return FrigateOfflineRule(
        id="frigate_offline",
        name="Frigate offline",
        camera=None,
        severity="critical",
        tower=bool(cfg.get("tower", True)),
        notify=bool(cfg.get("notify", True)),
        debouncer=Debouncer(
            trigger_after=float(cfg.get("trigger_after", 30)),
            clear_after=float(cfg.get("clear_after", 5)),
        ),
        startup_grace=float(cfg.get("startup_grace", 60)),
    )
