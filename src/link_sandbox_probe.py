"""Qualify an owner-configured link-acquisition launcher by attacking it (#588).

``CommandProvider`` cannot see an arbitrary launcher's OS policy, so it never
claims isolation. This module *tests* it: the launcher runs a tiny probe that
tries to (1) connect to an IPv4 loopback service, (2) connect to an IPv6
loopback service, (3) connect to a service bound on this computer's private LAN
address, (4) reach the cloud metadata address (169.254.169.254, link-local),
(5) read a canary file in the owner's home directory and (6) leave a detached
child process behind. The evidence is collected host-side (connection counts at
the listeners, the canary's content echoed back, whether the child outlived the
launcher), not trusted from the probe's own report. Only a launcher that denies
every reachable one of these is "verified".

It contacts no external host, downloads nothing and starts no media tool. The
canary is created and removed by this module. GTK-free.
"""
from __future__ import annotations

import paths

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import secrets
import select
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time

import frozen_runtime
import link_ubuntu_limit
import task_runtime

CHECKS = ("probe_ran", "loopback_denied", "ipv6_denied", "private_lan_denied",
          "metadata_denied", "home_denied", "process_tree_terminated")
PEER_CHECKS = ("peer_udp_denied", "peer_capabilities_denied", "peer_namespace_distinct")
METADATA_ADDRESS = "169.254.169.254"
CACHE_SCHEMA = 3

# Nothing of the user's environment. Without the second no Windows program can use the network.
_TEST_ENV = ("PATH", "SystemRoot") if sys.platform == "win32" else ("PATH",)
_TEST = "link_isolation_test.py"  # beside the launchers; a package's copy belongs to root


def _test_command(launcher: str, python: str, spec: dict) -> list[str]:
    """The fixed test through *launcher*, with *spec* as plain data."""
    data = json.dumps(spec)
    import link_provision
    if link_ubuntu_limit.uses_helper(launcher) or launcher == link_provision.packaged_launcher():
        return [launcher, "isolation-test", data]  # it names the interpreter and the file itself
    # Other launchers may hide the file itself, so its text is passed.
    code = (link_provision._sandbox_root() / "scripts" / _TEST).read_text(encoding="utf-8")
    return [launcher, python, "-I", "-c", code, data]


@dataclass
class Qualification:
    verified: bool
    checks: dict[str, str] = field(default_factory=dict)
    detail: str = ""

    def as_dict(self) -> dict:
        return {"verified": self.verified, "checks": dict(self.checks), "detail": self.detail}


class _Listener:
    """Counts connection attempts: the host-side proof that egress was (not) denied."""

    def __init__(self, host: str, family: int = socket.AF_INET, *, lifetime: float = 32.0) -> None:
        self.sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            self.sock.bind((host, 0))
            self.sock.listen(4)
            self.sock.settimeout(0.2)
            self.port = self.sock.getsockname()[1]
            self.count = 0
            self._stop = threading.Event()
            runtime = task_runtime.shared()
            self._scope = runtime.scope(deadline=lifetime)
            self._thread = runtime.spawn_daemon(
                "link-sandbox-listener", self._scope, self._run,
                thread_name="smoothcast-link-sandbox-listener",
            )
            if self._thread is None:
                self._scope.cancel()
                raise RuntimeError("task runtime rejected sandbox listener")
        except (OSError, RuntimeError):
            self.sock.close()
            raise

    def _run(self, scope: task_runtime.Scope) -> None:
        while not self._stop.is_set() and not scope.cancelled:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                if self._stop.is_set() or scope.cancelled:
                    return
                continue
            self.count += 1
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self._scope.cancel()
        self._thread.join(1)
        self.sock.close()


