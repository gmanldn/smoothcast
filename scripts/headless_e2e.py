"""Headless end-to-end qualification helpers for the GTK-free service (#2007, #3046).

Process-level, hermetic and loopback-only. ``Sandbox`` builds an isolated
HOME/XDG tree plus a ``PYTHONPATH`` directory whose ``gi.py`` raises
``ImportError``, so a service that reaches for PyGObject fails loudly.
``PortalClient`` drives the real HTTP portal (login, upload to queue, play,
reorder, remove, settings, status) exactly as a browser would.

The service contract the harness asks of a daemon (the not-yet-built part,
GTK_RETIREMENT step 3) is ``Sandbox.service_env``: a loopback portal port,
a fixed PIN and the fake receiver address. Run ``tests/test_headless_e2e.py``.
Never opens a window, discovers a LAN device or leaves loopback.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import site
import subprocess
import sys
import tempfile
import time
import uuid
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import paths

sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import temp_base

PIN = "246810"
BLOCKED_GI = 'raise ImportError("gi is blocked: the headless service must run without GTK")\n'


# Below the ephemeral range of Linux (32768), macOS and Windows (49152): the kernel never
# hands these to another bind(0) or outgoing connection between the probe and the daemon's bind.
PORT_RANGE = (20000, 32000)


_handed_out: set[int] = set()  # a daemon binds late: a second probe would still find it free


_PORT_SLOTS = 64


def _port_slice() -> range:
    """This pytest-xdist worker's share of PORT_RANGE, so two workers never pick one port."""
    name = os.environ.get("PYTEST_XDIST_WORKER")
    if not name:
        return range(*PORT_RANGE)
    # A replacement for a crashed worker is numbered past the worker count (gw4 of 4),
    # so the slots are fixed; numbers wrap only after _PORT_SLOTS of them.
    low, high = PORT_RANGE
    size = (high - low) // _PORT_SLOTS
    start = low + int(name.removeprefix("gw")) % _PORT_SLOTS * size
    return range(start, start + size)


def free_port() -> int:
    import random
    import socket
    chooser = random.SystemRandom()  # xdist workers must not walk one seeded sequence
    ports = _port_slice()
    for _ in range(50):
        port = chooser.randrange(ports.start, ports.stop)
        if port in _handed_out:
            continue
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
        _handed_out.add(port)
        return port
    raise RuntimeError(f"no free loopback port in {ports}")


def tiny_wav(path: Path, seconds: float = 0.2, rate: int = 48000) -> Path:
    """A real, valid, silent WAV (a few KB) so ffprobe accepts it."""
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\0\0" * int(rate * seconds))
    return path


def _owned_by(entry: Path, marker: bytes) -> bool:
    """Whether a /proc entry runs out of the sandbox whose root is *marker*.

    The daemon's command line is just ``python …/sc_core_daemon.py``: the sandbox
    shows only in its working directory and environment (HOME, XDG_*), so all
    three are checked (#3616).
    """
    try:
        if marker in (entry / "cmdline").read_bytes():
            return True
    except OSError:
        return False
    try:
        cwd = os.fsencode(os.readlink(entry / "cwd")).removesuffix(b" (deleted)")
        if cwd == marker or cwd.startswith(marker + b"/"):
            return True
    except OSError:
        pass
    try:
        return any(var.split(b"=", 1)[-1].startswith(marker + b"/")
                   for var in (entry / "environ").read_bytes().split(b"\0")
                   if var.startswith((b"HOME=", b"XDG_")))
    except OSError:
        return False


def reap(root: Path, *, spare: int | None = None, settle: float = 5.0) -> list[int]:
    """SIGKILL every process running out of *root* (Linux /proc; elsewhere a no-op).

    SIGKILL is asynchronous and a dying process keeps its cwd until the kernel
    tears it down, and a daemon can fork between the scan and the signal. So
    rescan until nothing owned is left (bounded by *settle* seconds), counting
    an unreaped zombie as gone.
    """
    import signal
    marker = os.fsencode(str(root))
    killed: list[int] = []
    deadline = time.monotonic() + settle
    while True:
        live = [int(entry.name) for entry in Path("/proc").glob("[0-9]*")
                if int(entry.name) not in (os.getpid(), spare)
                and _owned_by(entry, marker) and not _gone(int(entry.name))]
        if not live:
            return killed
        for pid in live:
            try:
                os.kill(pid, signal.SIGKILL)
                if pid not in killed:
                    killed.append(pid)
            except OSError:
                pass
        if time.monotonic() >= deadline:
            return killed
        time.sleep(0.05)


