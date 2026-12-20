"""Entry point: python -m arivien.app --config /config/arivien.yml"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
import zoneinfo

import paho.mqtt.client as mqtt
import uvicorn
import yaml

from . import config as config_mod
from .engine import Engine
from .notify import Notifier
from .outputs import TowerController, make_driver
from .rules import build_link_rule, build_offline_rule, build_rule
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
    link_cfg = cfg.get("broker_link", {})
    if link_cfg.get("enabled", True):
        rules.append(build_link_rule(link_cfg))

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
    return engine, tower, store, site, frigate.get("ui_url"), cfg.get("web", {})


def start_mqtt(cfg: dict, engine: Engine) -> mqtt.Client:
    m = cfg["mqtt"]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=m.get("client_id", "arivien-engine"))
    if m.get("username"):
        client.username_pw_set(m["username"], m.get("password"))
    client.reconnect_delay_set(1, 30)
    # Never let an exception in a callback kill the network thread: a dead
    # thread means no more camera data while the dashboard still says "OK".
    client.suppress_exceptions = True
    engine.set_link(False)  # not connected yet; alerts if it never connects

    def on_connect(c, userdata, flags, reason, props):
        if reason.is_failure:
            log.error("MQTT connect failed: %s", reason)
            engine.set_link(False)
            return
        engine.set_link(True)
        subs = engine.subscriptions()
        log.info("MQTT connected; subscribing to %d topics", len(subs))
        for t in subs:
            c.subscribe(t, qos=1)

    def on_disconnect(c, userdata, flags, reason, props):
        log.warning("MQTT disconnected (%s); reconnecting", reason)
        engine.set_link(False)

    def on_message(c, userdata, msg):
        try:
            engine.handle_message(msg.topic, msg.payload)
        except Exception:
            log.exception("could not handle message on %s", msg.topic)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.connect_async(m.get("host", "mosquitto"), int(m.get("port", 1883)), keepalive=30)
    client.loop_start()
    return client


def _fatal(message: str) -> None:
    log.error("Cannot start: %s", message)
    sys.exit(2)


def main() -> None:
    p = argparse.ArgumentParser(description="Arivien Vision alert engine")
    p.add_argument("--config", default="/config/arivien.yml")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--log-level", default="INFO")
    args = p.parse_args()
    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    try:
        cfg = config_mod.load(args.config)
        engine, tower, store, site, ui_url, web_cfg = build(cfg)
    except FileNotFoundError as e:
        _fatal(f"file not found: {e.filename}")
    except yaml.YAMLError as e:
        _fatal(f"{args.config} is not valid YAML: {e}")
    except zoneinfo.ZoneInfoNotFoundError:
        _fatal(f"unknown timezone {cfg.get('timezone')!r} (use a name like Asia/Kolkata)")
    except (ValueError, KeyError, TypeError) as e:
        _fatal(f"problem in {args.config}: {e}")
    except ImportError as e:
        if e.name:
            _fatal(f"the tower driver needs a library that is not installed: {e.name}")
        _fatal(f"the tower driver could not start (is this the right hardware?): {e}")
    except OSError as e:
        _fatal(f"could not open a device or file: {e}")
    log.info("loaded %d rules: %s", len(engine.rules), ", ".join(r.id for r in engine.rules))
    client = start_mqtt(cfg, engine)

    stop = threading.Event()

    def ticker():
        while not stop.wait(1.0):
            engine.tick()

    threading.Thread(target=ticker, daemon=True, name="ticker").start()

    server = uvicorn.Server(uvicorn.Config(
        create_app(engine, tower, store, ui_url, site, web_cfg),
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
