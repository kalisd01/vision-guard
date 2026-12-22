"""Checks for cameras, locks, phones and health, against small stand-in servers
on this computer: python -m unittest discover -s local/vision"""
import hashlib
import json
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import health
import net
from doors import Doors
from net import Trouble
from phone import Phone
from problems import BY_CODE, PLACES, PROBLEMS, SECTIONS

HERE = Path(__file__).parent


def right(header, method, user, password):
    """Check a digest login the way a camera does."""
    f = net.fields(header)
    algo = hashlib.sha256 if f.get("algorithm") == "SHA-256" else hashlib.md5

    def d(x):
        return algo(x.encode()).hexdigest()
    a, b = d(f"{user}:{f['realm']}:{password}"), d(f"{method}:{f['uri']}")
    mid = f"{f['nonce']}:{f['nc']}:{f['cnonce']}:{f['qop']}" if "qop" in f else f["nonce"]
    return f.get("username") == user and f["response"] == d(f"{a}:{mid}:{b}")


class RtspStub:
    """Answers the first RTSP question only; it has no video."""

    def __init__(self, good, user="admin", password="p@ss:1", extra='', always=None):
        self.good, self.login, self.extra, self.always, self.tries, self.asked = good, (user, password), extra, always, 0, []
        self.s = socket.create_server(("127.0.0.1", 0))
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            threading.Thread(target=self.talk, args=(c,), daemon=True).start()

    def talk(self, c):
        with c:
            while True:
                q = b""
                while b"\r\n\r\n" not in q:
                    part = c.recv(4096)
                    if not part:
                        return
                    q += part
                text = q.decode()
                url, n = text.split()[1], re.search(r"CSeq: (\d+)", text)[1]
                auth = re.search(r"Authorization: (.*)\r\n", text)
                path = url.split(f":{self.port}", 1)[1]
                body, more = "", ""
                if self.always:
                    line = self.always
                elif not auth or not right(auth[1], "DESCRIBE", *self.login):
                    self.tries += bool(auth)
                    line, more = "401 Unauthorized", f'WWW-Authenticate: Digest realm="cam", nonce="abc123"{self.extra}\r\n'
                elif path != self.good:
                    self.asked.append(path)
                    line = "404 Not Found"
                else:
                    line, body = "200 OK", "v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H265/90000\r\n"
                c.sendall(f"RTSP/1.0 {line}\r\nCSeq: {n}\r\n{more}Content-Length: {len(body)}\r\n\r\n{body}".encode())


class Web:
    """A web server whose answers come from one function."""

    def __init__(self, answer):
        self.calls = []

        class H(BaseHTTPRequestHandler):
            def go(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.calls.append((self.command, self.path, body, dict(self.headers)))
                code, head, data = answer(self.command, self.path, body, self.headers)
                self.send_response(code)
                for k, v in head.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_PUT = go

            def log_message(self, *_):
                pass
        outer = self
        self.s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.s.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.s.server_port}"
        self.host = self.url[7:]
        threading.Thread(target=self.s.serve_forever, daemon=True).start()

    def close(self):
        self.s.shutdown()
        self.s.server_close()


def temp(test):
    t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    test.addCleanup(t.cleanup)
    return Path(t.name)


