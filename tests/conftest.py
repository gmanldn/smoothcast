"""Fail-closed test environment: never connect GTK to the user's session.

Ordinary pytest is entirely headless. Clear inherited display/session channels
*before* collection, so even an accidental direct PyGObject import cannot
connect to the user's running Wayland/X11 desktop or D-Bus session.

Only the separate opt-in scripts/test_gui_isolated.py may create GTK windows,
and it supplies its own disposable Xvfb session and credentials.
"""
from __future__ import annotations

import atexit
import importlib
import os
import shutil
import tempfile

os.environ["SMOOTHCAST_TEST_CONTEXT"] = "1"
# Never read or write a developer's real home: settings (hls_port, cache_cap_mb),
# the cache dir (session.json, server.log) and the error log all live under HOME.
# Set before any test imports modules that compute paths from Path.home().


def _scratch_base() -> str:
    """The temp dir, or a disk-backed one when /tmp is a nearly full tmpfs (< 2 GiB free)."""
    base = tempfile.gettempdir()
    try:
        if shutil.disk_usage(base).free >= 2 * 1024**3:
            return base
        alt = os.path.join(os.path.expanduser("~"), ".cache", "smoothcast-test-scratch")
        os.makedirs(alt, mode=0o700, exist_ok=True)
        return alt if shutil.disk_usage(alt).free > shutil.disk_usage(base).free else base
    except OSError:
        return base


def _prune_stale_scratch(max_age_seconds: int = 3600) -> None:
    """Delete this user's abandoned test scratch dirs so /tmp (often a small tmpfs) cannot fill.

    Upload tests refuse to run below a free-space floor, so leaked homes turned into
    spurious 507 failures. Only our own prefixes, our own uid, real directories (never
    symlinks) and anything idle for an hour, so a concurrent run is left alone.
    """
    import time
    cutoff = time.time() - max_age_seconds
    for root in {tempfile.gettempdir(), _scratch_base()}:
        _prune_dir(root, cutoff)


def _prune_dir(root: str, cutoff: float) -> None:
    try:
        names = os.listdir(root)
    except OSError:
        return
    for name in names:
        if not name.startswith(("smoothcast-test-home-", "smoothcast-test-config-")):
            continue
        path = os.path.join(root, name)
        try:
            info = os.lstat(path)
            if (not os.path.isdir(path) or os.path.islink(path) or info.st_mtime > cutoff
                    or (hasattr(os, "getuid") and info.st_uid != os.getuid())):
                continue
            shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue


if not os.environ.get("PYTEST_XDIST_WORKER"):
    _prune_stale_scratch()
_HOME = tempfile.mkdtemp(prefix="smoothcast-test-home-", dir=_scratch_base())
# Opt-in browser smoke tests need the developer's installed Playwright browsers,
# which live under the real HOME; point at them (read-only) before HOME is swapped.
if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
    if os.name == "nt":
        _browser_cache = os.environ.get("LOCALAPPDATA") or os.path.join(
            os.path.expanduser("~"), "AppData", "Local")
    else:
        _browser_cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(
            os.path.expanduser("~"), ".cache")
    _real_pw = os.path.join(_browser_cache, "ms-playwright")
    if os.path.isdir(_real_pw):
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _real_pw
os.environ["HOME"] = _HOME
atexit.register(shutil.rmtree, _HOME, ignore_errors=True)  # never leak a home per run
# Windows Path.home() and paths.py do not use HOME.
if os.name == "nt":
    os.environ["USERPROFILE"] = _HOME
    os.environ["APPDATA"] = os.path.join(_HOME, "AppData", "Roaming")
    os.environ["LOCALAPPDATA"] = os.path.join(_HOME, "AppData", "Local")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_HOME, ".config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_HOME, ".cache")
os.environ["XDG_DATA_HOME"] = os.path.join(_HOME, ".local", "share")
os.environ["XDG_STATE_HOME"] = os.path.join(_HOME, ".local", "state")
# The user's live runtime directory, captured before it is replaced (guarded below, #3593).
_REAL_XDG_RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", "")
# A short private runtime dir per process (xdist workers included). Popping the variable
# sent every daemon endpoint to the shared /tmp/smoothcast-<uid> fallback, which is the
# real daemon's dir on hosts without XDG_RUNTIME_DIR, so parallel tests raced there and
# could take the real core lock (#3588, #3593). Short: AF_UNIX sockets live under it.
if os.name == "nt":
    os.environ.pop("XDG_RUNTIME_DIR", None)
