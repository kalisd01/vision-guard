"""Talking to cameras and other devices on the network: finding cameras (ONVIF),
working out their video address, saying exactly why one does not answer, and
reading picture-only (HTTP) cameras. Only the Python standard library."""
import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import cv2
import numpy as np


class Trouble(Exception):
    """A problem with its handbook code, such as C2."""

    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


NO_ANSWER = "The camera does not answer at this address."
WRONG_LOGIN = "The camera refused the user name or password."
NO_STREAM = "The camera answered, but not at this video address."


# ---------------------------------------------------------------- passwords
def fields(header):
    return {k.lower(): a or b for k, a, b in re.findall(r'(\w+)=(?:"([^"]*)"|([^\s,]+))', header)}


def authorise(challenges, method, uri, user, password):
    """The Authorization header for a list of WWW-Authenticate headers."""
    digests = [c for c in challenges if c.lower().startswith("digest")]
    digests.sort(key=lambda c: "sha-256" not in c.lower())
    for c in digests:
        f = fields(c)
        name = f.get("algorithm", "MD5").upper()
        algo = {"MD5": hashlib.md5, "SHA-256": hashlib.sha256}.get(name)
        if not algo:
            continue

        def d(x):
            return algo(x.encode()).hexdigest()
        a, b = d(f'{user}:{f.get("realm", "")}:{password}'), d(f"{method}:{uri}")
        out = f'Digest username="{user}", realm="{f.get("realm", "")}", nonce="{f.get("nonce", "")}", uri="{uri}"'
        if "auth" in re.split(r"[\s,]+", f.get("qop", "")):
            cn = secrets.token_hex(8)
            out += f', qop=auth, nc=00000001, cnonce="{cn}", response="{d(f"""{a}:{f["nonce"]}:00000001:{cn}:auth:{b}""")}"'
        else:
            out += f', response="{d(f"""{a}:{f.get("nonce", "")}:{b}""")}"'
        if "algorithm" in f:
            out += f', algorithm={f["algorithm"]}'
        return out + (f', opaque="{f["opaque"]}"' if "opaque" in f else "")
    if any(c.lower().startswith("basic") for c in challenges):
        return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def split_login(url):
    """(address without login, user, password)"""
    u = urlsplit(url)
    bare = urlunsplit((u.scheme, u.netloc.rsplit("@", 1)[-1], u.path, u.query, ""))
    return bare, unquote(u.username or ""), unquote(u.password or "")


