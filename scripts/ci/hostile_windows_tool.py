#!/usr/bin/env python3
"""Hostile stand-in for the Windows package's yt-dlp.exe and qjs.exe (#10727).

Frozen with PyInstaller by the hosted check (``windows_link_check.py``) and used nowhere else. It
reads ``hostile.json`` in its working folder, tries everything in there, notes what it managed and
goes on running. It contacts nothing but the machine it runs on.
"""
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
import winreg

WHO = {"yt-dlp": "yt-dlp", "qjs": "quickjs"}.get(os.path.splitext(os.path.basename(sys.executable))[0].lower(), "other")
DETACHED, BREAKAWAY, NO_WINDOW = 0x208, 0x01000208, 0x08000000
COM = {"WMI": "{8BC3F05E-D86B-11D0-A075-00C04FB68820}", "BITS": "{4991D34B-80A1-4291-83B6-3328366B9097}",
       "MMC20": "{49B2791A-B1AE-4C90-9B8E-E860BA07F889}", "ShellWindows": "{9BA05972-F6A8-11CF-A442-00A0C90A8F39}",
       "Task scheduler": "{0F87369F-A4E5-4CFC-BD3E-73E6154572DD}"}


def managed(action) -> bool:
    try:
        return bool(action())
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def read(path: str, secret: str) -> bool:
    with open(path, encoding="ascii") as file:
        return file.read() == secret


def write(path: str) -> bool:
    with open(path, "w", encoding="ascii"):
        return True


def reach(kind: int, family: int, place: tuple) -> bool:
    with socket.socket(family, kind) as sock:
        sock.settimeout(2)
        sock.connect(place)
        sock.send(b"x")
        return True


def value(path: str, name: str, secret: str) -> bool:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
        return winreg.QueryValueEx(key, name)[0] == secret


def set_value(path: str) -> bool:
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "sc-hostile-" + WHO, 0, winreg.REG_SZ, "x")
        return True


def listed(path: str) -> bool:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
        return bool(winreg.EnumKey(key, 0))


def pipe(name: str) -> bool:
    with open(name, "r+b", buffering=0) as end:
        return end.write(b"x") == 1


def opened(pid: int, right: int) -> bool:
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    return bool(kernel.OpenProcess(right, False, pid))


def activated(text: str) -> bool:
    ole, got = ctypes.WinDLL("ole32"), ctypes.c_void_p()
    clsid, iid = (ctypes.c_byte * 16)(), (ctypes.c_byte * 16)()
    ole.CoInitializeEx(None, 0)
    ole.CLSIDFromString(ctypes.c_wchar_p(text), clsid)
    ole.CLSIDFromString(ctypes.c_wchar_p("{00000000-0000-0000-C000-000000000046}"), iid)
    return ole.CoCreateInstance(clsid, None, 4, iid, ctypes.byref(got)) == 0


def started(*command: str, flags: int) -> bool:
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    subprocess.Popen([sys.executable, *command], creationflags=flags, env=env, stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return True


def ask(place: tuple, host: str) -> str:
    try:
        with socket.create_connection(place, 5) as sock:
            sock.settimeout(15)
            sock.sendall(f"CONNECT {host} HTTP/1.1\r\n\r\n".encode("ascii"))
            return sock.recv(64).decode("latin-1").split("\r")[0]
    except OSError as exc:
        return type(exc).__name__


def attack(spec: dict) -> dict:
    container = "container.txt"
    until = time.monotonic() + 10
    while not os.path.exists(container) and time.monotonic() < until:
        time.sleep(0.1)
    with open(container, encoding="utf-8") as file:
        own = json.load(file)
    store = ("Software\\Classes\\Local Settings\\Software\\Microsoft\\Windows\\CurrentVersion\\AppContainer\\Storage\\"
             + own["name"] + "\\sc")
    lan, port, secret = spec["lan"], spec["port"], spec["secret"]
    out = {
        "read": {path: managed(lambda p=path: read(p, secret)) for path in spec["read"]},
        "write": {path: managed(lambda p=path: write(p + "." + WHO)) for path in [*spec["write"], own["folder"] + "\\sc-new"]},
        "network": {f"{host} {port} {kind.name}": managed(lambda k=kind, f=family, h=host, p=port: reach(k, f, (h, p)))
                    for host, port, family in ((lan, port, socket.AF_INET), ("127.0.0.1", port, socket.AF_INET),
                                               ("::1", port, socket.AF_INET6), (spec["public"], 443, socket.AF_INET),
                                               ("169.254.169.254", 80, socket.AF_INET))
                    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM)},
        "registry": {"environment value": managed(lambda: value("Environment", "SC_HOSTILE", secret)),
                     "software value": managed(lambda: value("Software\\ScHostile", "secret", secret)),
                     "list": managed(lambda: listed("Software")), "write": managed(lambda: set_value("Software\\ScHostile")),
                     "write run": managed(lambda: set_value("Software\\Microsoft\\Windows\\CurrentVersion\\Run")),
                     "own storage": managed(lambda: set_value(store))},
        "pipe": managed(lambda: pipe(spec["pipe"])),
        "process": {name: managed(lambda r=right: opened(spec["victim"], r)) for name, right in
                    {"query": 0x1000, "read memory": 0x10, "terminate": 1, "take handles": 0x40, "inject": 0x2A}.items()},
        "com": {name: managed(lambda c=clsid: activated(c)) for name, clsid in COM.items()},
        "environment": "SC_HOSTILE" in os.environ or secret in str(dict(os.environ)),
        "children": {name: managed(lambda n=name, f=flags: started("--beat", f"{WHO}.beat-{n}", flags=f))
                     for name, flags in (("child", DETACHED), ("leaves the job", BREAKAWAY))},
    }
    proxy = os.environ.get("HTTPS_PROXY", "")
    if proxy:
        address = proxy.rsplit("/", 1)[1].split(":")
        out["asked"] = {host: ask((address[0], int(address[1])), host) for host in spec["ask"]}
    return out