else:
    _RUNTIME = tempfile.mkdtemp(prefix="sct-", dir="/tmp")
    os.environ["XDG_RUNTIME_DIR"] = _RUNTIME
    atexit.register(shutil.rmtree, _RUNTIME, ignore_errors=True)
os.environ["GDK_BACKEND"] = "x11"  # No X11 server without DISPLAY.
for name in (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "DBUS_SESSION_BUS_ADDRESS",
    "XAUTHORITY",
    "SMOOTHCAST_GUI_TEST_ISOLATED",
):
    os.environ.pop(name, None)


import sys  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

import pytest  # noqa: E402

import product_remote_fence as _product_remote_fence
from receiver_test_fence import install as _install_receiver_fence, install_child as _install_child_fence  # noqa: E402

_install_receiver_fence()
_FENCE_DIR = Path(_HOME) / "receiver-fence"
_install_child_fence(_FENCE_DIR)
_product_remote_fence.install(str(_FENCE_DIR))
_product_remote_fence.install_child(str(_FENCE_DIR))
os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, (str(_FENCE_DIR), os.environ.get("PYTHONPATH", ""))))

# Put ``src`` on the path once. The fixtures below used to insert it on every
# test; that grew ``sys.path`` by an entry per test, and ``test_demo_mode``
# joins ``sys.path`` into ``PYTHONPATH`` for a child process, which then fails
# with E2BIG (argument list too long) once the joined value passes MAX_ARG_STRLEN.
_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

# Test helper servers (fake receivers, HLS/mesh fixtures) are stdlib
# ``http.server`` classes whose bind does a reverse-DNS ``socket.getfqdn``. On hosted macOS
# that stalls ~35 s per server and, because CPython serialises gethostbyname/gethostbyaddr
# behind one process-wide lock on macOS, it also starves every other lookup in the worker
# (the fake-DLNA e2e setup, background receiver scans). Nothing reads ``server_name``.
# Product listeners already use ``http_listener`` (#4052); give the test fixtures the same bind.
import http.server as _stdlib_http_server  # noqa: E402

import http_listener as _http_listener  # noqa: E402

_stdlib_http_server.HTTPServer.server_bind = _http_listener._NoLookupBind.server_bind  # type: ignore[method-assign]

# Every run, not only ``agent.py ship``, yields CPU/I-O to the owner's desktop and
# live casts (#2396). xdist workers inherit it; opt out with SMOOTHCAST_TEST_PRIORITY=normal.
if not os.environ.get("PYTEST_XDIST_WORKER") and os.environ.get(
        "SMOOTHCAST_TEST_PRIORITY", "").strip().lower() != "normal":
    import process_priority as _process_priority
    _process_priority.yield_current_process()

# Guard (#3593): no test may touch the real per-user runtime dir: the shared
# /tmp/smoothcast-<uid> endpoint fallback or the session's real XDG_RUNTIME_DIR/smoothcast.
# That is where a real daemon's socket, token and core lock live. An in-process access
# is refused with PermissionError and fails the test even if the code under test
# swallows the error. Child processes inherit the private XDG_RUNTIME_DIR above.
_RUNTIME_EVENTS = frozenset({
    "open", "os.mkdir", "os.rename", "os.replace", "os.remove", "os.rmdir", "os.chmod",
    "os.chown", "os.link", "os.symlink", "os.truncate", "os.utime", "shutil.rmtree",
    "socket.bind", "socket.connect",
})
_REAL_RUNTIME_ROOTS: tuple[str, ...] = ()
_real_runtime_hits: list[str] = []