class Cameras(unittest.TestCase):
    def test_right_password_works_with_every_kind_of_digest(self):
        for extra in ("", ', qop="auth"', ', qop="auth", algorithm=SHA-256', ', algorithm=MD5, opaque="x"'):
            s = RtspStub("/live", extra=extra)
            self.assertEqual(net.describe(net.with_login(f"rtsp://127.0.0.1:{s.port}/live", "admin", "p@ss:1")), "H265", extra)

    def test_wrong_password_is_tried_only_once(self):
        s = RtspStub("/x")
        with self.assertRaises(Trouble) as e:
            net.connect("127.0.0.1", "admin", "wrong", "hikvision", port=s.port)
        self.assertEqual((e.exception.code, s.tries), ("C2", 1))

    def test_wrong_password_with_unknown_make_is_tried_only_once(self):
        s = RtspStub("/x")
        with self.assertRaises(Trouble) as e, mock.patch.object(net, "onvif_streams", return_value=[]):
            net.connect("127.0.0.1", "admin", "wrong", "", port=s.port)
        self.assertEqual((e.exception.code, s.tries), ("C2", 1))

    def test_every_make_is_found_without_naming_it(self):
        for brand in ("hikvision", "dahua", "tapo", "ezviz", "reolink", "uniview", "axis", "hanwha", "vivotek"):
            good = net.paths(brand, 1, "admin", "p@ss:1")[0]
            s = RtspStub(good)
            with mock.patch.object(net, "onvif_streams", return_value=[]):
                got = net.connect("127.0.0.1", "admin", "p@ss:1", "", port=s.port)
            self.assertTrue(got[0]["url"].endswith(good), brand)

    def test_sharp_picture_and_recorder_channel(self):
        s = RtspStub("/Streaming/Channels/701")
        self.assertIn("/701", net.connect("127.0.0.1", "admin", "p@ss:1", "hikvision", 7, True, s.port)[0]["url"])

    def test_each_fault_has_its_own_code(self):
        for line, code in (("404 Not Found", "C3"), ("453 Not Enough Bandwidth", "C6"), ("403 Forbidden", "C2")):
            s = RtspStub("/", always=line)
            with self.assertRaises(Trouble) as e:
                net.describe(f"rtsp://127.0.0.1:{s.port}/")
            self.assertEqual(e.exception.code, code)
        w = Web(lambda *_: (200, {}, b"hello"))
        self.addCleanup(w.close)
        with self.assertRaises(Trouble) as e:
            net.describe(f"rtsp://{w.host}/")
        self.assertEqual(e.exception.code, "C4")

    def test_onvif_recorder_lists_every_camera_once_and_keeps_its_address(self):
        profiles = "".join(f'<t:Profiles token="p{c}{q}"><s:Name>Cam {c}</s:Name><s:VideoSourceConfiguration><s:SourceToken>src{c}</s:SourceToken>'
                           f'</s:VideoSourceConfiguration><s:Resolution><s:Width>{w}</s:Width><s:Height>{h}</s:Height></s:Resolution></t:Profiles>'
                           for c in (1, 2) for q, w, h in (("a", 2560, 1440), ("b", 704, 576), ("c", 352, 288)))

        def answer(_, path, body, head):
            t = body.decode()
            if "GetSystemDateAndTime" in t:
                x = "<UTCDateTime><Time><Hour>1</Hour><Minute>2</Minute><Second>3</Second></Time><Date><Year>2020</Year><Month>1</Month><Day>5</Day></Date></UTCDateTime>"
            elif "GetCapabilities" in t:
                x = "<Media><XAddr>http://10.9.9.9/onvif/media</XAddr></Media>".replace("10.9.9.9", "10.9.9.9:" + w.host.split(":")[1])
            elif "GetProfiles" in t:
                seen["time"] = re.search(r"<Created[^>]*>([^<]*)", t)[1]
                x = profiles
            else:
                x = f'<Uri>rtsp://10.9.9.9:554/{re.search("<ProfileToken>(.*?)<", t)[1]}</Uri>'
            return 200, {}, f'<e:E xmlns:e="e" xmlns:t="t" xmlns:s="s">{x}</e:E>'.encode()
        seen = {}
        w = Web(answer)
        self.addCleanup(w.close)
        with mock.patch.object(net, "describe", return_value="H264"), mock.patch.object(net, "ONVIF_PORTS", (int(w.host.split(":")[1]),)):
            got = net.connect("127.0.0.1", "admin", "p w")
        self.assertEqual([(g["name"], g["size"], g["url"]) for g in got], [
            (f"Cam {c}", [704, 576], f"rtsp://admin:p%20w@127.0.0.1:554/p{c}b") for c in (1, 2)])
        self.assertTrue(seen["time"].startswith("2020-01-05T01:02"))  # the camera's clock, not ours

    def test_answer_from_a_camera_is_read_and_hostile_xml_is_refused(self):
        x = ('<E xmlns:d="d"><d:Scopes>onvif://www.onvif.org/name/HIKVISION%20DS-2CD2043 onvif://www.onvif.org/hardware/DS-2CD2043</d:Scopes>'
             '<d:XAddrs>http://192.168.1.64/onvif/device_service http://[fe80::1]/x</d:XAddrs></E>').encode()
        hit = net.hello(x, "192.168.1.64")
        self.assertEqual((hit["service"], net.guess(hit["name"])), ("http://192.168.1.64/onvif/device_service", "hikvision"))
        self.assertIsNone(net.hello(b'<!DOCTYPE x [<!ENTITY a "b">]>' + x, "192.168.1.64"))

    def test_picture_address_is_read_with_a_login(self):
        jpeg = cv2.imencode(".jpg", np.full((90, 160, 3), 200, np.uint8))[1].tobytes()

        def answer(method, path, body, head):
            if not head.get("Authorization") or not right(head["Authorization"], method, "u", "p"):
                return 401, {"WWW-Authenticate": 'Digest realm="r", nonce="n", qop="auth"'}, b""
            return 200, {"Content-Type": "image/jpeg"}, jpeg
        w = Web(answer)
        self.addCleanup(w.close)
        c = net.Pictures(w.url.replace("//", "//u:p@") + "/snap.jpg?x=1")
        self.assertEqual([c.read()[1].shape for _ in range(2)], [(90, 160, 3)] * 2)
        with self.assertRaises(Trouble) as e:
            net.Pictures(w.url.replace("//", "//u:no@") + "/snap.jpg")
        self.assertEqual(e.exception.code, "C2")

    def test_login_is_never_sent_on_to_another_address(self):
        other = Web(lambda *_: (200, {}, b""))
        w = Web(lambda *_: (302, {"Location": other.url}, b""))
        self.addCleanup(other.close)
        self.addCleanup(w.close)
        with self.assertRaises(OSError):
            net.http("GET", w.url, headers={"Authorization": "Bearer secret"})
        self.assertEqual(other.calls, [])