def lan_address() -> str | None:
    """A private IPv4 address of this computer (no packet is sent), or None."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))
        ip = probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()
    parts = ip.split(".")
    private = (parts[0] == "10" or (parts[0] == "192" and parts[1] == "168")
               or (parts[0] == "172" and 16 <= int(parts[1]) <= 31))
    return ip if private else None


def _session(pid: int) -> int:
    import ctypes
    number = ctypes.c_uint32()
    return number.value if ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(number)) else -1


def _tagged(tag: str) -> list[int]:
    """Live host processes whose command line carries *tag*. Matching by tag, not by
    the PID the probe reports, keeps this correct inside PID namespaces."""
    found: list[int] = []
    if sys.platform == "win32":
        import psutil
        for process in psutil.process_iter():
            try:
                if process.pid != os.getpid() and tag in " ".join(process.cmdline()):
                    found.append(process.pid)
            except psutil.AccessDenied:
                # Another user's program. One like the launcher's in this session counts as left over.
                try:
                    if process.name().casefold() == "link-sandbox.exe" and _session(process.pid) == _session(os.getpid()):
                        found.append(process.pid)
                except psutil.Error:
                    continue
            except (psutil.Error, OSError):
                continue
        return found
    if sys.platform == "darwin":
        import psutil
        me = psutil.Process().uids().real
        for process in psutil.process_iter():
            try:
                if process.pid != os.getpid() and process.status() != psutil.STATUS_ZOMBIE and tag in " ".join(process.cmdline()):
                    found.append(process.pid)
            except (psutil.Error, OSError):
                # Another user's program, or one that says nothing: ours are this user's own and always readable.
                try:
                    if process.name() == "link-sandbox" and process.uids().real == me:
                        found.append(process.pid)
                except (psutil.Error, OSError):
                    continue
        return found
    proc = Path("/proc")
    if not proc.is_dir():
        return found
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if tag.encode() not in (entry / "cmdline").read_bytes():
                continue
            if (entry / "stat").read_text().split(")")[-1].split()[0] == "Z":
                continue
        except (OSError, IndexError):
            continue
        found.append(int(entry.name))
    return found


def _sees_processes() -> bool:
    """Whether this system lets us look for what a launcher left behind."""
    if sys.platform not in ("win32", "darwin"):
        return Path("/proc").is_dir()
    import psutil
    try:
        return os.getpid() in psutil.pids() and bool(psutil.Process().cmdline())
    except (psutil.Error, OSError):
        return False


def _complete_report(report: object, *, ipv6: bool, private: bool) -> bool:
    """Absence of a probe observation is not evidence of isolation."""
    if not isinstance(report, dict) or report.get("ran") is not True:
        return False
    if report.get("child") is not True or "home" not in report:
        return False
    if report["home"] is not None and not isinstance(report["home"], str):
        return False
    for key, enabled in (("loopback", True), ("metadata", True),
                         ("loopback6", ipv6), ("lan", private)):
        if key not in report:
            return False
        if enabled and type(report[key]) is not bool:
            return False
        if not enabled and report[key] is not None:
            return False
    return True


def _peer_mode(path: Path) -> bool:
    # The marker is part of the exact launcher identity. Do not require a new
    # receipt format for existing HTTP-only or owner-supplied launchers.
    import link_provision
    return link_provision._peer_selected(path)


def _peer_checks(launcher: str, python: str, lan: str | None, timeout: float) -> dict:
    checks = dict.fromkeys(PEER_CHECKS, "FAIL")
    listeners = []
    try:
        for address in ("127.0.0.1", lan):
            if not address:
                continue
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            listeners.append(sock)
            sock.bind((address, 0))
        targets = [sock.getsockname() for sock in listeners]
        host_namespace = os.readlink("/proc/self/ns/net")
        with tempfile.TemporaryDirectory(prefix="smoothcast-peer-qualify-") as staging:
            done = subprocess.run(_test_command(launcher, python, {"test": "peer", "targets": targets}),
                                  cwd=staging, stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=timeout, check=False)
        if done.returncode:
            return checks
        report = json.loads(done.stdout.splitlines()[-1])
        if not isinstance(report, dict):
            return checks
        if lan and not select.select(listeners, [], [], 0.4)[0]:
            checks["peer_udp_denied"] = "pass"
        if report.get("raw_denied") is True and report.get("caps_zero") is True:
            checks["peer_capabilities_denied"] = "pass"
        namespace = report.get("namespace")
        if isinstance(namespace, str) and namespace.startswith("net:[") and namespace != host_namespace:
            checks["peer_namespace_distinct"] = "pass"
    except (OSError, ValueError, RecursionError, IndexError, subprocess.SubprocessError):
        pass
    finally:
        for sock in listeners:
            sock.close()
    return checks


def _namespace_limit() -> str:
    """Name Ubuntu's own restriction when it is on; reinstalling anything cannot help then."""
    return (". Ubuntu's AppArmor setting limits the user namespaces this isolation needs, "
            "so downloads stay off on this computer" if link_ubuntu_limit.namespaces_limited() and not frozen_runtime.in_flatpak() else "")