def with_login(url, user, password):
    u = urlsplit(url)
    login = f'{quote(user, safe="")}:{quote(password, safe="")}@' if user else ""
    return urlunsplit((u.scheme, login + u.netloc.rsplit("@", 1)[-1], u.path, u.query, ""))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Logins must never be passed on to another address."""

    def redirect_request(self, *_):
        return None


def private(host):
    """True for an address inside this building."""
    try:
        return all(ipaddress.ip_address(a[4][0].split("%")[0]).is_private for a in socket.getaddrinfo(host, None))
    except (OSError, ValueError):
        return False


def http(method, url, body=None, headers=None, user="", password="", timeout=8, raw=False, limit=20_000_000):
    """One request, with a basic or digest login when asked. Devices inside the
    building use home-made certificates, so those are accepted only there."""
    bare, u, p = split_login(url)
    user, password = user or u, password or p
    handlers = [NoRedirect]
    if bare.startswith("https") and private(urlsplit(bare).hostname):
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    data = body.encode() if isinstance(body, str) else body

    def go(extra):
        return opener.open(urllib.request.Request(bare, data, {**(headers or {}), **extra}, method=method), timeout=timeout)
    try:
        r = go({})
    except urllib.error.HTTPError as e:
        if e.code != 401 or not user:
            raise
        t = urlsplit(bare)
        auth = authorise(e.headers.get_all("WWW-Authenticate") or [], method,
                         (t.path or "/") + ("?" + t.query if t.query else ""), user, password)
        if not auth:
            raise
        r = go({"Authorization": auth})
    if raw:
        return r
    with r:
        return r.read(limit)


# ---------------------------------------------------------------- RTSP
def describe(url, timeout=5):
    """Ask an RTSP camera for one video address without opening the video.
    Returns the video format. Raises Trouble that says what is wrong. A login
    is tried once only, because many cameras lock after a few wrong ones."""
    bare, user, password = split_login(url)
    u = urlsplit(bare)
    try:
        s = socket.create_connection((u.hostname, u.port or 554), timeout)
    except ConnectionRefusedError:
        raise Trouble("C4", "The device answers, but its video service (RTSP) is off or uses another port.")
    except OSError:
        raise Trouble("C1", NO_ANSWER)
    with s:
        s.settimeout(timeout)

        def ask(n, extra=""):
            s.sendall(f"DESCRIBE {bare} RTSP/1.0\r\nCSeq: {n}\r\nAccept: application/sdp\r\n"
                      f"User-Agent: Arivien\r\n{extra}\r\n".encode())
            got = b""
            while b"\r\n\r\n" not in got and len(got) < 65536:
                part = s.recv(4096)
                if not part:
                    break
                got += part
            head, _, rest = got.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            m = re.match(r"RTSP/\d\.\d (\d+)", lines[0])
            if not m:
                raise Trouble("C4", "Something answers there, but it is not an RTSP camera.")
            named = [(k.strip().lower(), v.strip()) for k, _, v in (x.partition(":") for x in lines[1:])]
            size = next((int(v) for k, v in named if k == "content-length" and v.isdigit()), 0)
            while len(rest) < min(size, 65536):
                part = s.recv(4096)
                if not part:
                    break
                rest += part
            return int(m[1]), [v for k, v in named if k == "www-authenticate"], rest.decode("latin-1")
        try:
            status, wants, text = ask(1)
            if status == 401 and user:
                auth = authorise(wants, "DESCRIBE", bare, user, password)
                if auth:
                    status, _, text = ask(2, f"Authorization: {auth}\r\n")
        except OSError:
            raise Trouble("C1", "The camera stopped answering. It may be restarting or have too many viewers.")
    if status in (401, 403):
        raise Trouble("C2", WRONG_LOGIN if user else "This camera needs a user name and password.")
    if status == 453 or status == 503:
        raise Trouble("C6", "The camera has too many viewers. Close other apps that show it.")
    if status != 200:
        raise Trouble("C3", NO_STREAM)
    kinds = re.findall(r"a=rtpmap:\d+ ([\w-]+)/90000", text)
    return next((k.upper() for k in kinds if k.upper() in ("H264", "H265", "HEVC", "JPEG", "MP4V-ES", "AV1")), kinds[0] if kinds else "")


# The address of the light and the sharp picture, per make. {c} is the channel
# on a recorder. Checked one after another until the camera accepts one.
BRANDS = {
    "hikvision": ("Hikvision, HiLook, Prama", ("/Streaming/Channels/{c}02", "/Streaming/Channels/{c}01")),
    "dahua": ("Dahua, CP Plus, Imou, Amcrest", ("/cam/realmonitor?channel={c}&subtype=1", "/cam/realmonitor?channel={c}&subtype=0")),
    "tapo": ("TP-Link Tapo, VIGI", ("/stream2", "/stream1")),
    "ezviz": ("EZVIZ", ("/h264/ch{c}/sub/av_stream", "/h264/ch{c}/main/av_stream")),
    "reolink": ("Reolink", ("/h264Preview_{c:02}_sub", "/h264Preview_{c:02}_main")),
    "uniview": ("Uniview (UNV)", ("/unicast/c{c}/s1/live", "/unicast/c{c}/s0/live", "/media/video2", "/media/video1")),
    "axis": ("Axis", ("/axis-media/media.amp?resolution=1280x720", "/axis-media/media.amp")),
    "hanwha": ("Hanwha, Samsung Wisenet", ("/profile3/media.smp", "/profile2/media.smp")),
    "bosch": ("Bosch", ("/?inst=2", "/?inst=1")),
    "vivotek": ("Vivotek", ("/live2.sdp", "/live.sdp")),
    "foscam": ("Foscam", ("/videoSub", "/videoMain")),
    "xm": ("Unbranded recorder (XMEye)", ("/user={u}_password={p}_channel={c}_stream=1.sdp", "/user={u}_password={p}_channel={c}_stream=0.sdp")),
    "other": ("Other or not sure", ("/live/ch1", "/live/ch0", "/live1", "/live0", "/11", "/12", "/0/video1", "/video1",
                                    "/ch0_1.h264", "/ch0_0.h264", "/onvif1", "/live.sdp", "/live", "/stream", "/")),
}


def paths(brand, channel, user, password):
    def fill(p):
        return p.format(c=channel, u=quote(user, safe=""), p=quote(password, safe=""))
    if brand in BRANDS and brand != "other":
        return [fill(p) for p in BRANDS[brand][1]]
    return [fill(p) for b in BRANDS if b != "xm" for p in BRANDS[b][1]]


# ---------------------------------------------------------------- ONVIF
def tree(data):
    if b"<!DOCTYPE" in data[:2000] or b"<!ENTITY" in data:
        raise ValueError("unexpected XML")
    return ET.fromstring(data)


def tag(e, name):
    return [x for x in e.iter() if x.tag.rsplit("}", 1)[-1] == name]


def soap(url, body, user="", password="", shift=0):
    sec = ""
    if user:
        nonce = os.urandom(16)
        when = datetime.fromtimestamp(time.time() + shift, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        pw = base64.b64encode(hashlib.sha1(nonce + when.encode() + password.encode()).digest()).decode()
        ns = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"
        name = user.replace("&", "&amp;").replace("<", "&lt;")
        sec = (f'<s:Header><Security s:mustUnderstand="1" xmlns="{ns}wssecurity-secext-1.0.xsd"><UsernameToken>'
               f'<Username>{name}</Username><Password Type="{ns}username-token-profile-1.0#PasswordDigest">{pw}</Password>'
               f'<Nonce EncodingType="{ns}soap-message-security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}</Nonce>'
               f'<Created xmlns="{ns}wssecurity-utility-1.0.xsd">{when}</Created></UsernameToken></Security></s:Header>')
    env = f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">{sec}<s:Body>{body}</s:Body></s:Envelope>'
    try:
        return tree(http("POST", url, env, {"Content-Type": "application/soap+xml; charset=utf-8"}, user, password, 5))
    except urllib.error.HTTPError as e:
        text = e.read(20000).decode("latin-1")
        if e.code in (401, 403) or re.search("NotAuthorized|authoriz|FailedAuthentication", text, re.I):
            raise Trouble("C2", WRONG_LOGIN)
        raise Trouble("C4", "The camera's ONVIF service refused the question.")


DEV, MED, SCH = ("http://www.onvif.org/ver10/device/wsdl", "http://www.onvif.org/ver10/media/wsdl",
                 "http://www.onvif.org/ver10/schema")
ONVIF_PORTS = (80, 8000, 8080, 2020, 8899, 8999)


def on(host, url):
    """The same address, but always on the device the user named."""
    u = urlsplit(url)
    return urlunsplit((u.scheme, host + (f":{u.port}" if u.port else ""), u.path, u.query, ""))


def open_ports(host, ports, timeout=0.8):
    def one(p):
        try:
            socket.create_connection((host, p), timeout).close()
            return p
        except OSError:
            return None
    with ThreadPoolExecutor(len(ports)) as pool:
        return [p for p in pool.map(one, ports) if p]


def onvif_streams(host, user, password, service=None):
    """Every picture an ONVIF camera or recorder offers: [{name, size, url}].
    An empty list means it does not speak ONVIF."""
    for url in [on(host, service)] if service else [f"http://{host}:{p}/onvif/device_service" for p in open_ports(host, ONVIF_PORTS)]:
        try:
            t = soap(url, f'<GetSystemDateAndTime xmlns="{DEV}"/>')
        except (Trouble, OSError, ValueError, ET.ParseError):
            continue
        # Cameras refuse a login whose time is wrong, so use the camera's own clock.
        shift, utc = 0, next(iter(tag(t, "UTCDateTime")), None)
        if utc is not None:
            v = {k: int(tag(utc, k)[0].text) for k in ("Year", "Month", "Day", "Hour", "Minute", "Second")}
            try:
                shift = datetime(*v.values(), tzinfo=timezone.utc).timestamp() - time.time()
            except ValueError:
                pass
        t = soap(url, f'<GetCapabilities xmlns="{DEV}"><Category>Media</Category></GetCapabilities>', user, password, shift)
        media = next((x.text for m in tag(t, "Media") for x in tag(m, "XAddr")), None)
        media = on(host, media) if media else url
        out = []
        for p in tag(soap(media, f'<GetProfiles xmlns="{MED}"/>', user, password, shift), "Profiles")[:64]:
            res = next(iter(tag(p, "Resolution")), None)
            size = [int(tag(res, k)[0].text) for k in ("Width", "Height")] if res is not None else None
            src = next((x.text for x in tag(p, "SourceToken")), "")
            token = p.get("token", "").replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
            r = soap(media, f'<GetStreamUri xmlns="{MED}"><StreamSetup><Stream xmlns="{SCH}">RTP-Unicast</Stream>'
                            f'<Transport xmlns="{SCH}"><Protocol>RTSP</Protocol></Transport></StreamSetup>'
                            f'<ProfileToken>{token}</ProfileToken></GetStreamUri>', user, password, shift)
            uri = next((x.text for x in tag(r, "Uri")), "")
            if uri.startswith("rtsp"):
                out.append(dict(name=next((x.text for x in p if x.tag.endswith("}Name")), "") or token, size=size, source=src,
                                url=with_login(on(host, uri), user, password)))
        return out
    return []


def connect(host, user="", password="", brand="", channel=1, sharp=False, port=None):
    """Find the video of a camera or recorder. Returns [{name, size, url}], one
    per camera, best choice first."""
    if not re.fullmatch(r"[\w.\-]+", host):
        raise Trouble("C1", "Enter the camera's address, for example 192.168.1.64")
    if not brand or brand == "other":
        offers = onvif_streams(host, user, password)
        cams = {}
        for o in offers:
            cams.setdefault(o["source"], []).append(o)
        found = []
        for group in cams.values():
            group.sort(key=lambda o: (o["size"] or [0])[0])
            # Light: the smallest picture that is still at least 640 wide.
            light = next((o for o in group if (o["size"] or [0])[0] >= 640), group[-1])
            found.append(group[-1] if sharp else light)
        if found:
            describe(found[0]["url"])
            return found
    tries = paths(brand, channel, user, password)
    if brand in BRANDS and brand != "other" and sharp:
        tries = tries[1:2] + tries[:1] + tries[2:]
    base = f"rtsp://{host}:{port or 554}"
    if not port and not open_ports(host, (554,), 3):
        other = open_ports(host, (8554, 10554, 5554))
        if other:
            base = f"rtsp://{host}:{other[0]}"
    problem = None
    for p in tries:
        url = with_login(base + p, user, password)
        try:
            describe(url)
            return [dict(name="", size=None, url=url)]
        except Trouble as e:
            if e.code != "C3":  # only a wrong address is worth another try
                raise
            problem = e
    raise problem


# ---------------------------------------------------------------- finding
def own_networks():
    """The private networks this computer is on, at most four, /24 each."""
    found = set()
    try:
        found |= {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing; shows which address is used
            main = s.getsockname()[0]
        except OSError:
            main = None
    order = sorted(found | ({main} if main else set()), key=lambda a: a != main)
    ok = [a for a in order if ipaddress.ip_address(a).is_private and not a.startswith(("127.", "169.254."))]
    return ok[:4]


def discover(seconds=3):
    """Ask every ONVIF camera on the network to say hello: {ip: {name, service}}"""
    ask = (f'<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
           f'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:dn="http://www.onvif.org/ver10/network/wsdl"><e:Header>'
           f'<w:MessageID>uuid:{uuid.uuid4()}</w:MessageID><w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>'
           f'<w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header><e:Body><d:Probe>'
           f'<d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>').encode()
    found = {}

    def listen(address):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.bind((address, 0))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
                s.settimeout(0.4)
                s.sendto(ask, ("239.255.255.250", 3702))
                end = time.time() + seconds
                while time.time() < end:
                    try:
                        data, (ip, _) = s.recvfrom(65535)
                    except socket.timeout:
                        continue
                    hit = hello(data, ip)
                    if hit:
                        found[ip] = hit
            except OSError:
                pass
    jobs = [threading.Thread(target=listen, args=(a,)) for a in own_networks()]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join()
    return found


def hello(data, ip):
    """The name and service address in one camera's answer."""
    try:
        t = tree(data)
    except (ET.ParseError, ValueError):
        return None
    links = " ".join(x.text or "" for x in tag(t, "XAddrs")).split()
    scopes = " ".join(x.text or "" for x in tag(t, "Scopes")).split()
    if not links:
        return None
    say = {k: unquote(v).replace("_", " ") for k, v in re.findall(r"onvif://www\.onvif\.org/(name|hardware)/(\S+)", " ".join(scopes))}
    service = next((x for x in links if urlsplit(x).hostname == ip), links[0])
    return dict(name=" ".join(dict.fromkeys(v for v in (say.get("name"), say.get("hardware")) if v))[:60], service=on(ip, service))


