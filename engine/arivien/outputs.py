"""Shop-floor outputs: red/green signal tower and buzzer, driven by a relay.

Drivers:
  mock   - logs only (development, demos without hardware)
  gpio   - Raspberry Pi GPIO pins wired to a relay board (gpiozero)
  serial - LCUS-type USB relay boards (CH340 serial, very common and cheap)

Every driver exposes `set(channel, on)` for the logical channels
`red`, `green` and `buzzer`. A channel left out of `pins` / `relays` is
simply not wired, so a buzzer-only "room chime" is a tower with one channel.

A site can have several named towers (one per lane, bay or room): each rule
says which tower(s) it drives. Towers on the same USB relay board share the
serial port.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Protocol

log = logging.getLogger(__name__)

CHANNELS = ("red", "green", "buzzer")
TOWER_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")


class RelayDriver(Protocol):
    def set(self, channel: str, on: bool) -> None: ...
    def close(self) -> None: ...


class MockDriver:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.state = {c: False for c in CHANNELS}
        self.name = cfg.get("_name", "default")

    def set(self, channel: str, on: bool) -> None:
        if self.state.get(channel) != on:
            log.info("[tower:mock:%s] %s -> %s", self.name, channel, "ON" if on else "off")
        self.state[channel] = on

    def close(self) -> None:
        pass


class GpioDriver:
    """Pi GPIO -> relay module. `pins` maps channel -> BCM pin number.

    Many cheap relay boards are active-low; set `active_high: false` for those.
    """

    def __init__(self, cfg: dict[str, Any]) -> None:
        from gpiozero import OutputDevice  # imported lazily: Pi-only dependency

        active_high = bool(cfg.get("active_high", True))
        self.devices = {
            ch: OutputDevice(pin, active_high=active_high, initial_value=False)
            for ch, pin in cfg["pins"].items()
        }

    def set(self, channel: str, on: bool) -> None:
        dev = self.devices.get(channel)
        if dev is not None:
            dev.on() if on else dev.off()

    def close(self) -> None:
        for dev in self.devices.values():
            dev.off()
            dev.close()


class SerialRelayDriver:
    """LCUS-1/2/4 USB relay boards: 4-byte frames A0 <ch> <state> <checksum>.

    `relays` maps channel -> relay number on the board (1-based).
    """

    # One open port per device path, shared by every tower wired to that
    # board (e.g. lane 1 on relays 1-2 and lane 2 on relays 3-4 of an LCUS-4).
    _ports: dict[str, list] = {}  # path -> [serial port, lock, users]
    _ports_lock = threading.Lock()

    def __init__(self, cfg: dict[str, Any]) -> None:
        import serial  # pyserial, imported lazily

        self.path = cfg.get("port", "/dev/ttyUSB0")
        self.relays = cfg["relays"]
        with self._ports_lock:
            entry = self._ports.get(self.path)
            if entry is None:
                entry = [serial.Serial(self.path, int(cfg.get("baud", 9600)), timeout=1), threading.Lock(), 0]
                self._ports[self.path] = entry
            entry[2] += 1
        self.port, self.lock = entry[0], entry[1]

    def set(self, channel: str, on: bool) -> None:
        num = self.relays.get(channel)
        if num is None:
            return
        state = 1 if on else 0
        frame = bytes([0xA0, num, state, (0xA0 + num + state) & 0xFF])
        with self.lock:
            self.port.write(frame)

    def close(self) -> None:
        for ch in self.relays:
            self.set(ch, False)
        with self._ports_lock:
            entry = self._ports.get(self.path)
            if entry is not None:
                entry[2] -= 1
                if entry[2] <= 0:
                    del self._ports[self.path]
                    self.port.close()


DRIVERS = {"mock": MockDriver, "gpio": GpioDriver, "serial": SerialRelayDriver}


def make_driver(cfg: dict[str, Any]) -> RelayDriver:
    name = cfg.get("driver", "mock")
    if name not in DRIVERS:
        raise ValueError(f"unknown tower driver {name!r} (use one of {sorted(DRIVERS)})")
    return DRIVERS[name](cfg)


class TowerController:
    """Alert sink that keeps the tower light in sync with active alerts.

    - Red while any tower-enabled alert is active, green otherwise.
    - Buzzer sounds when an alert is raised: for `buzzer_seconds`, or until
      acknowledged if `buzzer_seconds` is 0. Acknowledging silences it.
    """

    def __init__(self, driver: RelayDriver, buzzer_seconds: float = 5.0, clock=time.time,
                 name: str = "default") -> None:
        self.driver = driver
        self.name = name
        self.buzzer_seconds = buzzer_seconds
        self.clock = clock
        self.tower_alerts: dict[str, Any] = {}  # rule_id -> alert
        self.buzzer_until: float | None = None
        self.lock = threading.Lock()
        self._apply()

    # AlertSink interface
    def _mine(self, rule) -> bool:
        return bool(rule.tower) and self.name in getattr(rule, "towers", ["default"])

    def alert_raised(self, alert, rule) -> None:
        if not self._mine(rule):
            return
        with self.lock:
            self.tower_alerts[rule.id] = alert
            self.buzzer_until = (
                float("inf") if self.buzzer_seconds <= 0 else self.clock() + self.buzzer_seconds
            )
            self._apply()

    def alert_cleared(self, alert, rule) -> None:
        with self.lock:
            self.tower_alerts.pop(rule.id, None)
            if not self.tower_alerts:
                self.buzzer_until = None
            self._apply()

    def alert_acked(self, alert) -> None:
        with self.lock:
            if not any(a is alert for a in self.tower_alerts.values()):
                return
            if all(a.acked_at is not None for a in self.tower_alerts.values()):
                self.buzzer_until = None
                self._apply()

    def tick(self) -> None:
        with self.lock:
            if self.buzzer_until is not None and self.clock() >= self.buzzer_until:
                self.buzzer_until = None
                self._apply()

    def test(self, seconds: float = 2.0) -> None:
        """Cycle every channel so an installer can check the wiring."""
        for ch in CHANNELS:
            self.driver.set(ch, True)
            time.sleep(seconds / len(CHANNELS))
            self.driver.set(ch, False)
        with self.lock:
            self._apply()

    def state(self) -> dict[str, bool]:
        with self.lock:
            return self._desired()

    def _desired(self) -> dict[str, bool]:
        alarm = bool(self.tower_alerts)
        return {"red": alarm, "green": not alarm, "buzzer": self.buzzer_until is not None}

    def _apply(self) -> None:
        for ch, on in self._desired().items():
            try:
                self.driver.set(ch, on)
            except Exception:
                log.exception("relay write failed for %s", ch)

    def close(self) -> None:
        self.driver.close()


class TowerGroup:
    """All the site's towers behind one alert sink.

    `towers["default"]` is the main tower (the top-level `tower:` block);
    others come from `towers:` and are picked per rule with `tower: <name>`.
    """

    def __init__(self, towers: dict[str, TowerController]) -> None:
        if "default" not in towers:
            raise ValueError("a 'default' tower is required")
        self.towers = towers

    def alert_raised(self, alert, rule) -> None:
        for t in self.towers.values():
            t.alert_raised(alert, rule)

    def alert_cleared(self, alert, rule) -> None:
        for t in self.towers.values():
            t.alert_cleared(alert, rule)

    def alert_acked(self, alert) -> None:
        for t in self.towers.values():
            t.alert_acked(alert)

    def tick(self) -> None:
        for t in self.towers.values():
            t.tick()

    def test(self, name: str | None = None, seconds: float = 2.0) -> None:
        for n, t in self.towers.items():
            if name is None or n == name:
                t.test(seconds)

    def state(self) -> dict[str, bool]:
        """The main tower's lights (kept for older dashboards and scripts)."""
        return self.towers["default"].state()

    def states(self) -> dict[str, dict[str, bool]]:
        return {n: t.state() for n, t in self.towers.items()}

    def close(self) -> None:
        for t in self.towers.values():
            try:
                t.close()
            except Exception:
                log.exception("could not close tower %s", t.name)


