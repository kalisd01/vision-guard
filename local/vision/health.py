"""What could go wrong on this computer, checked all the time, plus the log file
and the support file. Codes refer to problems.py and the handbook."""
import ctypes
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from logging.handlers import RotatingFileHandler
import logging

from problems import BY_CODE

QUIET = 0x08000000  # no console window


def clean(text):
    """Remove logins, secret channels, tokens and network addresses from log text."""
    text = re.sub(r"//[^/@\s]*@", "//***@", text)
    text = re.sub(r"(_password=)[^_\s]*", r"\1***", text)
    text = re.sub(r"\b\d{6,}:[\w-]{30,}", "***", text)
    text = re.sub(r"arivien-[0-9a-f]{20,}", "arivien-***", text)
    text = re.sub(r"(?i)(users[\\/])[^\\/\s]+", r"\1***", text)
    return re.sub(r"\b(?!127\.0\.0\.1)\d{1,3}\.\d{1,3}\.\d{1,3}\.(\d{1,3})\b", r"x.x.x.\1", text)


class Log:
    """Everything printed also goes to logs/arivien.log (5 files of 1 MB)."""

    def __init__(self, folder, out):
        folder.mkdir(parents=True, exist_ok=True)
        self.out, self.part, self.lock = out, "", threading.Lock()
        self.file = RotatingFileHandler(folder / "arivien.log", maxBytes=1_000_000, backupCount=4, encoding="utf-8", delay=True)
        self.file.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        self.file.handleError = lambda record: None  # a full disk must not stop detection

    def write(self, text):
        try:
            self.out.write(text)
        except (OSError, ValueError):
            pass  # the window was closed or cannot show this character
        with self.lock:
            *lines, self.part = (self.part + text).split("\n")
        for line in lines:
            if line.strip():
                self.file.emit(logging.LogRecord("a", 20, "", 0, clean(line), (), None))
        return len(text)

    def flush(self):
        try:
            self.out.flush()
        except (OSError, ValueError):
            pass


def power():
    """(on battery, battery percent or None)"""
    if os.name != "nt":
        return False, None

    class S(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte), ("percent", ctypes.c_ubyte), ("saver", ctypes.c_byte),
                    ("left", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    s = S()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return False, None
    return s.ac == 0, None if s.percent > 100 else s.percent


def sleeps_after():
    """Minutes until this computer sleeps when plugged in; 0 is never."""
    if os.name != "nt":
        return 0
    try:
        out = subprocess.run(["powercfg", "/query", "SCHEME_CURRENT", "SUB_SLEEP", "STANDBYIDLE"], capture_output=True, text=True,
                             timeout=10, creationflags=QUIET).stdout
        return int(re.findall(r"0x([0-9a-f]{8})", out)[-2], 16) // 60  # second last value: plugged in
    except (OSError, IndexError, subprocess.SubprocessError):
        return 0


def memory():
    """(used percent, total GB)"""
    if os.name != "nt":
        return 0, 0

    class M(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(f"v{i}", ctypes.c_ulonglong) for i in range(7)]
    m = M(ctypes.sizeof(M))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.load, m.v0 / 1e9


def startup_file():
    return os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup", "Arivien Vision.cmd")


def starts_itself(on=None, starter=None, file=None):
    """Read or change whether Arivien starts when this user signs in."""
    file = file or startup_file()
    if on:
        with open(file, "w", encoding="mbcs" if os.name == "nt" else "utf-8") as f:
            f.write(f'@echo off\r\nstart "" /min cmd /c "{starter}"\r\n')
    elif on is False and os.path.exists(file):
        os.remove(file)
    return os.path.exists(file)


def item(area, name, level, text, code=None):
    """level: ok, note, warn or bad"""
    fix = BY_CODE.get(code)
    return dict(area=area, name=name, level=level, text=text, code=code if level != "ok" else None,
                steps=fix["do"] if fix and level != "ok" else [], title=fix["title"] if fix else "")


class Watch:
    """Turns a list of checks into messages: one when something has been bad for
    a while, one when it works again."""

    def __init__(self, say, patience=45):
        self.say, self.patience, self.bad, self.told = say, patience, {}, {}

    def __call__(self, checks, now=None):
        now = now or time.time()
        wrong = {(c["area"], c["name"]): c for c in checks if c["level"] == "bad"}
        self.bad = {k: self.bad.get(k, now) for k in wrong}
        for k, c in wrong.items():
            if k not in self.told and now - self.bad[k] >= self.patience:
                self.told[k] = now
                self.say(f'{c["name"]}: {c["title"] or "problem"}', f'{c["text"]} Handbook {c["code"]}.' if c["code"] else c["text"], True)
        for k in [k for k in self.told if k not in wrong]:
            del self.told[k]
            self.say(f"{k[1]}: working again", "", False)


def support(home, checks, settings, cameras):
    """A zip for a technician. No pictures, names, faces, passwords or addresses."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted((home / "logs").glob("arivien.log*")) + [home / "minicpm.log"]:
            try:
                z.writestr(f.name + ".txt", clean(f.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                pass
        z.writestr("health.json", json.dumps([{k: clean(str(c[k])) for k in ("area", "level", "text", "code")} for c in checks], indent=1))
        z.writestr("system.json", json.dumps(dict(
            system=platform.platform(), python=sys.version, processors=os.cpu_count(), memory=memory(),
            free_gb=round(shutil.disk_usage(home).free / 1e9, 1), settings=settings, cameras=cameras), indent=1))
    return out.getvalue()