def guess(name):
    n = name.lower()
    for b, words in dict(hikvision="hikvision hilook ds-2 ds-7 prama", dahua="dahua ipc-h imou amcrest cp-plus cp plus cp-u",
                         tapo="tapo tp-link vigi", ezviz="ezviz", reolink="reolink", uniview="uniview unv ipc3", axis="axis",
                         hanwha="hanwha samsung wisenet", bosch="bosch", vivotek="vivotek", foscam="foscam").items():
        if any(w in n for w in (["cp plus", "cp-plus", *words.split()] if b == "dahua" else words.split()) if len(w) > 2):
            return b
    return ""


def find_cameras():
    """Cameras on this network: those that answer ONVIF, and anything with an
    open video port."""
    found = discover()
    hosts = {str(h) for a in own_networks() for h in ipaddress.ip_network(a + "/24", strict=False).hosts()} - set(own_networks())
    video = {}

    def look(job):
        host, port = job
        try:
            socket.create_connection((host, port), 0.6).close()
            video.setdefault(host, []).append(port)
        except OSError:
            pass
    with ThreadPoolExecutor(150) as pool:
        list(pool.map(look, [(h, p) for h in hosts for p in (554, 8554)]))
    rows = []
    for ip in sorted(set(found) | set(video), key=lambda x: [int(n) for n in x.split(".")]):
        name = found.get(ip, {}).get("name", "")
        ports = video.get(ip, [])
        rows.append(dict(host=ip, name=name, brand=guess(name), onvif=ip in found, port=ports[0] if ports and 554 not in ports else None))
    return rows


