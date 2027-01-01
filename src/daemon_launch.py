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
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TextIO
from urllib.parse import urlsplit

import core_process
import daemon_spawn
import ipc_platform
import owner_arbitration
import paths
import process_identity
import settings
import store
import version
import web_launch

ENDPOINT_NAME = "core.json"
LOG_NAME = "core.log"
READY_TIMEOUT_S = 30.0
ATTACH_TIMEOUT_S = READY_TIMEOUT_S
KILL_REAP_S = 10.0  # a loaded host can take seconds to finish a SIGKILL
ALREADY_RUNNING = 3  # mirrors sc_core_daemon.ALREADY_RUNNING (kept here to stay import-light)
MAX_ENDPOINT_BYTES = 4096
BROWSER_FREE_ENV = "SMOOTHCAST_NO_BROWSER"


# -- endpoint file (written by the daemon, read by launchers) --------------------------
def endpoint_path(env: Mapping[str, str] | None = None) -> Path:
    return owner_arbitration.socket_path(env).with_name(ENDPOINT_NAME)


def _valid_owner_url(url: str, owner_url: object) -> bool:
    """Only an exact same-port IPv4 loopback URL from the private daemon record."""
    try:
        port = urlsplit(url).port
        return bool(port and owner_url == f"http://127.0.0.1:{port}/")
    except (TypeError, ValueError, AttributeError):
        return False


