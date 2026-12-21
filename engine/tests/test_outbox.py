"""Notifications are kept until delivered: internet outages and reboots lose nothing."""

import time

import httpx

from arivien.engine import Alert
from arivien.notify import Notifier
from arivien.rules import build_rule

RULE = build_rule({"id": "stock", "type": "restricted_zone", "zone": "s"})


class Phone:
    """A channel that is 'offline' until switched on, recording what arrives."""

    def __init__(self, online=True):
        self.online, self.got, self.calls = online, [], 0

    def send(self, event, alert, text, snapshot):
        self.calls += 1
        if not self.online:
            raise httpx.ConnectError("no internet")
        self.got.append((event, alert["rule_id"], text, snapshot))


def alert(rid="stock", t=None):
    return Alert(rid, "Stockroom", "restricted_zone", "critical", None, "Person in stockroom", t or time.time())


def wait_for(cond, timeout=4):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        time.sleep(0.02)
    return cond()


def notifier(tmp_path, phone, **cfg):
    n = Notifier({"retry_delays": [0.02], "cooldown_seconds": 0, **cfg}, None, db_path=str(tmp_path / "a.db"))
    n.channels = [("phone", phone)]
    return n


def test_long_outage_message_still_delivered(tmp_path):
    phone = Phone(online=False)
    n = notifier(tmp_path, phone)
    n.alert_raised(alert(), RULE)
    assert wait_for(lambda: phone.calls > 10)  # the old code gave up after 5
    assert n.waiting() == 1
    phone.online = True
    assert wait_for(lambda: phone.got)
    assert n.waiting() == 0


def test_message_survives_a_reboot(tmp_path, monkeypatch):
    import arivien.notify as notify_mod
    phone = Phone(online=False)
    n = Notifier({"retry_delays": [0.02]}, None, db_path=str(tmp_path / "a.db"))
    n.channels = [("webhook", phone)]
    n.alert_raised(alert(), RULE)
    assert wait_for(lambda: phone.calls >= 1)
    # Power cut. The box restarts with the same config and the internet back.
    phone2 = Phone(online=True)
    monkeypatch.setattr(notify_mod, "WebhookChannel", lambda cfg, http: phone2)
    Notifier({"retry_delays": [0.02], "webhook": {"url": "http://hook"}}, None, db_path=str(tmp_path / "a.db"))
    assert wait_for(lambda: phone2.got)
    assert phone2.got[0][1] == "stock"


def test_late_message_says_it_is_late(tmp_path):
    phone = Phone()
    n = notifier(tmp_path, phone)
    n.outbox.add("phone", "raised", alert().to_dict(), "🚨 Shop: Stockroom", None, None, time.time() - 600)
    n._wake("phone", phone)
    assert wait_for(lambda: phone.got)
    assert phone.got[0][2].startswith("⏱ Sent 10 min late")


def test_messages_keep_their_order_after_an_outage(tmp_path):
    phone = Phone(online=False)
    n = notifier(tmp_path, phone)
    for i in range(3):
        a = alert(f"r{i}")
        n.alert_raised(a, build_rule({"id": f"r{i}", "type": "restricted_zone", "zone": "s"}))
    assert wait_for(lambda: n.waiting() == 3)
    phone.online = True
    assert wait_for(lambda: len(phone.got) == 3)
    assert [g[1] for g in phone.got] == ["r0", "r1", "r2"]


def test_refused_message_is_not_retried_and_does_not_block(tmp_path):
    class Picky(Phone):
        def send(self, event, alert, text, snapshot):
            self.calls += 1
            if alert["rule_id"] == "bad":
                req = httpx.Request("POST", "http://x")
                raise httpx.HTTPStatusError("401", request=req, response=httpx.Response(401, request=req))
            self.got.append(alert["rule_id"])
    phone = Picky()
    n = notifier(tmp_path, phone)
    n.alert_raised(alert("bad"), build_rule({"id": "bad", "type": "restricted_zone", "zone": "s"}))
    n.alert_raised(alert("good"), build_rule({"id": "good", "type": "restricted_zone", "zone": "s"}))
    assert wait_for(lambda: phone.got == ["good"])
    time.sleep(0.2)
    assert phone.calls == 2 and n.waiting() == 0


def test_server_error_is_retried(tmp_path):
    class Busy(Phone):
        def send(self, event, alert, text, snapshot):
            self.calls += 1
            if self.calls < 3:
                req = httpx.Request("POST", "http://x")
                raise httpx.HTTPStatusError("503", request=req, response=httpx.Response(503, request=req))
            self.got.append(alert["rule_id"])
    phone = Busy()
    n = notifier(tmp_path, phone)
    n.alert_raised(alert(), RULE)
    assert wait_for(lambda: phone.got == ["stock"]) and phone.calls == 3


def test_snapshot_kept_for_later(tmp_path):
    phone = Phone(online=False)
    n = notifier(tmp_path, phone)
    n.outbox.add("phone", "raised", alert().to_dict(), "t", None, b"\xff\xd8jpeg", time.time())
    n._wake("phone", phone)
    assert wait_for(lambda: phone.calls >= 1)
    phone.online = True
    assert wait_for(lambda: phone.got) and phone.got[0][3] == b"\xff\xd8jpeg"


def test_channel_removed_from_config_drops_its_waiting_messages(tmp_path):
    phone = Phone(online=False)
    n = notifier(tmp_path, phone)
    n.alert_raised(alert(), RULE)
    assert wait_for(lambda: n.waiting() == 1)
    n2 = Notifier({}, None, db_path=str(tmp_path / "a.db"))  # no channels configured any more
    assert n2.waiting() == 0


def test_dashboard_shows_waiting_messages_and_missing_password(tmp_path):
    from fastapi.testclient import TestClient
    from arivien.engine import Engine
    from arivien.outputs import build_towers
    from arivien.store import AlertStore
    from arivien.web import create_app
    phone = Phone(online=False)
    n = notifier(tmp_path, phone)
    eng = Engine([RULE], sinks=[n])
    n.alert_raised(alert(), RULE)
    assert wait_for(lambda: n.waiting() == 1)
    open_app = TestClient(create_app(eng, build_towers({}), AlertStore(str(tmp_path / "b.db")), None, "QA", {}))
    s = open_app.get("/api/status").json()
    assert s["notify_waiting"] == 1 and s["login"] is False
    page = open_app.get("/").text
    assert 'id="nologin"' in page and 'id="waiting"' in page
    locked = TestClient(create_app(eng, build_towers({}), AlertStore(str(tmp_path / "c.db")), None, "QA",
                                   {"password": "pw"}))
    assert locked.get("/api/status", auth=("admin", "pw")).json()["login"] is True