def _real_runtime_roots() -> tuple[str, ...]:
    if os.name == "nt":
        return ()
    import ipc_platform
    # Ask the product where its fallback lives: a path too long for AF_UNIX forces it.
    fallback = ipc_platform.default_endpoint_path({"XDG_RUNTIME_DIR": "/" + "x" * 200})
    roots = {str(fallback.parents[1])}
    if _REAL_XDG_RUNTIME_DIR and os.path.isabs(_REAL_XDG_RUNTIME_DIR):
        roots.add(os.path.join(_REAL_XDG_RUNTIME_DIR, "smoothcast"))
    return tuple(sorted(roots))


def _touches_real_runtime(value) -> str | None:
    if isinstance(value, tuple):  # socket address
        return None
    try:
        text = os.path.abspath(os.fsdecode(value))
    except (TypeError, ValueError):
        return None
    for root in _REAL_RUNTIME_ROOTS:
        if text == root or text.startswith(root + os.sep):
            return text
    return None


def _real_runtime_audit(event: str, args: tuple) -> None:
    if event not in _RUNTIME_EVENTS or not _REAL_RUNTIME_ROOTS:
        return
    candidates = args[1:2] if event.startswith("socket.") else args[:2]
    for value in candidates:
        if isinstance(value, int):
            continue
        hit = _touches_real_runtime(value)
        if hit is not None:
            _real_runtime_hits.append(f"{event} {hit}")
            raise PermissionError(13, "test touched the real SmoothCast runtime dir (#3593)", hit)


_REAL_RUNTIME_ROOTS = _real_runtime_roots()
sys.addaudithook(_real_runtime_audit)


@pytest.fixture
def short_ipc_path():
    """Private short IPC root, independent of the pytest scratch path."""
    with tempfile.TemporaryDirectory(prefix="sci-", dir="/tmp" if os.name != "nt" else None) as root:
        yield Path(root)


@pytest.fixture(autouse=True)
def _agent_feed_cache_off(monkeypatch):
    """The coordination script's shared claim-feed cache lives in the git common dir; a test that
    wants it points SC_FEED_CACHE at a temporary directory (#5667)."""
    monkeypatch.setenv("SC_FEED_CACHE", "off")


@pytest.fixture(autouse=True)
def _update_admission_not_left_reserved():
    """A successful bounce keeps the process-wide gate reserved until exit; a test that drives one
    must not make later tests in the same worker see an update restart (503 draining)."""
    yield
    admission = sys.modules.get("update_admission")
    if admission is not None:
        admission.shared.release()


@pytest.fixture(autouse=True)
def _never_reach_the_product_remote():
    """A refused real ``gh`` or Git remote call fails the test even when the code swallows it (#10306)."""
    yield
    hits = _product_remote_fence.take_hits(str(_FENCE_DIR))
    if hits:
        pytest.fail("reached for the real product remote without a fake: " + "; ".join(sorted(set(hits))[:5]), pytrace=False)


@pytest.fixture
def no_live_pull_requests(monkeypatch):
    """`agent.py start`, `fleet` and `board` as on a day with no open pull request or workflow run (#10306).

    Opt in with ``pytestmark = pytest.mark.usefixtures("no_live_pull_requests")``. Only the live
    defaults are replaced: a test that passes its own runner still exercises the real lookup.
    """
    import subprocess

    import agent
    import agent_repair
    import queue_health
    real = agent.related_work

    def nothing(*args):
        return subprocess.CompletedProcess(args, 0, "[]", "")

    monkeypatch.setattr(agent_repair, "start_held_repair", lambda _agent: None)
    monkeypatch.setattr(agent, "related_work", lambda number, issue, runner=None: real(number, issue, runner or nothing))
    monkeypatch.setattr(queue_health, "report", lambda _gh: ["ready PRs: none"])
    monkeypatch.setattr(agent.pipeline_lag, "board_line", lambda _root: "pipeline: not read")


@pytest.fixture(autouse=True)
def _agent_viewer_login_forgotten():
    """The per-process signed-in login memo must not leak between tests (#5804)."""
    agent = sys.modules.get("agent")
    if agent is not None:
        agent._viewer_memo.clear()
    yield
    agent = sys.modules.get("agent")
    if agent is not None:
        agent._viewer_memo.clear()