def _gone(pid: int) -> bool:
    """Whether *pid* has exited, counting an unreaped zombie as gone.

    A pytest SIGKILLed under a parent that never ``wait()``s stays a zombie, so
    ``kill(pid, 0)`` succeeds forever and the sandbox was never reaped (#3768).
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text("ascii", "replace")
    except OSError:
        return False
    return stat.rpartition(")")[2].split()[:1] in (["Z"], ["X"])


def _watch(parent: int, root: Path, interval: float = 1.0) -> None:
    """Detached watchdog: once the test process is gone, reap and remove its sandbox.

    A test killed by the OOM reaper or a CI timeout never runs ``close``; without
    this its daemon (reparented to init) keeps running with the real profile's
    reach. Exits quietly when ``close`` removed the sandbox first.
    """
    while root.exists():
        if _gone(parent):
            reap(root)
            shutil.rmtree(root, ignore_errors=True)
            return
        time.sleep(interval)


class Sandbox:
    """Isolated HOME/XDG state and a ``gi`` blocker; removed on ``close``.

    Nothing in it reaches the LAN: the portal and receiver are loopback, and the
    house mesh (which would follow the host's LAN address and join the real house)
    is off unless a mesh test asks for it with ``mesh=True`` (#3616). A detached
    watchdog reaps the sandbox if the test process dies without ``close``.
    """

    def __init__(self, *, mesh: bool = False) -> None:
        # Prefer the configured disk-backed scratch space, but a long
        # AF_UNIX address would resolve to the real per-user daemon fallback.
        self.root = Path(tempfile.mkdtemp(prefix="sc-e2e-", dir=temp_base.configured_temp()))
        if os.name != "nt" and len(os.fsencode(self.socket_path)) > 100:
            shutil.rmtree(self.root)
            self.root = Path(tempfile.mkdtemp(prefix="sc-e2e-", dir="/tmp"))
            if len(os.fsencode(self.socket_path)) > 100:
                shutil.rmtree(self.root)
                raise RuntimeError("headless sandbox cannot allocate a short private IPC path")
        self.home = self.root / "home"
        self.block = self.root / "block"
        self.media = self.root / "media"
        for name in ("home", "block", "media", "run", "config", "data", "cache", "state", "tmp"):
            (self.root / name).mkdir()
        (self.block / "gi.py").write_text(BLOCKED_GI, encoding="utf-8")
        # Every sandbox, including callers that omit daemon_isolation.guarded,
        # gets the non-bypassable receiver TCP/native catt fence by default.
        shutil.copyfile(ROOT / "tests" / "receiver_test_fence.py", self.block / "receiver_test_fence.py")
        (self.block / "sitecustomize.py").write_text(
            "from receiver_test_fence import install\ninstall()\n", encoding="utf-8")
        self.portal_port = free_port()
        # A private HLS port: the engine otherwise reuses a healthy streamer on the
        # shared default port (another checkout's daemon), which 404s our media.
        self.hls_port = free_port()
        cfg = self.root / "config" / paths.APP_DIR
        cfg.mkdir()
        config = {"hls_port": self.hls_port} if mesh else {
            "hls_port": self.hls_port, "mesh_enabled": False}
        (cfg / "config.json").write_text(json.dumps(config), encoding="utf-8")
        self._watchdog = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--reap-when-gone",
             str(os.getpid()), str(self.root)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True) if Path("/proc/self").exists() else None

    def env(self) -> dict[str, str]:
        keep = {k: v for k, v in os.environ.items()
                if k.upper() in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT")}
        windows = {}
        if sys.platform == "win32":
            # Path.home() on Windows deliberately ignores HOME. Keep the native
            # profile and both application-data roots inside this test sandbox.
            windows = {"USERPROFILE": str(self.home),
                       "APPDATA": str(self.root / "config"),
                       "LOCALAPPDATA": str(self.root / "data"),
                       "TEMP": str(self.root / "tmp"),
                       "TMP": str(self.root / "tmp")}
        return {
            **keep,
            **windows,
            "HOME": str(self.home),
            "XDG_RUNTIME_DIR": str(self.root / "run"),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "PYTHONPATH": str(self.block),  # the blocker comes first; src is added by the entry point
            "PYTHONUSERBASE": site.getuserbase(),  # HOME is isolated: keep the user's installed deps
            "PYTHONDONTWRITEBYTECODE": "1",
            "SMOOTHCAST_TEST_CONTEXT": "1",
        }

    def service_env(self, receiver_port: int) -> dict[str, str]:
        """The harness's proposed daemon contract (not implemented by ``--core`` yet)."""
        return {**self.env(),
                "SMOOTHCAST_PORTAL_BIND": "127.0.0.1",
                "SMOOTHCAST_PORTAL_PORT": str(self.portal_port),
                "SMOOTHCAST_PIN": PIN,
                "SMOOTHCAST_RECEIVER": f"127.0.0.1:{receiver_port}"}

    @property
    def socket_path(self) -> Path:
        if sys.platform == "win32":
            return self.root / "data" / paths.APP_DIR / "runtime" / "core.sock"
        return self.root / "run" / "smoothcast" / "core.sock"

    def start_service(self, receiver_port: int) -> subprocess.Popen:
        err = self.root / "service.err"
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "sc.py"), "--core"], cwd=self.root,
            env=self.service_env(receiver_port),
            stdout=subprocess.DEVNULL, stderr=err.open("wb"),
            start_new_session=True)  # sc.py spawns the daemon: signal the whole group
        proc.err_path = err  # type: ignore[attr-defined]
        return proc

    def reap_strays(self) -> list[int]:
        """Kill processes still running out of this sandbox and return their pids.

        The daemon deliberately leaves its HLS server (and encoder) alive in
        their own sessions ("keep streaming"), so signalling the daemon's
        group is not enough: without this they outlive the sandbox and keep
        its ports serving a deleted cache.
        """
        watchdog = getattr(self, "_watchdog", None)
        return reap(self.root, spare=watchdog.pid if watchdog is not None else None)

    def close(self) -> None:
        self.reap_strays()
        shutil.rmtree(self.root, ignore_errors=True)
        watchdog = getattr(self, "_watchdog", None)
        if watchdog is not None:  # it exits once the root is gone; never leave a zombie
            watchdog.kill()
            watchdog.wait(5)