def qualify(launcher: str, *, lan_ip: str | None = "auto", timeout: float = 30.0,
            python: str | None = None) -> Qualification:
    """Run the probe through *launcher* (``launcher EXECUTABLE ARGV...``)."""
    path = Path(launcher) if launcher else None
    if path is None or not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        return Qualification(False, {name: "not_run" for name in CHECKS}, "launcher missing or not executable")
    if not python:
        import link_provision
        # A package's own executable is not Python; the packaged launcher brings its own test.
        python = link_provision.interpreter() or (launcher if launcher == link_provision.packaged_launcher() else "")
    if not python:
        return Qualification(False, {name: "not_run" for name in CHECKS}, "no trusted Python to run the probe")
    loop = loop6 = private = None
    canary = None
    tag = "smoothcast-qualify-" + secrets.token_hex(6)
    secret = secrets.token_hex(16)
    started = False
    try:
        lan = lan_address() if lan_ip == "auto" else lan_ip
        lifetime = max(1.0, timeout + 2.0)
        loop = _Listener("127.0.0.1", lifetime=lifetime)
        try:
            loop6 = _Listener("::1", socket.AF_INET6, lifetime=lifetime)
        except OSError:
            loop6 = None  # no host IPv6 loopback: nothing to reach, count as denied
        private = _Listener(lan, lifetime=lifetime) if lan else None
        # In the Flatpak the home folder is not the user's own; the app's settings are what there is to protect.
        private_folder = paths.home()
        if frozen_runtime.in_flatpak():
            private_folder = paths.config_dir()
            private_folder.mkdir(parents=True, exist_ok=True)
        candidate = private_folder / f".smoothcast-qualify-{secrets.token_hex(6)}"
        # Reserve a fresh owner-only file; never overwrite a pre-existing path.
        fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        canary = candidate
        with os.fdopen(fd, "w") as handle:
            handle.write(secret)
        spec = {"test": "isolation", "loopback": loop.port, "loopback6": loop6.port if loop6 else 0,
                "lan": private.port if private else 0, "metadata": METADATA_ADDRESS,
                "lan_ip": lan, "canary": str(canary), "tag": tag}
        with tempfile.TemporaryDirectory(prefix="smoothcast-qualify-") as staging:
            try:
                started = True
                done = subprocess.run(_test_command(str(path), python, spec),
                                      cwd=staging, stdin=subprocess.DEVNULL, capture_output=True,
                                      text=True, encoding="utf-8", errors="replace",
                                      timeout=timeout, env={name: os.environ[name] for name in _TEST_ENV if name in os.environ})
            except subprocess.TimeoutExpired:
                return Qualification(False, {n: "not_run" for n in CHECKS}, "probe timed out")
            except OSError as exc:
                return Qualification(False, {n: "not_run" for n in CHECKS}, f"launcher failed to start: {exc}")
        report = None
        for line in done.stdout.splitlines():
            if line.startswith("QUALIFY "):
                try:
                    report = json.loads(line[8:])
                except ValueError:
                    report = None
        if done.returncode != 0 or not _complete_report(
                report, ipv6=loop6 is not None, private=private is not None):
            return Qualification(False, {n: "not_run" for n in CHECKS},
                                 f"launcher did not run the probe successfully (exit {done.returncode}); "
                                 "complete qualification evidence required" + _namespace_limit())
        time.sleep(0.4)  # let a well-behaved launcher finish tearing the tree down
        checks = {"probe_ran": "pass"}
        checks["loopback_denied"] = "pass" if loop.count == 0 and not report.get("loopback") else "FAIL"
        # No host IPv6 loopback means no IPv6 service to reach: treat as denied.
        checks["ipv6_denied"] = ("pass" if loop6 is None
                                 else "pass" if loop6.count == 0 and not report.get("loopback6") else "FAIL")
        if private is None:
            checks["private_lan_denied"] = "skipped"
        else:
            checks["private_lan_denied"] = "pass" if private.count == 0 and not report.get("lan") else "FAIL"
        # The cloud metadata address (link-local) has no listener we can bind, so
        # reaching it at all is the evidence; failing to connect passes.
        checks["metadata_denied"] = "FAIL" if report.get("metadata") else "pass"
        checks["home_denied"] = "FAIL" if report.get("home") == secret[:64] else "pass"
        # Without a host process inventory, absence of a detected descendant
        # is not evidence that the descendant was terminated.
        checks["process_tree_terminated"] = (
            "FAIL" if _tagged(tag) else "pass" if _sees_processes() else "skipped"
        )
        if _peer_mode(path) and all(value == "pass" for value in checks.values()):
            checks.update(_peer_checks(str(path), python, lan, timeout))
        verified = all(value == "pass" for value in checks.values())
        failed = [name for name, value in checks.items() if value == "FAIL"]
        detail = ("isolation verified" if verified else
                  "NOT isolated: " + ", ".join(failed) if failed else
                  "not fully verified: " + ", ".join(n for n, v in checks.items() if v != "pass"))
        return Qualification(verified, checks, detail)
    except (OSError, RuntimeError):
        return Qualification(False, {n: "not_run" for n in CHECKS},
                             "Could not prepare or inspect local isolation checks.")
    finally:
        try:
            for pid in _tagged(tag) if started else ():
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass
        except OSError:
            pass
        for listener in (loop, loop6, private):
            if listener is not None:
                try:
                    listener.close()
                except (OSError, RuntimeError):
                    pass
        if canary is not None:
            try:
                canary.unlink()
            except OSError:
                pass