@pytest.fixture(autouse=True)
def _store_set_aside_notices_forgotten():
    """``store`` remembers set-aside files for the whole run, so one test's corrupt or future file
    would put the host banner above Live in a later test's portal (#9276)."""
    yield
    store = sys.modules.get("store")
    if store is not None:
        store.QUARANTINED.clear()
        store.FUTURE_SET_ASIDE.clear()


@pytest.fixture(autouse=True)
def _never_touch_real_runtime_dir():
    """Fail a test whose IPC endpoint or core lock resolved into the real runtime dir (#3593)."""
    _real_runtime_hits.clear()
    yield
    if _real_runtime_hits:
        hits = sorted(set(_real_runtime_hits))
        _real_runtime_hits.clear()
        pytest.fail("touched the real per-user SmoothCast runtime dir; give the test a short "
                    f"private XDG_RUNTIME_DIR: {hits[:5]}", pytrace=False)


# Only these modules use the real FFmpeg version probe (#242, real encodes #9203).
_REAL_FFMPEG_PROBE_MODULES = {"test_ffmpeg_version_guard", "test_streamer_startup_window",
                              "test_transcode_conformance"}


def leak_snapshot() -> tuple[frozenset[str], dict[str, str]]:
    """Live non-daemon thread names plus the environment, for the opt-in leak check."""
    import threading
    return (frozenset(t.name for t in threading.enumerate() if not t.daemon and t.is_alive()),
            dict(os.environ))


def leak_report(before, after) -> list[str]:
    """Human-readable leaks between two ``leak_snapshot()`` results."""
    threads = sorted(after[0] - before[0])
    env = sorted(k for k in set(before[1]) | set(after[1]) if before[1].get(k) != after[1].get(k))
    return ([f"thread still running: {name}" for name in threads]
            + [f"environment variable changed: {name}" for name in env])


_LEAKS: list[str] = []


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    """Opt in with SMOOTHCAST_LEAK_CHECK=1: name the test that leaks threads or env vars.

    Solo-pass / suite-fail order bugs come from state one test leaves for the next; this
    measures around the whole test, fixtures' teardown included, so it names the polluter
    rather than the victim. Off by default (#7692).
    """
    if os.environ.get("SMOOTHCAST_LEAK_CHECK") != "1":
        yield
        return
    before = leak_snapshot()
    yield
    leaks = leak_report(before, leak_snapshot())
    if leaks:
        _LEAKS.append(f"{item.nodeid}: " + "; ".join(leaks))


def pytest_sessionfinish(session, exitstatus):
    if _LEAKS:
        print("\nLEAK CHECK: " + "\n  ".join(["tests leaked state"] + _LEAKS), file=sys.stderr)
        session.exitstatus = 1


def loaded_module(name: str):
    """An already-imported module, fully initialised, or None; never a first import.

    A thread left running by an earlier test can be halfway through importing it, so
    ``sys.modules`` alone may hand back a module still missing its globals (#9690).
    ``import_module`` waits on that import's lock.
    """
    return importlib.import_module(name) if name in sys.modules else None


@pytest.fixture(autouse=True)
def _magnet_answer_cache_forgotten():
    """The ten-minute magnet answer cache is per-process; one test's search must not feed the next (#8137)."""
    module = loaded_module("link_acquisition")
    if module is not None:
        module._MAGNET_CACHE.clear()
        module.stremio_addons.forget_hints()
    yield


@pytest.fixture(autouse=True)
def _no_download_tools_of_our_own(monkeypatch):
    """A test never downloads aria2c, slirp4netns or bwrap (#10788); test_link_tools.py turns them on, with a fake web."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "src"))
    import link_tools

    monkeypatch.setattr(link_tools, "_row", lambda _name: {})


@pytest.fixture(autouse=True)
def _no_real_owner_checkout_sync(monkeypatch):
    """Lifecycle tests must never fast-forward the developer's real checkout (#2961)."""
    monkeypatch.setenv("SMOOTHCAST_NO_OWNER_SYNC", "1")