def stop_process(proc: subprocess.Popen, timeout: float = 5.0) -> str:
    """Terminate the service and return what it wrote to stderr."""
    if sys.platform == "win32":
        # The sandbox owns this exact Popen, not every Python/FFmpeg process.
        # Windows has neither SIGKILL nor killpg; terminate its child tree.
        if proc.poll() is None:
            taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            try:
                subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=timeout, check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass  # still reap the directly owned process below
            if proc.poll() is None:
                proc.kill()
        proc.wait(timeout)
    else:
        import signal
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            try:
                proc.wait(timeout)
                break
            except subprocess.TimeoutExpired:
                continue
    path = getattr(proc, "err_path", None)
    return Path(path).read_text("utf-8", "replace") if path else ""


def live_processes(root: Path) -> list[str]:
    """``pid argv`` of every process still running out of *root* (Linux /proc; empty elsewhere)."""
    marker = os.fsencode(str(root))
    out = []
    try:
        entries = sorted(Path("/proc").glob("[0-9]*"), key=lambda e: int(e.name))
    except OSError:
        return out
    for entry in entries:
        if _owned_by(entry, marker):
            try:
                argv = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                continue  # exited while we looked
            out.append(f"{entry.name} {argv.strip()[:200]}")
    return out


def describe_failure(sandbox: Sandbox, proc: subprocess.Popen, receiver) -> str:
    """Daemon log tail, HLS server log and the fake receiver's traffic, for a red run."""
    parts = []
    err = getattr(proc, "err_path", None)
    if err and Path(err).exists():
        parts.append("--- daemon stderr (tail) ---\n"
                     + Path(err).read_text("utf-8", "replace")[-3000:])
    # Windows' HLS cache can live under the isolated home instead of XDG_CACHE_HOME.
    # The backend traceback is written to errors.log rather than stderr.
    logs = [sandbox.root / "config" / paths.APP_DIR / "errors.log"]
    logs.extend(sorted(sandbox.root.rglob("server.log"))[:3])
    for log in logs:
        try:
            with log.open("rb") as handle:
                size = handle.seek(0, 2)
                handle.seek(max(0, size - 6000))
                tail = handle.read(6000).decode("utf-8", "replace")
            parts.append(f"--- {log.relative_to(sandbox.root)} (tail) ---\n{tail}")
        except OSError:
            continue
    calls = [(ns, payload.get("type"), (payload.get("media") or {}).get("contentId"))
             for ns, payload in getattr(receiver, "calls", [])]
    code = proc.poll()
    parts.append("--- daemon ---\n" + ("still running" if code is None else f"exited with {code}")
                 + "\nsandbox processes:\n" + ("\n".join(live_processes(sandbox.root)) or "(none)"))
    parts.append(f"--- fakecast calls ---\n{calls}")
    parts.append(f"--- fakecast media_fetch_results ---\n{getattr(receiver, 'media_fetch_results', [])}")
    parts.append(f"--- fakecast media_fetch_errors ---\n{getattr(receiver, 'media_fetch_errors', [])}")
    return "\n".join(parts)


