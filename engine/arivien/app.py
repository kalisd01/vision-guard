"""Entry point: python -m arivien.app --config /config/arivien.yml"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
import time
import zoneinfo

import paho.mqtt.client as mqtt
import uvicorn

from . import config as config_mod
from .engine import Engine
from .notify import Notifier
from .outputs import TowerController, make_driver
from .rules import build_offline_rule, build_rule
from .store import AlertStore
from .web import create_app

log = logging.getLogger("arivien")


def build(cfg: dict):
    tz = zoneinfo.ZoneInfo(cfg.get("timezone", "Asia/Kolkata"))
    site = cfg.get("site_name", "Arivien AI Box")
    rules = [build_rule(r) for r in cfg["rules"]]
    offline_cfg = cfg.get("frigate_offline", {})
    if offline_cfg.get("enabled", True):
        rules.append(build_offline_rule(offline_cfg))

    tower_cfg = cfg.get("tower", {})
    tower = TowerController(make_driver(tower_cfg), buzzer_seconds=float(tower_cfg.get("buzzer_seconds", 5)))
    store = AlertStore(cfg.get("database", "/data/arivien.db"))
    frigate = cfg.get("frigate", {})
    notifier = Notifier(cfg.get("notify", {}), frigate.get("api_url"), tz, site)

    # Order matters: the store assigns alert ids that the others display.
    engine = Engine(
        rules,
        topic_prefix=cfg["mqtt"].get("topic_prefix", "frigate"),
        tz=tz,
        sinks=[store, tower, notifier],
    )
    return engine, tower, store, site, frigate.get("ui_url")


def start_mqtt(cfg: dict, engine: Engine) -> mqtt.Client:
    m = cfg["mqtt"]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=m.get("client_id", "arivien-engine"))
    if m.get("username"):
        client.username_pw_set(m["username"], m.get("password"))
    client.reconnect_delay_set(1, 30)

    def on_connect(c, userdata, flags, reason, props):
        if reason.is_failure:
            log.error("MQTT connect failed: %s", reason)
            return
        subs = engine.subscriptions()
        log.info("MQTT connected; subscribing to %d topics", len(subs))
        for t in subs:
            c.subscribe(t, qos=1)

    def on_disconnect(c, userdata, flags, reason, props):
        log.warning("MQTT disconnected (%s); reconnecting", reason)

    def on_message(c, userdata, msg):
        engine.handle_message(msg.topic, msg.payload)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.connect_async(m.get("host", "mosquitto"), int(m.get("port", 1883)), keepalive=30)
    client.loop_start()
    return client


def main() -> None:
    p = argparse.ArgumentParser(description="Arivien Vision alert engine")
    p.add_argument("--config", default="/config/arivien.yml")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--log-level", default="INFO")
    args = p.parse_args()
    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    cfg = config_mod.load(args.config)
    engine, tower, store, site, ui_url = build(cfg)
    log.info("loaded %d rules: %s", len(engine.rules), ", ".join(r.id for r in engine.rules))
    client = start_mqtt(cfg, engine)

    stop = threading.Event()

    def ticker():
        while not stop.wait(1.0):
            engine.tick()

    threading.Thread(target=ticker, daemon=True, name="ticker").start()

    server = uvicorn.Server(uvicorn.Config(
        create_app(engine, tower, store, ui_url, site),
        host=args.host, port=args.port, log_level="warning",
    ))

    def shutdown(*_):
        stop.set()
        server.should_exit = True

    signal.signal(signal.SIGTERM, shutdown)
    try:
        server.run()
    finally:
        stop.set()
        client.loop_stop()
        tower.close()
        time.sleep(0.1)


if __name__ == "__main__":
    main()
