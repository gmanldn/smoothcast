"""Launch and attach to the headless sc-core daemon that hosts the web UI (#2007). GTK-free.

The daemon (``sc_core_daemon.py``) publishes a private *endpoint* file once its portal
is bound: pid, browser URL and (only when the room requires one) the PIN. A launcher
reads it to open the browser at the same URL, whether it just started the daemon or
found one already running. The daemon also publishes the same build receipts the old
window did (``running-build.json`` and the one-use activation file), so the updater
can confirm a restart. Nothing here imports ``gi``.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TextIO

import ipc_platform
import owner_arbitration
import paths
import settings
import store
import version
import web_launch

ENDPOINT_NAME = "core.json"
LOG_NAME = "core.log"
READY_TIMEOUT_S = 30.0
ATTACH_TIMEOUT_S = 10.0
ALREADY_RUNNING = 3  # mirrors sc_core_daemon.ALREADY_RUNNING (kept here to stay import-light)
MAX_ENDPOINT_BYTES = 4096
BROWSER_FREE_ENV = "SMOOTHCAST_NO_BROWSER"
FOREGROUND_ENV = "SMOOTHCAST_BOOT_FOREGROUND"  # an OS service manager owns the daemon (#3720)
STOP_REQUEST_NAME = "core.stop"
STOP_GRACE_S = 30.0  # the daemon's ordered exit (cast stop, queue save) before a hard kill
RESTART_STATUS = 75  # EX_TEMPFAIL: the daemon left without being asked, so restart it


# -- endpoint file (written by the daemon, read by launchers) --------------------------
def endpoint_path(env: Mapping[str, str] | None = None) -> Path:
    return owner_arbitration.socket_path(env).with_name(ENDPOINT_NAME)


def write_endpoint(url: str, pin: str | None, *, path: Path | None = None,
                   pid: int | None = None) -> Path:
    """Atomically publish the daemon's URL (private file, owner-only)."""
    target = path or endpoint_path()
    payload = {"pid": os.getpid() if pid is None else pid, "url": url}
    if pin:
        payload["pin"] = pin
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    store.replace_bytes(target, json.dumps(payload).encode("utf-8"), mode=0o600)
    return target


def _pid_alive(pid: int) -> bool:
    return ipc_platform.pid_alive(pid)  # os.kill(pid, 0) would terminate it on Windows


def read_endpoint(path: Path | None = None) -> dict | None:
    """The published ``{pid, url[, pin]}``, or None when missing, malformed or stale."""
    target = path or endpoint_path()
    try:
        ipc_platform.check_private_dir(target.parent, ipc_platform.current_user())
        with target.open("rb") as stream:
            raw = stream.read(MAX_ENDPOINT_BYTES + 1)
        data = json.loads(raw) if len(raw) <= MAX_ENDPOINT_BYTES else None
    except (OSError, ValueError):  # includes PermissionError: an endpoint we cannot trust
        return None
    if not isinstance(data, dict):
        return None
    pid, url, pin = data.get("pid"), data.get("url"), data.get("pin")
    if (isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0
            or web_launch.host_url(type("U", (), {"url": url})()) is None
            or not (pin is None or (isinstance(pin, str) and pin.isdigit()))):
        return None
    return data if _pid_alive(pid) else None


def clear_endpoint(path: Path | None = None, *, pid: int | None = None) -> None:
    """Remove the endpoint, but only if this process published it."""
    target = path or endpoint_path()
    try:
        data = json.loads(target.read_bytes()[:MAX_ENDPOINT_BYTES])
        if isinstance(data, dict) and data.get("pid") == (os.getpid() if pid is None else pid):
            target.unlink()
    except (OSError, ValueError):
        pass


