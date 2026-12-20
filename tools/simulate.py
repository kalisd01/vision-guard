"""Replay a scripted shop-floor scenario as Frigate MQTT messages.

Lets you demo the engine, tower light and notifications with no cameras:
    python tools/simulate.py --host localhost [--user u --password p] [--loop]
Topic names match the example config/arivien.yml.
"""

import argparse
import os
import time

import paho.mqtt.client as mqtt

P = "frigate"
# (seconds to wait before publishing, topic, payload, narration)
SCENARIO = [
    (0, f"{P}/available", "online", "Frigate online"),
    (0, f"{P}/packing_station/person", "1", "operator at packing station"),
    (0, f"{P}/stockroom_floor/person", "0", "stockroom empty"),
    (0, f"{P}/bench/classification/white_tray", "correct", "tray correct"),
    (5, f"{P}/bench/classification/white_tray", "occluded", "hand over the tray (ignored)"),
    (4, f"{P}/bench/classification/white_tray", "correct", "tray correct again"),
    (4, f"{P}/bench/classification/white_tray", "wrong_item", "amber bottle placed in white tray"),
    (8, f"{P}/bench/classification/white_tray", "correct", "bottle removed"),
    (6, f"{P}/stockroom_floor/person", "1", "person enters stockroom"),
    (6, f"{P}/stockroom_floor/person", "0", "person leaves stockroom"),
    (4, f"{P}/packing_station/person", "0", "operator walks away"),
    (20, f"{P}/packing_station/person", "1", "operator returns"),
    (20, None, None, "scenario finished"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--user", default=os.environ.get("MQTT_USER"))
    ap.add_argument("--password", default=os.environ.get("MQTT_PASSWORD"))
    ap.add_argument("--speed", type=float, default=1.0, help="time multiplier, 2 = twice as fast")
    ap.add_argument("--loop", action="store_true")
    a = ap.parse_args()

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="arivien-simulator")
    if a.user:
        c.username_pw_set(a.user, a.password)
    for attempt in range(30):
        try:
            c.connect(a.host, a.port)
            break
        except OSError:
            time.sleep(2)
    c.loop_start()
    while True:
        for wait, topic, payload, note in SCENARIO:
            time.sleep(wait / a.speed)
            if topic:
                c.publish(topic, payload, qos=1, retain=topic.endswith("/available"))
            print(f"[sim] {note}" + (f"  ({topic} = {payload})" if topic else ""), flush=True)
        if not a.loop:
            break
    c.loop_stop()


if __name__ == "__main__":
    main()
