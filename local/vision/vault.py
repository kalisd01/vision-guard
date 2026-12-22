"""Keeps camera passwords and face data unreadable on disk, using Windows' own per-user
encryption (DPAPI). Only this Windows user on this PC can read them back."""
import base64
import os

MARK = "dpapi:"


def _call(name, data):
    import ctypes
    from ctypes import wintypes as w

    class Blob(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("data", ctypes.c_void_p)]

    buf, out = ctypes.create_string_buffer(data, len(data)), Blob()
    fn = getattr(ctypes.WinDLL("crypt32", use_last_error=True), name)
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                   w.DWORD, ctypes.POINTER(Blob)]
    if not fn(ctypes.byref(Blob(len(data), ctypes.addressof(buf))), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError(ctypes.get_last_error(), name)
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(out.data)


def lock_bytes(data):
    return _call("CryptProtectData", data) if os.name == "nt" else data


def open_bytes(data):
    return _call("CryptUnprotectData", data) if os.name == "nt" else data


def lock(source):
    if os.name != "nt" or not isinstance(source, str) or not ("@" in source or "password" in source or source.startswith(("ha:", "http"))):
        return source
    return MARK + base64.b64encode(_call("CryptProtectData", source.encode())).decode()


def unlock(source):
    if not isinstance(source, str) or not source.startswith(MARK):
        return source
    return _call("CryptUnprotectData", base64.b64decode(source[len(MARK):])).decode()