# -- portal parameters, resolved from the user's profile -------------------------------
def portal_environment(cfg: dict, env: Mapping[str, str], *,
                       pick_ip: Callable[[], str | None] | None = None) -> dict[str, str]:
    """``SMOOTHCAST_PORTAL_*`` for the daemon, from the same settings the window used.

    Same choices as the GTK portal: the private LAN address, the persisted
    ``portal_port`` (0 = pick one and let the daemon persist it) and the house PIN
    setting. Variables the caller already set win, so the headless harness keeps working.
    """
    if pick_ip is None:
        import lan_interfaces
        pick_ip = lan_interfaces.select_private_lan_ip
    portal = settings.PortalSettings.from_config(cfg)
    chosen = {
        "SMOOTHCAST_PORTAL_BIND": pick_ip() or "127.0.0.1",  # no LAN: still serve this machine
        "SMOOTHCAST_PORTAL_PORT": str(portal.port),
        "SMOOTHCAST_PORTAL_PIN_REQUIRED": "1" if portal.house_pin else "0",
    }
    return {key: env.get(key) or value for key, value in chosen.items()}


def launch_environment(base: Mapping[str, str], *, cfg: dict | None = None,
                       pick_ip: Callable[[], str | None] | None = None) -> dict[str, str]:
    """*base* plus the profile's portal parameters, so a launched daemon serves the web UI.

    Without ``SMOOTHCAST_PORTAL_BIND`` the daemon hosts nothing, publishes no endpoint and
    ``start`` gives up after ``READY_TIMEOUT_S`` (#3334). Values already in *base* win.
    """
    if cfg is None:
        import config_persistence
        cfg = config_persistence.load_config()
    env = dict(base)
    env.update(portal_environment(cfg, base, pick_ip=pick_ip))
    return env


def log_path() -> Path:
    return paths.state_dir() / LOG_NAME


# -- build receipts (the updater waits for these) --------------------------------------
def publish_build_identity(env: Mapping[str, str] | None = None) -> None:
    """Publish the loaded commit the way the window did after first paint; best-effort."""
    source = os.environ if env is None else env
    commit = version.RUNNING_REVISION
    if sys.platform.startswith("linux") and commit:
        root = version.installation_root(Path(version.__file__).resolve().parents[1])
        version.publish_live_revision(paths.cache_dir(), root=root, revision=commit)
    ready = source.get("SMOOTHCAST_ACTIVATION_READY")
    if not ready or not commit:
        return
    try:
        store.replace_bytes(ready, commit.encode("ascii"))
    except (OSError, UnicodeError):
        return
    try:
        import install_store
        install_store.initialize(record_start=False)
        install_store.record_successful_activation(build_revision=commit)
    except Exception as exc:  # noqa: BLE001 - a failed diagnostic store must not undo activation
        print(f"Install state activation record unavailable: {exc}", file=sys.stderr)


# -- launcher side ---------------------------------------------------------------------
def core_running() -> bool:
    """True when a live daemon holds this user's core lock."""
    return owner_arbitration.core_owns()


def announce(endpoint: Mapping[str, object], *, out: TextIO | None = None,
             opener: Callable[[str], bool] | None = None, open_browser: bool = True) -> None:
    """Print the URL (and PIN when required) and open the browser unless told not to."""
    stream = out or sys.stderr
    url = str(endpoint["url"])
    interactive = open_browser and not os.environ.get(BROWSER_FREE_ENV)
    # Quiet launch output may be retained in a service journal. Keep the PIN
    # in its existing private endpoint rather than emitting it to that log.
    if interactive and endpoint.get("pin"):
        print(f"SmoothCast room PIN: {endpoint['pin']}", file=stream, flush=True)
    if interactive:
        web_launch.open_web_ui(url, out=stream, **({"opener": opener} if opener else {}))
    else:
        print(f"SmoothCast web UI: {url}", file=stream, flush=True)


def wait_endpoint(*, timeout: float, sleep: Callable[[float], None] = time.sleep,
                  clock: Callable[[], float] = time.monotonic,
                  alive: Callable[[], bool] = lambda: True,
                  expect_pid: int | None = None) -> dict | None:
    deadline = clock() + timeout
    while True:
        found = read_endpoint()
        if found is not None and (expect_pid is None or found["pid"] == expect_pid):
            return found
        if clock() >= deadline or not alive():
            return read_endpoint() if expect_pid is None else None
        sleep(0.1)