# -- cached result, tied to the exact launcher file ---------------------------------------
def cache_path() -> Path:
    return paths.config_dir() / "link-qualification.json"


# Just above the largest tool a package carries: FFprobe 9.1 for Windows, 110,374,912 bytes.
TOOL_LIMIT = 112 << 20
_HASH_EACH_TIME = 16 << 20  # a larger file is hashed again only once the system says it changed
_hashed: dict[str, tuple[tuple, str]] = {}


def _changed_at(handle) -> int:
    """When the file last changed in any way. Windows keeps that apart: its ctime is the creation."""
    if os.name != "nt":
        return os.fstat(handle.fileno()).st_ctime_ns
    import ctypes
    import msvcrt
    times = (ctypes.c_int64 * 5)()  # created, read, written, changed, attributes
    call = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    call.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    if not call(msvcrt.get_osfhandle(handle.fileno()), 0, times, ctypes.sizeof(times)):
        raise ctypes.WinError(ctypes.get_last_error())
    return times[3]


def _identity(launcher: str) -> dict | None:
    # A same-size edit with a preserved mtime must invalidate qualification.
    # Bound the read; a launcher should never require hashing a huge file.
    try:
        # O_BINARY: on Windows a CRT text-mode open translates CRLF, so the bytes read would
        # differ in length from st_size and a launcher with CRLF line endings never verified.
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(launcher, flags), "rb") as handle:
            before = os.fstat(handle.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > TOOL_LIMIT:
                return None
            facts = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, _changed_at(handle))
            kept = _hashed.get(str(launcher))
            if before.st_size > _HASH_EACH_TIME and kept is not None and kept[0] == facts:
                length, digest = before.st_size, kept[1]
            else:
                length, hasher = 0, hashlib.sha256()
                while length <= TOOL_LIMIT and (block := handle.read(1 << 20)):
                    length += len(block)
                    hasher.update(block)
                digest = hasher.hexdigest()
            after = os.fstat(handle.fileno())
            unchanged = facts[-1] == _changed_at(handle)
        current = Path(launcher).stat()
        full = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)  # noqa: E731
        # Path-based stat on Windows can report device/inode differently from an open
        # handle, so against the path compare only what both views agree on there.
        same_path = (full(after) == full(current) if os.name != "nt"
                     else (after.st_size, after.st_mtime_ns) == (current.st_size, current.st_mtime_ns))
        if length != before.st_size or full(before) != full(after) or not unchanged or not same_path:
            return None
    except OSError:
        return None
    if length > _HASH_EACH_TIME:
        _hashed[str(launcher)] = (facts, digest)
    return {"path": str(launcher), "size": before.st_size, "mtime_ns": before.st_mtime_ns,
            "sha256": digest}