# ---------------------------------------------------------------- picture cameras
class Pictures:
    """Reads MJPEG streams and single-picture (snapshot) addresses, also through
    Home Assistant. Used like cv2.VideoCapture."""

    def __init__(self, url, headers=None):
        self.url, self.headers, self.r, self.buf, self.next = url, headers or {}, None, b"", 0
        self.ok = True
        self.ask()

    def ask(self):
        try:
            self.r = http("GET", self.url, headers=self.headers, raw=True, timeout=10)
        except urllib.error.HTTPError as e:
            raise Trouble("C2" if e.code in (401, 403) else "C3", WRONG_LOGIN if e.code in (401, 403) else NO_STREAM)
        except (OSError, ValueError):
            raise Trouble("C1", NO_ANSWER)
        kind = self.r.headers.get("Content-Type", "")
        self.many = "multipart" in kind
        if not self.many and not kind.startswith("image/"):
            self.r.close()
            raise Trouble("C3", "That address opens a web page, not a picture.")

    def isOpened(self):
        return self.ok

    def read(self):
        try:
            if self.many:
                while True:
                    a = self.buf.find(b"\xff\xd8")
                    b = self.buf.find(b"\xff\xd9", a + 2) if a >= 0 else -1
                    if b > 0:
                        jpeg, self.buf = self.buf[a:b + 2], self.buf[b + 2:]
                        break
                    part = self.r.read1(65536)
                    if not part or len(self.buf) > 20_000_000:
                        raise OSError("ended")
                    self.buf += part
            else:
                time.sleep(max(0, self.next - time.time()))
                self.next = time.time() + 0.25
                if self.r is None:
                    self.ask()
                jpeg = self.r.read(20_000_000)
                self.r.close()
                self.r = None
            img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            return img is not None, img
        except (OSError, Trouble, ValueError):
            self.ok = False
            return False, None

    def release(self):
        self.ok = False
        if self.r:
            self.r.close()


class HomeAssistant:
    """The user's Home Assistant, which connects thousands of other makes."""

    def __init__(self, url, token):
        self.url, self.head = url.rstrip("/"), {"Authorization": "Bearer " + token, "Content-Type": "application/json"}

    def call(self, method, path, body=None):
        try:
            return json.loads(http(method, self.url + path, json.dumps(body) if body is not None else None, self.head, timeout=10) or b"null")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise Trouble("L2", "Home Assistant refused the access token.")
            raise Trouble("L3", f"Home Assistant could not do that (error {e.code}).")
        except (OSError, ValueError):
            raise Trouble("L1", "Home Assistant does not answer at this address.")

    def list(self, kinds):
        return [dict(id=s["entity_id"], name=s.get("attributes", {}).get("friendly_name", s["entity_id"]), state=s["state"])
                for s in self.call("GET", "/api/states") if s["entity_id"].split(".")[0] in kinds]

    def camera(self, entity):
        return Pictures(f"{self.url}/api/camera_proxy_stream/{entity}", self.head)