def attach(*, quiet: bool = False, out: TextIO | None = None,
           opener: Callable[[str], bool] | None = None,
           timeout: float = ATTACH_TIMEOUT_S) -> int:
    """A daemon is already running: show where it is. Non-zero only when it cannot be found."""
    endpoint = wait_endpoint(timeout=timeout)
    if endpoint is None:
        print("SmoothCast is already running but is not serving the web UI. "
              f"See {log_path()}; stop that process and retry.", file=out or sys.stderr, flush=True)
        return ALREADY_RUNNING
    announce(endpoint, out=out, opener=opener, open_browser=not quiet)
    return 0


def _windows() -> bool:
    return os.name == "nt"


_attached: list | None = None  # set by run_foreground: spawn keeps the child instead of detaching


def spawn(command: list[str], *, cwd: Path, env: dict[str, str]) -> tuple[subprocess.Popen, Path]:
    """Start the daemon, its output going to the log file.

    Detached from this launcher, except under ``run_foreground``: there the child stays in
    the service's process group with inherited output (the journal), so the supervisor can
    stop it and a Windows ``CTRL_BREAK`` or stop request reaches it.
    """
    log = log_path()
    paths.ensure_private(log.parent)
    attached = _attached is not None
    options: dict = {}
    if _windows():
        options["creationflags"] = ((0 if attached else getattr(subprocess, "DETACHED_PROCESS", 0))
                                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    elif not attached:
        options["start_new_session"] = True
    if attached:
        process = subprocess.Popen(command, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, **options)
        _attached.append(process)
        return process, log
    with open(log, "ab") as sink:
        process = subprocess.Popen(command, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                   stdout=sink, stderr=sink, **options)
    return process, log


def start(command: list[str], *, cwd: Path, env: dict[str, str], quiet: bool = False,
          out: TextIO | None = None, opener: Callable[[str], bool] | None = None,
          timeout: float = READY_TIMEOUT_S, popen=spawn,
          on_started: Callable[[subprocess.Popen], None] | None = None) -> int:
    """Start the daemon, wait for its endpoint, announce it. 0 on success, else an error code."""
    stream = out or sys.stderr
    # Every launcher (daemon_default, the cutover entries) relies on this: without the
    # profile's portal parameters the daemon serves nothing and is killed below (#3334).
    env = launch_environment(env)
    try:
        process, log = popen(command, cwd=cwd, env=env)
    except OSError as exc:
        print(f"SmoothCast could not start its service: {exc}. See {log_path()}.",
              file=stream, flush=True)
        return 1
    if on_started is not None:
        on_started(process)
    endpoint = wait_endpoint(timeout=timeout, alive=lambda: process.poll() is None,
                             expect_pid=process.pid)
    if endpoint is not None:
        announce(endpoint, out=stream, opener=opener, open_browser=not quiet)
        return 0
    code = process.poll()
    if code == ALREADY_RUNNING:  # lost a start race: the winner's endpoint is the answer
        return attach(quiet=quiet, out=stream, opener=opener)
    if code is None:  # alive but never served: do not leave an invisible daemon behind
        process.terminate()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()
        reason = f"it did not start serving within {timeout:.0f} s"
    else:
        reason = f"it exited with status {code}"
    print(f"SmoothCast could not start its web service: {reason}. Details: {log}",
          file=stream, flush=True)
    return code if isinstance(code, int) and code > 0 else 1


# -- graceful stop without a console or signal (Windows #3249) -------------------------
def stop_request_path() -> Path:
    return endpoint_path().with_name(STOP_REQUEST_NAME)


def request_stop(pid: int, *, path: Path | None = None) -> None:
    """Ask the daemon *pid* to run its ordered exit: a private file its loop polls.

    ``terminate()`` on Windows is a hard kill and a detached child has no console for
    ``CTRL_BREAK``. The file lives in the same private directory as the endpoint.
    """
    target = path or stop_request_path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    store.replace_bytes(target, json.dumps({"pid": pid}).encode("utf-8"), mode=0o600)


def consume_stop_request(path: Path | None = None, *, pid: int | None = None) -> bool:
    """True once (and the file is removed) when a stop was requested for this process."""
    try:
        target = path or stop_request_path()
        data = json.loads(target.read_bytes()[:MAX_ENDPOINT_BYTES])
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or data.get("pid") != (os.getpid() if pid is None else pid):
        return False  # someone else's request; never act on it
    try:
        target.unlink()
    except OSError:
        pass
    return True


def stop_process(process: subprocess.Popen) -> None:
    """Graceful stop of a daemon child: SIGTERM, or the stop request file on Windows."""
    if _windows():
        try:
            request_stop(process.pid)
            return
        except OSError:
            pass  # fall through: a hard stop is better than leaving it behind
        process.terminate()
        return
    process.send_signal(signal.SIGTERM)


# -- foreground supervision (an OS service manager owns this process) -------------------
def _install_stop_handlers(callback: Callable[[], None]) -> Callable[[], None]:
    """Route SIGINT/SIGTERM (and Windows SIGBREAK) to *callback*; return the restorer."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    previous = {}
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        number = getattr(signal, name, None)
        if number is not None:
            previous[number] = signal.signal(number, lambda *_: callback())

    def restore() -> None:
        for number, handler in previous.items():
            signal.signal(number, handler)
    return restore


def supervise(process: subprocess.Popen, requested: threading.Event, *, grace: float = STOP_GRACE_S,
              clock: Callable[[], float] = time.monotonic,
              stop: Callable[[subprocess.Popen], None] = stop_process,
              err: TextIO | None = None) -> int:
    """Stay attached to *process* until it exits; map its exit to a service status.

    A requested stop is forwarded once, then a hard kill after *grace*. A child that
    leaves without being asked (for example the updater's SIGTERM) returns
    ``RESTART_STATUS`` so ``Restart=on-failure`` brings the new build up. A lost singleton
    race keeps ``ALREADY_RUNNING`` (the unit must not restart-loop on it).
    """
    stream = err or sys.stderr
    sent_at: float | None = None
    killed = False
    while True:
        try:
            code = process.wait(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            pass
        if not requested.is_set():
            continue
        if sent_at is None:
            sent_at = clock()
            stop(process)
        elif not killed and clock() - sent_at >= grace:
            print("SmoothCast: daemon did not stop in time; killing it.", file=stream, flush=True)
            process.kill()
            killed = True
    if killed:
        return 1
    if requested.is_set():
        return 0 if code in (0, -signal.SIGTERM, -signal.SIGINT) else (code if code > 0 else 1)
    if code == 0:
        print("SmoothCast: daemon stopped without a service stop request; restarting.",
              file=stream, flush=True)
        return RESTART_STATUS
    return code if code > 0 else 1


def run_foreground(start: Callable[..., int], command: list[str], *, cwd: Path, env: dict[str, str],
                   opener: Callable[[str], bool] | None, quiet: bool,
                   install: Callable[[Callable[[], None]], Callable[[], None]] = _install_stop_handlers,
                   **supervise_options) -> int:
    """Run *start* (the normal launch, including any exact activation receipt) with an
    attached child, then stay alive supervising it. Returns the service exit status."""
    global _attached
    requested = threading.Event()
    children: list[subprocess.Popen] = []
    restore = install(requested.set)
    _attached = children
    try:
        result = start(command, cwd=cwd, env=env, opener=opener, quiet=quiet)
    finally:
        _attached = None
    try:
        if result:
            return result
        if not children:
            print("SmoothCast: no daemon process to supervise.", file=sys.stderr, flush=True)
            return 1
        return supervise(children[0], requested, **supervise_options)
    finally:
        restore()