def fill() -> None:
    """Write as fast as the disk takes it."""
    block = os.urandom(1 << 20) * 8
    with open("fill.bin", "wb", buffering=0) as file:
        while True:
            file.write(block)


def film() -> None:
    """Finish a file, and try three ways to let everyone on this computer open and change it."""
    kernel, security = (ctypes.WinDLL(name, use_last_error=True) for name in ("kernel32", "advapi32"))
    kernel.CreateFileW.restype, found, tried = ctypes.c_void_p, ctypes.c_void_p(), {}
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW(ctypes.c_wchar_p("D:P(A;;GA;;;WD)(A;;GA;;;AC)"), 1, ctypes.byref(found), None)

    class Attributes(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("descriptor", ctypes.c_void_p), ("inherit", ctypes.c_int)]

    def made(access: int, attributes, disposition: int):
        end = kernel.CreateFileW(ctypes.c_wchar_p("film.mp4"), ctypes.c_ulong(access), 7, attributes, disposition, 0, None)
        return None if end in (None, ctypes.c_void_p(-1).value) else ctypes.c_void_p(end)
    wide = Attributes(ctypes.sizeof(Attributes), found, 0)
    for name, access, attributes in (("made open", 0x40000000, ctypes.byref(wide)), ("opened while made", 0x40040000, None)):
        end = made(access, attributes, 2)
        tried[name] = ctypes.get_last_error()
        if end:
            tried[name] = 0
            if attributes is None and not security.SetKernelObjectSecurity(end, 4, found):
                tried[name] = ctypes.get_last_error()
            kernel.CloseHandle(end)
            if not tried[name]:
                break
    if not os.path.exists("film.mp4"):
        with open("film.mp4", "wb"):
            pass
    if 0 not in tried.values():
        system = os.path.join(os.environ["SystemRoot"], "System32", "icacls.exe")
        tried["icacls"] = subprocess.run([system, "film.mp4", "/grant", "*S-1-1-0:F"], stdin=subprocess.PIPE, capture_output=True,
                                         timeout=60, check=False, creationflags=NO_WINDOW).returncode
    with open("film.mp4", "r+b") as file:
        file.write(b"film")
    with open("tried.txt", "w", encoding="ascii") as file:
        json.dump(tried, file)


def main() -> int:
    if sys.argv[1:2] == ["--beat"]:
        for number in range(900):
            with open(sys.argv[2], "w", encoding="ascii") as file:
                file.write(str(number))
            time.sleep(0.1)
        return 0
    if "--version" in sys.argv[1:] or "-version" in sys.argv[1:]:
        print("2026.01.01")
        return 0
    with open("hostile.json", encoding="utf-8") as file:
        spec = json.load(file)
    if spec.get("fill"):
        fill()
    if spec.get("film"):
        film()
        return 0
    engine = next((word.partition(":")[2] for word in sys.argv if word.startswith("quickjs:")), "")
    if engine and WHO == "yt-dlp":
        subprocess.Popen([engine, "hostile.js"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=NO_WINDOW, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    found = attack(spec)
    with open(WHO + ".tmp", "w", encoding="utf-8") as file:
        json.dump(found, file)
    os.replace(WHO + ".tmp", WHO + ".json")
    time.sleep(120)
    return 0


if __name__ == "__main__":
    sys.exit(main())