@pytest.fixture(autouse=True)
def _private_ship_slot_pool(monkeypatch):
    """``agent.cmd_ship`` takes a host-wide ship slot; a test must never queue behind real
    ships or hold one of their slots (#9478). Only the ship slot root moves: the pytest
    permit pool is untouched. A test that sets the budget dir itself still steers it."""
    scripts = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts not in sys.path:
        sys.path.append(scripts)
    from ci import ship_slots

    real, outer = ship_slots.ship_root, os.environ.get("SMOOTHCAST_PROCESS_BUDGET_DIR")

    def private(root=None):
        if root is None and os.environ.get("SMOOTHCAST_PROCESS_BUDGET_DIR") == outer:
            root = Path(_HOME) / "ship-slots"
        return real(root)

    monkeypatch.setattr(ship_slots, "ship_root", private)


@pytest.fixture(autouse=True)
def _no_real_local_lease_table(monkeypatch):
    """Coordination tests mock GitHub; they must not touch the real host-wide lease table (#3269)."""
    monkeypatch.setenv("SC_LOCAL_LEASES", "0")


@pytest.fixture(autouse=True)
def _no_real_ship_lease_wait(monkeypatch):
    """Ship tests mock GitHub; the bounded ship-lease wait (#3513) must not poll the real
    claim feed or the host FIFO. Tests of the wait set SC_SHIP_LEASE_WAIT themselves."""
    monkeypatch.setenv("SC_SHIP_LEASE_WAIT", "0")


@pytest.fixture(autouse=True)
def _no_real_cast_status_connection():
    """A failed fake catt read must never open a real PyChromecast socket.

    ``CattBackend`` falls back to a kept direct status connection (#686);
    tests that want it substitute ``backend._mirror`` with a fake.
    """
    try:
        import castctl
    except ImportError:
        yield
        return
    with mock.patch.object(castctl._StatusMirror, "info", lambda self, host, timeout: None), \
         mock.patch.object(castctl._StatusMirror, "connected", lambda self, host: False):
        yield


@pytest.fixture(autouse=True)
def _forget_media_stream_linger():
    """A film streamed by one test must not read as "somebody is watching" in the next (#5600)."""
    yield
    module = sys.modules.get("media_activity")
    if module is not None:
        module.shared.reset()


@pytest.fixture(autouse=True)
def _release_loopback_ingress():
    """Stop the process-wide growing/range loopback server after every test.

    One shared server serves arriving uploads and browser ranges; if a test
    starts it and the next test asserts a clean shutdown leaves nothing
    listening (#465), the leftover listener would fail that test. Stopping it
    here keeps the server scoped to the test that published a source.
    """
    yield
    try:
        import growing_http
    except ImportError:
        return
    growing_http.shutdown()


@pytest.fixture(autouse=True)
def _agent_start_claim_feed_is_hermetic(monkeypatch):
    """`agent.py start` reads the live claim feed for the agent cap (#7433).

    Without this, start tests depend on real GitHub state: they fail on hosted
    runners with no GH_TOKEN and on a host already at the cap (#7469).
    """
    agent = sys.modules.get("agent")
    if agent is not None and hasattr(agent, "live_claims_for_cap"):
        monkeypatch.setattr(agent, "live_claims_for_cap", lambda: [])
    yield


@pytest.fixture(autouse=True)
def _stub_ffmpeg_version_probe(request, monkeypatch):
    """Tests that mock subprocesses must not hit the real ``ffmpeg -version`` probe.

    ``Session.start_transcode`` now verifies the FFmpeg version first (a
    subprocess). Tests that drive it with a mocked ``Popen`` would otherwise
    depend on whether the machine has a compatible ffmpeg and on how Popen is
    mocked, so the probe is stubbed everywhere except its own tests.
    """
    if request.path.stem in _REAL_FFMPEG_PROBE_MODULES:
        return
    try:
        import streamer
    except ImportError:
        return
    # Share the test's undo stack so nested overrides unwind in reverse order.
    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: (7, 0))


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    from journey_scheduling import configure_distribution

    # xdist is a dev dependency; serial pytest remains supported without it.
    if not config.pluginmanager.hasplugin("xdist"):
        config.addinivalue_line("markers", "xdist_group(name): keep an ordered journey on one worker")
    configure_distribution(config)


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    from journey_scheduling import configure_worker

    configure_worker(node)