def _portal_answers(port: int) -> bool:
    """True once the portal serves HTTP (the socket appears first: it takes the singleton lock)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/api/session", headers={"Host": f"127.0.0.1:{port}"})
        conn.getresponse().read()
        return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def wait_for_socket(sandbox: Sandbox, proc: subprocess.Popen, timeout: float = 90.0) -> bool:
    """Ready means the local socket exists and the portal answers HTTP."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and proc.poll() is None:
        if sandbox.socket_path.exists() and _portal_answers(sandbox.portal_port):
            return True
        time.sleep(0.05)
    return False


class PortalClient:
    """Cookie/CSRF-aware loopback client for the real web portal."""

    def __init__(self, port: int, pin: str = PIN, *, host: str = "127.0.0.1") -> None:
        self.host, self.port, self.pin = host, port, pin
        self.cookie = ""
        self.csrf = ""

    def request(self, method: str, path: str, body=None, *, headers: dict | None = None):
        head = {"Host": f"{self.host}:{self.port}", "Origin": f"http://{self.host}:{self.port}",
                **(headers or {})}
        if self.cookie:
            head["Cookie"] = self.cookie
        if self.csrf:
            head["X-CSRF-Token"] = self.csrf
        if isinstance(body, dict):
            head["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        conn = http.client.HTTPConnection(self.host, self.port, timeout=30)  # upload finalise runs ffprobe
        try:
            conn.request(method, path, body=body, headers=head)
            reply = conn.getresponse()
            raw = reply.read()
            hdrs = dict(reply.getheaders())
        finally:
            conn.close()
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return reply.status, data, hdrs

    def login(self, name: str = "Host") -> dict:
        status, data, hdrs = self.request("POST", "/api/login", {"pin": self.pin, "name": name})
        assert status == 200, f"login returned {status}: {data}"
        self.cookie = hdrs.get("Set-Cookie", "").split(";", 1)[0]
        self.csrf = data["csrf"]
        return data

    def upload(self, path: Path) -> None:
        """Browser upload flow: create, one PUT, complete (queue-only)."""
        data = path.read_bytes()
        status, made, _ = self.request("POST", "/api/uploads",
                                       {"name": path.name, "size": len(data), "queue": True})
        assert status == 201, f"upload create returned {status}: {made}"
        end = len(data) - 1
        status, _, _ = self.request(
            "PUT", f"/api/uploads/{made['id']}", data,
            headers={"Content-Range": f"bytes 0-{end}/{len(data)}",
                     "Content-Type": "application/octet-stream"})
        assert status == 200, f"upload put returned {status}"
        status, done, _ = self.request("POST", f"/api/uploads/{made['id']}/complete", {})
        assert status == 202, f"upload complete returned {status}: {done}"

    def state(self) -> dict:
        status, data, _ = self.request("GET", "/api/status")
        # The room paces reads (burst 16, 4/s); back off like the page does.
        for _ in range(5):
            if status != 429:
                break
            time.sleep(1.0)
            status, data, _ = self.request("GET", "/api/status")
        assert status == 200, f"status returned {status}"
        return data["state"]

    def queue_ids(self) -> list[str]:
        return [item["id"] for item in self.state()["queue"]]

    def action(self, action: str, **fields) -> dict:
        status, data, _ = self.request("POST", "/api/action", {"action": action, **fields})
        assert status in (200, 202), f"{action} returned {status}: {data}"
        return data

    def device_target(self, *, wait: float = 0.0) -> str:
        """The confirmed playback device id, read exactly as the room page does (#5291).

        ``wait`` bounds how long a just-selected receiver may take to report reachable
        (the first status poll); the route answers 409 until then.
        """
        deadline = time.monotonic() + wait
        while True:
            status, data, _ = self.request("POST", "/api/uploads/target", {})
            if status != 409 or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        assert status == 200, f"uploads/target returned {status}: {data}"
        assert data["receiver"] and len(data["target_id"]) == 64, data
        return data["target_id"]

    def play_queue_item(self, item_id: str, *, target: str | None = None, wait: float = 30.0) -> dict:
        """Play an Up Next row the way the page does: confirm the device, then play on it.

        The device route answers 409 until the first receiver poll lands, which a slow
        host can take seconds to do, so the default waits for it (#6158).
        """
        return self.action("queue_play", id=item_id,
                           cast_target=self.device_target(wait=wait) if target is None else target)

    def queue_edit(self, action: str, **fields) -> dict:
        """Revision-checked queue edit (remove/move) with a fresh command id."""
        return self.action(action, queue_command_id=f"e2e-{uuid.uuid4().hex}",
                           queue_revision=self.state()["queue_revision"], **fields)

    def set_setting(self, key: str, value) -> dict:
        status, data, _ = self.request("POST", "/api/settings", {"key": key, "value": value})
        assert status == 200, f"settings returned {status}: {data}"
        return data


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "--reap-when-gone":
    _watch(int(sys.argv[2]), Path(sys.argv[3]))