class Locks(unittest.TestCase):
    def doors(self, say=lambda *a: None):
        d = Doors(temp(self), say)
        self.addCleanup(d.db.close)
        return d

    def test_home_assistant_lock(self):
        def answer(m, path, body, head):
            if head.get("Authorization") != "Bearer tok":
                return 401, {}, b""
            return 200, {}, b"[]" if m == "POST" else b'{"entity_id":"lock.front","state":"locked"}'
        w, d = Web(answer), self.doors()
        self.addCleanup(w.close)
        i = d.save(dict(name="Front", kind="ha", url=w.url, token="tok", entity="lock.front", code="1234", people=[7], slot=1))
        self.assertEqual(d.public()[0]["state"]["text"], "Locked")
        self.assertNotIn("tok", json.dumps(d.public()[0]["config"]))
        d.open(i, "screen", "Asha")
        self.assertEqual((w.calls[-1][1], json.loads(w.calls[-1][2])), ("/api/services/lock/unlock", {"entity_id": "lock.front", "code": "1234"}))
        self.assertEqual([(x["person"], x["result"]) for x in d.log()], [("Asha", "Unlocked")])
        d.save(dict(name="Main", kind="ha", url=w.url, token="", entity="lock.front", code=""), i)  # empty keeps the token
        with self.assertRaises(Trouble) as e:
            d.save(dict(name="X", kind="ha", url=w.url, token="bad", entity="lock.front"))
        self.assertEqual((e.exception.code, len(d.public())), ("L2", 1))
        self.assertNotIn(b"tok", (Path(d.db.execute("PRAGMA database_list").fetchone()[2])).read_bytes())

    def test_relay_switches_itself_back(self):
        for gen, want in ((1, "/relay/0?turn=on&timer=6"), (2, "/rpc/Switch.Set?id=0&on=true&toggle_after=6")):
            w, d = Web(lambda m, p, b, h, gen=gen: (200, {}, json.dumps({"gen": gen}).encode())), self.doors()
            self.addCleanup(w.close)
            d.open(d.save(dict(name="Gate", kind="shelly", host=w.host, seconds=6)), "screen")
            self.assertEqual(w.calls[-1][1], want)

    def test_door_stations_and_a_refusal(self):
        reply = dict(code=b"1")

        def answer(m, path, body, head):
            if not head.get("Authorization") or not right(head["Authorization"], m, "admin", "pw"):
                return 401, {"WWW-Authenticate": 'Digest realm="r", nonce="n", qop="auth"'}, b""
            return 200, {}, b"<ResponseStatus><statusCode>" + reply["code"] + b"</statusCode></ResponseStatus>"
        w, d = Web(answer), self.doors()
        self.addCleanup(w.close)
        i = d.save(dict(name="Lobby", kind="hikvision", host=w.host, user="admin", password="pw", door=2))
        d.open(i, "phone")
        self.assertEqual(w.calls[-1][:3], ("PUT", "/ISAPI/AccessControl/RemoteControl/door/2", b"<RemoteControlDoor><cmd>open</cmd></RemoteControlDoor>"))
        reply["code"] = b"4"
        with self.assertRaises(Trouble) as e:
            d.open(i, "phone")
        self.assertEqual((e.exception.code, d.public()[0]["state"]["ok"], d.log()[0]["result"] == "Unlocked"), ("L3", False, False))
        d.open(d.save(dict(name="Back", kind="dahua", host=w.host, user="admin", password="pw")), "screen")
        self.assertIn("action=openDoor&channel=1", w.calls[-1][1])

    def test_a_face_only_asks_and_never_opens(self):
        asked = []
        w, d = Web(lambda *_: (200, {}, b'{"gen":2}')), self.doors(lambda *a: asked.append(a[1:]))
        self.addCleanup(w.close)
        i = d.save(dict(name="Front", kind="shelly", host=w.host, people=[7], slot=1))
        for slot, pid in ((1, 8), (2, 7), (1, 7), (1, 7)):  # stranger, other camera, right, again at once
            d.at_camera(slot, pid, "Asha", 1)
        self.assertEqual(asked, [("Asha", 1)])
        self.assertFalse([c for c in w.calls if "Switch.Set" in c[1]])
        self.assertEqual([a["title"] for a in d.waiting()], ["Front"])
        d.asks[i]["until"] = 0
        self.assertEqual(d.waiting(), [])
        d.forget_person(7)
        self.assertEqual(d.public()[0]["people"], [])