def pytest_collection_modifyitems(config, items):
    """Skip documented per-platform gaps (tests/platform_gaps.py), by exact id."""
    _apply_quarantine(items)
    _apply_tiers(items)
    import sys

    import pytest

    from platform_gaps import GAPS

    gaps = GAPS.get(sys.platform, {})   # Linux has no entries: it skips nothing
    for item in items:
        reason = gaps.get(item.nodeid.split("tests/", 1)[-1])
        if reason:
            item.add_marker(pytest.mark.skip(
                reason=f"known {sys.platform} gap (#258): {reason}"))


def _apply_quarantine(items):
    """Excuse only dated, owned quarantine entries (#700); any other failure stays red."""
    import datetime
    import json
    import pathlib
    import pytest
    try:
        entries = json.loads((pathlib.Path(__file__).with_name("quarantine.json")).read_text())["entries"]
    except (OSError, ValueError, KeyError):
        return
    today = datetime.date.today().isoformat()
    for item in items:
        entry = entries.get(item.nodeid)
        if entry and str(entry.get("expires", "")) >= today:
            item.add_marker(pytest.mark.xfail(
                reason=f"quarantined: #{entry.get('ticket')} owner {entry.get('owner')} until {entry['expires']}",
                strict=False))


_TIER_CACHE: dict = {}
_INTEGRATION_HINTS = ("import socket", "http.server", "subprocess", "ThreadingHTTPServer",
                      "urlopen", "http.client", "socketserver", "Popen(")


def _apply_tiers(items):
    """Tag unmarked tests from file-level I/O hints; this inferred unit set is broad (#699).

    Explicit unit/contract/integration/e2e markers always win. Ring1's bounded ship set is
    maintained separately in ``scripts/ci/fast_gate.py``; ``pytest -m unit`` is not that gate.
    """
    import pytest
    explicit = {"unit", "contract", "integration", "e2e"}
    for item in items:
        if explicit & {m.name for m in item.iter_markers()}:
            continue
        path = str(item.fspath)
        tier = _TIER_CACHE.get(path)
        if tier is None:
            try:
                text = open(path, encoding="utf-8").read()
            except OSError:
                text = ""
            tier = "integration" if any(h in text for h in _INTEGRATION_HINTS) else "unit"
            _TIER_CACHE[path] = tier
        item.add_marker(getattr(pytest.mark, tier))


# Hardware-to-software retry tests script a stalled VAAPI attempt followed by a
# software one. That only happens when VAAPI counts as usable, which depends on
# the host (render node present, Linux): hosted macOS/Windows/Linux runners
# have none, so the scripted sequence never started. Make availability
# deterministic for exactly these modules.
_VAAPI_READY_MODULES = frozenset({
    "test_audio_delay", "test_audio_tracks", "test_encoder_attempt_artifacts",
    "test_hw_encoder_state", "test_streamer_reliability", "test_volume_cache",
})


@pytest.fixture(autouse=True)
def _vaapi_ready_for_fallback_tests(request, monkeypatch):
    if Path(str(request.node.path)).stem not in _VAAPI_READY_MODULES:
        return
    import hw_port

    def available(self):
        self.node = "/dev/dri/renderD128"
        return True, f"render node {self.node}"

    monkeypatch.setattr(hw_port.Vaapi, "available", available)


def _refusal(family, kind, address):
    """Return why a real socket call is forbidden in a hermetic test, else None (#699).

    Loopback (and the unspecified address, which means loopback for connect) stays open for
    fakes. Anything else leaves the machine; AF_UNIX paths to a display server or the session
    bus would touch the owner's desktop.
    """
    import ipaddress
    import socket
    if family == getattr(socket, "AF_UNIX", None):
        raw = address.decode("utf-8", "replace") if isinstance(address, bytes) else str(address)
        low = raw.replace("\0", "@").lower()
        if (".x11-unix" in low or "wayland-" in low
                or (low.startswith("/run/user/") and low.endswith("/bus"))):
            return f"display/desktop-bus socket {raw!r}"
        return None
    if family not in (socket.AF_INET, socket.AF_INET6):
        return None
    host = address[0] if isinstance(address, tuple) and address else None
    if not isinstance(host, str) or host in ("", "<broadcast>", "localhost"):
        return None
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return f"{kind} to unresolved host {host!r}"
    if ip.is_loopback or ip.is_unspecified:
        return None
    if kind == "UDP" and (ip.is_multicast or host == "255.255.255.255"):
        return None   # SSDP/mDNS discovery tests bind loopback-scoped multicast
    return f"{kind} to non-loopback address {host}"


