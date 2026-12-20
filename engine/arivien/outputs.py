"""Shop-floor outputs: red/green signal tower and buzzer, driven by a relay.

Drivers:
  mock   - logs only (development, demos without hardware)
  gpio   - Raspberry Pi GPIO pins wired to a relay board (gpiozero)
  serial - LCUS-type USB relay boards (CH340 serial, very common and cheap)

Every driver exposes `set(channel, on)` for the logical channels
`red`, `green` and `buzzer`.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Protocol

log = logging.getLogger(__name__)

CHANNELS = ("red", "green", "buzzer")


class RelayDriver(Protocol):
    def set(self, channel: str, on: bool) -> None: ...
    def close(self) -> None: ...


class MockDriver:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.state = {c: False for c in CHANNELS}

    def set(self, channel: str, on: bool) -> None:
        if self.state.get(channel) != on:
            log.info("[tower:mock] %s -> %s", channel, "ON" if on else "off")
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

    def __init__(self, cfg: dict[str, Any]) -> None:
        import serial  # pyserial, imported lazily

        self.port = serial.Serial(cfg.get("port", "/dev/ttyUSB0"), int(cfg.get("baud", 9600)), timeout=1)
        self.relays = cfg["relays"]
        self.lock = threading.Lock()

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

    def __init__(self, driver: RelayDriver, buzzer_seconds: float = 5.0, clock=time.time) -> None:
        self.driver = driver
        self.buzzer_seconds = buzzer_seconds
        self.clock = clock
        self.tower_alerts: dict[str, Any] = {}  # rule_id -> alert
        self.buzzer_until: float | None = None
        self.lock = threading.Lock()
        self._apply()

    # AlertSink interface
    def alert_raised(self, alert, rule) -> None:
        if not rule.tower:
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