def build_towers(cfg: dict[str, Any], clock=time.time) -> TowerGroup:
    """Build the main `tower:` plus any named `towers:` from the config."""
    specs: dict[str, dict[str, Any]] = {"default": dict(cfg.get("tower") or {})}
    extra = cfg.get("towers") or {}
    if not isinstance(extra, dict):
        raise ValueError("'towers' must map a tower name to its settings")
    for name, spec in extra.items():
        if name == "default":
            raise ValueError("'default' is the main tower; configure it under 'tower'")
        if not TOWER_NAME.fullmatch(str(name)):
            raise ValueError(f"tower name {str(name)!r}: use letters, digits, '_' or '-' (up to 40)")
        if not isinstance(spec, dict):
            raise ValueError(f"tower {name!r}: settings must be a mapping")
        specs[str(name)] = dict(spec)

    # Two towers on the same GPIO pin would fight over it.
    used: dict[int, str] = {}
    for name, spec in specs.items():
        if spec.get("driver", "mock") == "gpio":
            for ch, pin in (spec.get("pins") or {}).items():
                if pin in used:
                    raise ValueError(f"GPIO pin {pin} is used by tower {used[pin]!r} and tower {name!r}")
                used[pin] = name
                if ch not in CHANNELS:
                    raise ValueError(f"tower {name!r}: unknown channel {ch!r} (use {', '.join(CHANNELS)})")

    towers: dict[str, TowerController] = {}
    try:
        for name, spec in specs.items():
            towers[name] = TowerController(
                make_driver({**spec, "_name": name}),
                buzzer_seconds=float(spec.get("buzzer_seconds", 5)),
                clock=clock,
                name=name,
            )
    except Exception:
        for t in towers.values():
            t.close()
        raise
    return TowerGroup(towers)