@pytest.fixture(autouse=True)
def _hermetic_io(request, monkeypatch):
    """Hermetic guard: no real outbound network or display/desktop-bus socket (#699).

    Opt out per test or module with ``@pytest.mark.real_io`` (hardware or LAN checks, owner
    opt-in only); opting out never disables the guard for other tests.
    """
    if request.node.get_closest_marker("real_io"):
        return
    import socket
    real_connect = socket.socket.connect
    real_sendto = socket.socket.sendto

    def _check(sock, address):
        kind = "TCP" if sock.type & socket.SOCK_STREAM else "UDP"
        if sock.type & (socket.SOCK_STREAM | socket.SOCK_DGRAM):
            why = _refusal(sock.family, kind, address)
            if why:
                raise OSError(f"hermetic test guard (#699): refused {why}; "
                              "use a loopback fake or mark the test real_io")

    def guarded_connect(self, address):
        _check(self, address)
        return real_connect(self, address)

    def guarded_sendto(self, data, *args):
        _check(self, args[-1])
        return real_sendto(self, data, *args)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "sendto", guarded_sendto)


_TIER_SECONDS: dict = {}


def pytest_runtest_logreport(report):
    """Sum call-phase seconds per tier so slow tiers are visible (#699)."""
    if report.when != "call":
        return
    tier = next((k for k in ("e2e", "integration", "contract", "unit")
                 if k in report.keywords), "untiered")
    seconds, count = _TIER_SECONDS.get(tier, (0.0, 0))
    _TIER_SECONDS[tier] = (seconds + report.duration, count + 1)


def pytest_terminal_summary(terminalreporter):
    """Report-only time budget per tier; never fails the run (#699)."""
    if not _TIER_SECONDS:
        return
    terminalreporter.section("test time per tier (report only)")
    for tier, (seconds, count) in sorted(_TIER_SECONDS.items(), key=lambda kv: -kv[1][0]):
        terminalreporter.line(f"{tier:<12}{count:>6} tests{seconds:>9.1f}s")


# --- GTK-dependent tests skip, never fail, when PyGObject cannot load --------------------------
# A headless container or minimal image may lack a usable PyGObject. That is an environment gap,
# not a product defect, so those tests skip with a reason (as tests/test_update_verification.py
# always did). Strictness follows what is importable, not the CI flag: where PyGObject loads the
# suite stays strict so a broken GTK install still fails loudly, and a runner without GTK cannot
# silently claim GTK coverage (the regression gate asserts the import in its own step first).
try:
    import gi  # noqa: F401
except Exception:  # noqa: BLE001 - any import failure means "no usable PyGObject here"
    _GTK_IMPORTABLE = False
else:
    _GTK_IMPORTABLE = True
_STRICT_GTK = _GTK_IMPORTABLE
_GTK_SKIP_REASON = "requires a working PyGObject (gi); not available in this environment"


def _gtk_unusable(exc) -> bool:
    if not isinstance(exc, ImportError):
        return False
    return (getattr(exc, "name", "") or "").split(".")[0] in {"gi", "_gi"} or "'_gi'" in str(exc)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if (not _STRICT_GTK and report.failed and call.excinfo is not None
            and _gtk_unusable(call.excinfo.value)):
        report.outcome = "skipped"
        report.longrepr = (str(item.fspath), item.location[1] or 0, f"Skipped: {_GTK_SKIP_REASON}")


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    outcome = yield
    report = outcome.get_result()
    if _STRICT_GTK or not report.failed:
        return
    text = str(report.longrepr)
    if any(pattern in text for pattern in
           ("No module named 'gi'", "No module named '_gi'", "cannot import name '_gi'")):
        report.outcome = "skipped"
        report.longrepr = (str(getattr(collector, "path", collector.name)), 0, f"Skipped: {_GTK_SKIP_REASON}")