def write_endpoint(url: str, pin: str | None, *, path: Path | None = None,
                   pid: int | None = None, build: str | None = None,
                   owner_url: str | None = None) -> Path:
    """Atomically publish the daemon's URL (private file, owner-only)."""
    target = path or endpoint_path()
    payload = {"pid": os.getpid() if pid is None else pid, "url": url}
    if pin:
        payload["pin"] = pin
    if build:
        payload["build"] = build
    if owner_url is not None:
        if not _valid_owner_url(url, owner_url):
            raise ValueError("invalid local owner endpoint")
        payload["owner_url"] = owner_url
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
    build = data.get("build")
    if build is not None and (not isinstance(build, str) or not build or len(build) > 128):
        return None
    if "owner_url" in data and not _valid_owner_url(url, data["owner_url"]):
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
    ``portal_port`` (automatic 666 unless explicitly chosen) and the house PIN
    setting. Variables the caller already set win, so the headless harness keeps working.
    A ``SMOOTHCAST_TEST_CONTEXT=1`` environment never selects or probes the LAN (#3729).
    """
    if pick_ip is None:
        import lan_interfaces
        pick_ip = lan_interfaces.select_private_lan_ip
    portal = settings.PortalSettings.from_config(cfg)
    # A test-context daemon never serves the LAN (#3729): a leaked one would be an
    # open portal on the private network. The guard and its test were reverted on
    # their own branch (3af125e61) and never reached develop, so every hermetic
    # launch here still probed and bound the real interface. ``pick_ip`` must not
    # even be called in that case, hence a branch rather than a call in the ternary.
    loopback_only = env.get("SMOOTHCAST_TEST_CONTEXT") == "1"
    chosen = {
        "SMOOTHCAST_PORTAL_BIND": "127.0.0.1" if loopback_only else (pick_ip() or "127.0.0.1"),
        "SMOOTHCAST_PORTAL_PORT": str(portal.port if portal.port_custom
                                      and 49152 <= portal.port <= 65535 else 666),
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
    # Only the managed Linux service has a supervisor that will recreate the
    # room after an idle exit. An explicit address is not ours to change.
    if base.get("SMOOTHCAST_PNODE_STAGE_OWNER") == "1":
        env["SMOOTHCAST_AUTO_LAN_RECOVERY"] = (
            "0" if base.get("SMOOTHCAST_PORTAL_BIND") else "1")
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
        if not version.publish_live_revision(paths.cache_dir(), root=root, revision=commit):
            import error_log
            error_log.log("Could not publish running build identity",
                          code="app.build_identity_unpublished")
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


def verified_entry_url(url: str, build: str) -> tuple[str | None, str]:
    """Bound native DNS/HTTP checking in a child; never follow an unverified redirect."""
    import lan_entry_check
    try:
        lan_entry_check._room_address(url)
    except lan_entry_check.EntryCheckError:
        return None, "No private LAN room address; using the direct room URL."
    try:
        if getattr(sys, "frozen", False):
            import frozen_runtime
            executable = (str(frozen_runtime.companion_executable()) if os.name == "nt"
                          else sys.executable)
            command = [executable, "--_smoothcast-lan-entry-check"]
        else:
            command = [sys.executable, str(Path(__file__).resolve().with_name("lan_entry_check.py"))]
        result = subprocess.run([*command, url, build], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=8, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, "LAN entry verification could not finish; using the direct room URL."
    if result.returncode == 0:
        return "http://smoothcast.local/", ""
    detail = (result.stderr or "").strip().splitlines()
    # The probe emits fixed reason text, but avoid unbounded child output.
    reason = detail[-1][:240] if detail else "Portless LAN entry unavailable."
    return None, reason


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
        build = endpoint.get("build")
        local = endpoint.get("owner_url")
        if isinstance(local, str) and _valid_owner_url(url, local):
            print(f"SmoothCast node access: {url}", file=stream, flush=True)
            url = local
        elif isinstance(build, str) and build and os.environ.get("SMOOTHCAST_TEST_CONTEXT") != "1":
            entry, reason = verified_entry_url(url, build)
            print(f"SmoothCast node access: {url}", file=stream, flush=True)
            if entry:
                print(f"LAN entry {entry}: VERIFIED on this machine.", file=stream, flush=True)
                print(f"SmoothCast direct LAN fallback: {url}", file=stream, flush=True)
                url = entry
            else:
                print(f"LAN entry http://smoothcast.local/: NOT VERIFIED. {reason}",
                      file=stream, flush=True)
                print("Use the node access URL above. Check private-network access and mDNS resolution; "
                      "do not open router WAN ports.", file=stream, flush=True)
        elif os.environ.get("SMOOTHCAST_TEST_CONTEXT") != "1":
            print(f"SmoothCast node access: {url}", file=stream, flush=True)
            print("LAN entry http://smoothcast.local/: NOT VERIFIED (build identity unavailable).",
                  file=stream, flush=True)
        web_launch.open_web_ui(url, out=stream, **({"opener": opener} if opener else {}))
    else:
        print(f"SmoothCast web UI: {url}", file=stream, flush=True)


def wait_endpoint(*, timeout: float, sleep: Callable[[float], None] = time.sleep,
                  clock: Callable[[], float] = time.monotonic,
                  alive: Callable[[], bool] = lambda: True,
                  expect_pid: int | None = None,
                  verify: Callable[[int], bool] | None = None) -> dict | None:
    """The live endpoint; ``verify(pid)`` additionally vets an endpoint we did not spawn (#5567).

    ``expect_pid`` is the process we started; on Windows the daemon may be its child.
    """
    def current() -> dict | None:
        found = read_endpoint()
        if found is not None and verify is not None and not verify(found["pid"]):
            return None
        return found

    deadline = clock() + timeout
    while True:
        found = current()
        if found is not None and (expect_pid is None or ipc_platform.started_as(found["pid"], expect_pid)):
            return found
        if clock() >= deadline or not alive():
            return current() if expect_pid is None else None
        sleep(0.1)


def attach(*, quiet: bool = False, out: TextIO | None = None,
           opener: Callable[[str], bool] | None = None,
           timeout: float = ATTACH_TIMEOUT_S,
           verify: Callable[[int], bool] | None = None) -> int:
    """A daemon is already running: show where it is. Non-zero only when it cannot be found.

    The endpoint is announced only when its pid is verified as a SmoothCast daemon: a
    killed daemon's leftover endpoint (its pid possibly recycled) is never shown (#5567).
    """
    endpoint = wait_endpoint(timeout=timeout, alive=core_running,
                             verify=verify or core_process.is_core_process)
    if endpoint is None:
        print("SmoothCast is already running, but its web UI did not become ready. "
              f"Check {log_path()} for startup errors and retry once it is ready.",
              file=out or sys.stderr, flush=True)
        return ALREADY_RUNNING
    announce(endpoint, out=out, opener=opener, open_browser=not quiet)
    return 0


def spawn(command: list[str], *, cwd: Path, env: dict[str, str]) -> tuple[subprocess.Popen, Path]:
    """Start the daemon, its output going to the log file.

    Detached from this launcher, except under ``daemon_service.run_foreground`` (via ``daemon_spawn.attach``) (#3720):
    there the child stays attached with inherited output, for an OS service manager.
    """
    log = log_path()
    paths.ensure_private(log.parent)
    env = process_identity.tagged_environment("core", env)
    detach, attached = daemon_spawn.spawn_options(daemon_spawn.is_windows(), subprocess)
    if attached is not None:
        process = subprocess.Popen(command, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, **detach)
        attached.append(process)
        return process, log
    with open(log, "ab") as sink:
        process = subprocess.Popen(command, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                   stdout=sink, stderr=sink, **detach)
    return process, log


def start(command: list[str], *, cwd: Path, env: dict[str, str], quiet: bool = False,
          out: TextIO | None = None, opener: Callable[[str], bool] | None = None,
          timeout: float = READY_TIMEOUT_S, popen=spawn, verify: Callable[[int], bool] | None = None,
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
        return attach(quiet=quiet, out=stream, opener=opener, verify=verify)
    if code is None:  # alive but never served: do not leave an invisible daemon behind
        process.terminate()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(KILL_REAP_S)  # the caller rolls back only after a confirmed exit (#10165)
            except subprocess.TimeoutExpired:
                pass
        reason = f"it did not start serving within {timeout:.0f} s"
    else:
        reason = f"it exited with status {code}"
    print(f"SmoothCast could not start its web service: {reason}. Details: {log}",
          file=stream, flush=True)
    return code if isinstance(code, int) and code > 0 else 1


# -- default launch (#2007 cutover): start or attach, open the browser -----------------
IGNORED_ARGS = frozenset({"--web", "--web-daemon", "--reload-services"})  # legacy launcher/desktop flags


def daemon_command() -> list[str]:
    """How to run the daemon from this interpreter (a frozen build re-enters ``cli --core``)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--core"]
    return [sys.executable, str(Path(__file__).resolve().with_name("sc_core_daemon.py"))]


def _media(args: list[str]) -> list[str]:
    return [arg for arg in args if arg not in IGNORED_ARGS and not arg.startswith("--")]


def queue_media(media: list[str], *, out: TextIO | None = None) -> None:
    """Hand files from the command line to the running daemon's queue (was the window's job)."""
    if not media:
        return
    import local_api_transport
    for item in media:
        try:
            reply = local_api_transport.request(owner_arbitration.socket_path(), "queue.add",
                                                {"media": item})
        except (OSError, ValueError) as exc:
            reply = {"ok": False, "error": {"message": str(exc)}}
        if not reply.get("ok", True):
            print(f"SmoothCast could not queue {item}: {reply.get('error')}",
                  file=out or sys.stderr, flush=True)


def main(args: list[str] | None = None, *, root: Path | None = None,
         command: list[str] | None = None, env: Mapping[str, str] | None = None,
         opener: Callable[[str], bool] | None = None,
         running: Callable[[], bool] | None = None,
         start_daemon: Callable[..., int] | None = None,
         attach_daemon: Callable[..., int] | None = None,
         queue: Callable[[list[str]], None] | None = None) -> int:
    """Default launch: attach to the running daemon or start one, then open the browser.

    There is no native window and no fallback to one (#2007 owner ruling). Files named on
    the command line are added to the daemon's queue, as the window used to open them.
    """
    import start_minimised
    args = list(sys.argv[1:] if args is None else args)
    media = _media(args)
    queue = queue or queue_media
    extra = {"opener": opener} if opener is not None else {}
    if start_minimised.requested(args):
        # The updater's quiet restart (--minimised) must not raise a browser over the
        # user's work (#2100): the URL is still printed and the daemon serves as usual.
        extra["quiet"] = True
    if (running or core_running)():
        code = (attach_daemon or attach)(**extra)
    else:
        cwd = root or Path(__file__).resolve().parents[1]
        environment = launch_environment(os.environ if env is None else env)
        code = (start_daemon or start)(command or daemon_command(), cwd=cwd, env=environment,
                                       **extra)
    if code == 0:
        queue(media)
    return code


if __name__ == "__main__":  # a managed generation's entry (managed_probe.APP_ENTRY)
    import browser_open
    raise SystemExit(main(opener=browser_open.launch_opener()))