class Phones(unittest.TestCase):
    def phone(self, answer=lambda *_: (200, {}, b"{}")):
        w = Web(answer)
        self.addCleanup(w.close)
        p = Phone(temp(self))
        p.use_ntfy(w.url)
        return p, w

    def wait(self, ok, seconds=5):
        end = time.time() + seconds
        while time.time() < end and not ok():
            time.sleep(0.02)
        self.assertTrue(ok())

    def test_message_in_any_language_and_picture_only_when_allowed(self):
        p, w = self.phone()
        p.say("alerts", "दरवाज़ा खुला", "Gate", b"JPEG", urgent=True)
        self.wait(lambda: w.calls)
        m, path, body, head = w.calls[0]
        self.assertEqual((m, path, body, head["Title"], head["Priority"]), ("POST", "/" + p.c["topic"], b"Gate", net_header("दरवाज़ा खुला"), "5"))
        p.change(dict(pictures=True))
        p.say("alerts", "x", "y", b"JPEG")
        self.wait(lambda: len(w.calls) == 2)
        self.assertEqual((w.calls[1][0], w.calls[1][2]), ("PUT", b"JPEG"))

    def test_kinds_can_be_switched_off_and_repeats_are_held_back(self):
        p, w = self.phone()
        p.change(dict(kinds=dict(people=False)))
        self.assertFalse(p.say("people", "x"))
        self.assertTrue(p.say("alerts", "x", same="cam1"))
        self.assertFalse(p.say("alerts", "x", same="cam1"))

    def test_unlock_button_works_once_and_only_when_allowed(self):
        opened = []
        p, w = self.phone()
        p.say("doors", "a", unlock=lambda: opened.append(1))
        self.assertEqual(p.codes, {})  # off until the user allows it
        p.change(dict(unlock=True))
        with mock.patch.object(p, "ntfy_answers", side_effect=lambda: time.sleep(0.2)):
            p.say("doors", "b", unlock=lambda: opened.append(1))
            self.wait(lambda: len(w.calls) == 2)
            button = json.loads(w.calls[1][3]["Actions"])[0]
            self.assertNotIn(p.c["topic"], button["url"])  # readers of the messages cannot press
            p.press("wrong")
            p.press(button["body"])
            p.press(button["body"])
            self.assertEqual(opened, [1])
            p.say("doors", "c", unlock=lambda: opened.append(1))
            code = next(iter(p.codes))
            p.codes[code] = (p.codes[code][0], time.time() - 1)
            p.press(code)
        self.assertEqual(opened, [1])

    def test_press_on_the_phone_reaches_the_door(self):
        opened, box = [], {}

        def answer(m, path, body, head):
            if path.endswith("/json?since=2m"):
                return 200, {}, "\n".join(json.dumps(x) for x in (dict(event="open"), dict(event="message", message="junk"), dict(event="message", message=box.get("code", "")))).encode()
            return 200, {}, b"{}"
        p, w = self.phone(answer)
        p.change(dict(unlock=True))
        p.say("doors", "b", unlock=lambda: opened.append(1))
        box["code"] = next(iter(p.codes), "")
        self.wait(lambda: opened == [1], 8)

    def test_message_waits_while_the_internet_is_down(self):
        state = dict(down=True)
        p, w = self.phone(lambda *_: (503 if state["down"] else 200, {}, b"{}"))
        p.say("alerts", "x")
        self.wait(lambda: p.code == "N2")
        state["down"] = False
        self.wait(lambda: p.last_ok and not p.error, 8)

    def test_settings_on_disk_are_unreadable_and_come_back(self):
        p, _ = self.phone()
        self.assertNotIn(p.c["topic"], p.file.read_text())
        self.assertEqual(Phone(p.file.parent).c["topic"], p.c["topic"])