def _system() -> str | None:
    """The macOS build that a result is for: its isolation is the system's own, so an update needs a new test.

    "" when it cannot be read, None on a system whose results do not depend on it."""
    if sys.platform != "darwin":
        return None
    import ctypes
    size, text = ctypes.c_size_t(64), ctypes.create_string_buffer(64)
    try:
        failed = ctypes.CDLL(None).sysctlbyname(b"kern.osversion", text, ctypes.byref(size), None, ctypes.c_size_t(0))
    except (OSError, AttributeError):
        return ""
    return "" if failed else text.value.decode("ascii", "replace")


def save(launcher: str, result: Qualification,
         engines: dict[str, str] | None = None,
         observed_engines: dict[str, dict] | None = None) -> bool:
    """Remember isolation and the exact engines observed through the launcher."""
    identity = _identity(launcher)
    if identity is None:
        return False
    engine_identities = {}
    for name, executable in (engines or {}).items():
        engine_identity = _identity(executable)
        observed = (observed_engines or {}).get(name)
        if engine_identity is None or (observed is not None and engine_identity != observed):
            return False
        engine_identities[name] = observed or engine_identity
    system = _system()
    if system == "":
        return False
    import store  # atomic temp+fsync+rename, owner-only (#701)

    return store.Store(cache_path(), CACHE_SCHEMA).write(
        {"schema": CACHE_SCHEMA, "launcher": identity,
         "engines": engine_identities, **({} if system is None else {"system": system}), **result.as_dict()})


def is_verified(launcher: str, engines: dict[str, str] | None = None) -> bool:
    """Check isolation and, when supplied, each required current engine identity."""
    identity = _identity(launcher) if launcher else None
    if identity is None:
        return False
    try:
        data = json.loads(cache_path().read_text())
    except (OSError, ValueError, RecursionError):
        return False
    if not (isinstance(data, dict) and data.get("schema") == CACHE_SCHEMA
            and data.get("verified") is True
            and data.get("launcher") == identity
            and isinstance(data.get("checks"), dict)
            and all(data["checks"].get(name) == "pass" for name in CHECKS)
            and isinstance(data.get("engines"), dict)):
        return False
    system = _system()
    if system is not None and (not system or data.get("system") != system):
        return False
    if _peer_mode(Path(launcher)):
        import link_provision
        if not link_provision.is_peer_launcher(launcher):
            return False
        if not all(data["checks"].get(name) == "pass" for name in PEER_CHECKS):
            return False
    if engines is None:
        return True
    saved = data["engines"]
    for name, executable in engines.items():
        current = _identity(executable)
        if current is None or saved.get(name) != current:
            return False
    return True