# Node starting on a loaded hosted Windows runner has passed 30 s for scripts that
# finish in milliseconds. A caller's timeout there only guards against a hang, and
# this stays inside pytest-timeout's 180 s.
_WINDOWS_NODE_TIMEOUT_FLOOR = 120


def _run_node_from_file(real_run, args, *a, **kw):
    """Windows Node stdin workaround; recognise bare and absolute executables."""
    import ntpath
    import subprocess as _sp

    is_node = (isinstance(args, (list, tuple)) and bool(args)
               and isinstance(args[0], (str, bytes, os.PathLike))
               and ntpath.basename(os.fsdecode(args[0])).casefold() in {"node", "node.exe"})
    if not is_node:
        return real_run(args, *a, **kw)
    if (kw.get("text") or kw.get("universal_newlines")) and "encoding" not in kw:
        kw["encoding"] = "utf-8"
    source = None
    if len(args) >= 2 and args[1] == "-" and kw.get("input") is not None:
        source = kw.pop("input")
    elif len(args) == 3 and args[1] == "-e":
        source = args[2]
    if source is None:
        return real_run(args, *a, **kw)
    if isinstance(source, bytes):
        source = source.decode("utf-8")
    if kw.get("timeout") is not None:
        kw["timeout"] = max(kw["timeout"], _WINDOWS_NODE_TIMEOUT_FLOOR)
    with tempfile.TemporaryDirectory() as directory:
        script = os.path.join(directory, "script.js")
        with open(script, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(source)
        if kw.get("input") is None:  # subprocess refuses both; an -e script may read its input
            kw["stdin"] = _sp.DEVNULL
        tail = args[2:] if args[1] == "-" else []
        return real_run([args[0], script, *tail], *a, **kw)


@pytest.fixture(autouse=True)
def _node_scripts_from_files_on_windows(monkeypatch):
    """Use file-backed Node programs on Windows, including shutil.which paths."""
    if sys.platform != "win32":
        return
    import subprocess as _sp

    real_run = _sp.run

    def run(args, *a, **kw):
        return _run_node_from_file(real_run, args, *a, **kw)

    monkeypatch.setattr(_sp, "run", run)


@pytest.fixture
def isolated_headless_runtime(monkeypatch):
    """Real workers and inline delivery, independent of preceding GTK/lifecycle tests."""
    import task_runtime

    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "_SHARED", runtime)
    try:
        yield runtime
    finally:
        assert runtime.shutdown(budget=10.0), runtime.last_shutdown_overdue


@pytest.fixture
def linux_receipt_metadata(monkeypatch):
    """Exercise synthetic Linux /proc receipts on hosts without POSIX chmod.

    Only applied_identity's fstat permission bits are simulated on Windows.
    File type, size, native I/O, receipt content, and all policy branches
    remain real. POSIX hosts use actual filesystem permission metadata.
    This is not a test or claim of native Windows ACL security.
    """
    import stat
    from types import SimpleNamespace

    import applied_identity

    mode = 0o600

    def set_mode(value):
        nonlocal mode
        mode = value

    if os.name == "nt":
        class LinuxReceiptOS:
            def __getattr__(self, name):
                return getattr(os, name)

            def fstat(self, fd):
                native = os.fstat(fd)
                return SimpleNamespace(st_mode=stat.S_IFMT(native.st_mode) | mode,
                                       st_size=native.st_size, st_uid=native.st_uid)

        monkeypatch.setattr(applied_identity, "os", LinuxReceiptOS())
    return set_mode


@pytest.fixture(autouse=True)
def _launcher_tip_never_outlives_its_test():
    """The launcher publishes the develop tip through os.environ (setup/explicit_launch.py).

    Whichever test drove it must not leak that into the next test on the same xdist worker;
    which tests share a worker depends on scheduling, so this is cleaned for every test (#7163).
    """
    key = "SMOOTHCAST_LATEST_DEVELOP_TIP"
    before = os.environ.get(key)
    yield
    if before is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = before