def net_header(t):
    from phone import header
    return header(t)


class Health(unittest.TestCase):
    def test_log_and_support_file_hold_no_secrets(self):
        text = health.clean("rtsp://admin:p%40ss@192.168.1.64:554/x /user=a_password=geheim_channel=1 arivien-0123456789abcdef01234567 "
                            r"123456789:AAE3abcdefghijklmnopqrstuvwxyz012345 C:\Users\asha\x 127.0.0.1")
        for secret in ("p%40ss", "geheim", "0123456789abcdef", "AAE3", "asha", "192.168"):
            self.assertNotIn(secret, text)
        self.assertIn("127.0.0.1", text)

    def test_one_message_when_it_breaks_and_one_when_it_works(self):
        said = []
        w = health.Watch(lambda *a: said.append(a), 45)
        bad, ok = [health.item("Cameras", "Gate", "bad", "x", "C1")], [health.item("Cameras", "Gate", "ok", "x")]
        for t, checks in ((0, bad), (20, ok), (30, bad), (60, bad), (80, bad), (200, bad), (210, ok), (220, ok)):
            w(checks, 1000 + t)
        self.assertEqual([(a[0][:4], a[2]) for a in said], [("Gate", True), ("Gate", False)])

    def test_start_with_windows_can_be_switched_on_and_off(self):
        f = temp(self) / "Arivien.cmd"
        self.assertTrue(health.starts_itself(True, r"C:\some folder\start.bat", str(f)))
        self.assertIn(r'"C:\some folder\start.bat"', f.read_text())
        self.assertFalse(health.starts_itself(False, None, str(f)))

    def test_every_code_in_the_program_is_in_the_handbook(self):
        used = set()
        for f in ("app.py", "net.py", "doors.py", "phone.py", "ui.js"):
            used |= set(re.findall(r"""["' ]([SCDANPLRX]\d{1,2})["'. ]""", (HERE / f).read_text(encoding="utf-8")))
        self.assertGreater(len(used), 20)
        self.assertEqual(used - set(BY_CODE), set())
        self.assertEqual(len(BY_CODE), len(PROBLEMS))
        self.assertEqual({c for p in PLACES for _, c in p[3]} - set(BY_CODE), set())
        refs = {c for p in PROBLEMS for c in re.findall(r"\(([SCDANPLRX]\d+)\)", " ".join(p["do"] + [p["prevent"]]))}
        self.assertEqual(refs - set(BY_CODE), set())
        self.assertEqual({p["code"][0] for p in PROBLEMS}, set(SECTIONS))


if __name__ == "__main__":
    unittest.main()
