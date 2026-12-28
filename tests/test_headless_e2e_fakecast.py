"""Headless daemon gate against fakecast: the cutover precondition (#2007, item 3 of GTK_RETIREMENT).

``src/sc_core_daemon.py`` runs as a bounded subprocess with ``gi`` blocked, an isolated
HOME/XDG tree and a ``FakeCastReceiver`` on loopback. Assertions go over the local API
socket and the authenticated portal. Scenarios the daemon can honour today are plain
tests. Scenarios that need the not-yet-built receiver owner are written in full and marked
``xfail(strict=True)``: the day the owner lands they XPASS, fail the run, and the marker
(with its reason) must be deleted, so readiness is never claimed by hand.

The daemon is told about the fake through ``SMOOTHCAST_RECEIVER`` (``Sandbox.service_env``);
today it ignores that variable. A GTK app is never launched: the "GTK probe" of scenario 7
is a second process with its own runtime dir but the same HOME, which is exactly what a GTK
app instance would be to the owner lock. Subprocesses live in this e2e file only.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "setup"))
sys.path.insert(0, str(ROOT))

import headless_e2e as e2e  # noqa: E402
import local_api_transport  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("headless_fakecast_journey")]

DAEMON = ROOT / "src" / "sc_core_daemon.py"
ALREADY_RUNNING = 3
# A first LOAD runs CONNECT, ffprobe, the HLS transcode, its verification and the cast
# helper subprocess: 9-44 s measured on a 4-core host at load 40-50 (``until`` returns early).
LOAD_WAIT = 60.0
# A transport command right after play waits (CastReceiverPort.LOAD_SETTLE_TIMEOUT, 60 s) for
# that LOAD to settle before it replies, so the client must outwait that hold (#3343).
TRANSPORT_WAIT = 75.0
# fakecast fetches a whole HLS stream at once, so a 0.2 s clip "plays" for ~0 s and the
# owner's status watcher (#3369) sees it finish before a test can pause, stop or SIGTERM
# it. Each segment is held this long, so an item plays (BUFFERING) for a real while, then
# finishes: measured BUFFERING held for the delay, load() still prompt, then FINISHED.
PLAY_PACE = 6.0
# SIGTERM mid-play runs the lifecycle exit: the receiver STOP (castctl's 12 s command
# timeout at worst), the portal's bounded 3 s server stop, then MPRIS/API/core (#3505).
SHUTDOWN_WAIT = 12.0 + 3.0 + 5.0
STEP_ERRORS = (AssertionError, OSError, http.client.HTTPException, KeyError, TypeError)
NS_CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
MPRIS_NAME = "org.mpris.MediaPlayer2.smoothcast"


def needs(slice_name: str):
    return pytest.mark.xfail(
        strict=True, raises=STEP_ERRORS,
        reason=f"needs #2007 slice {slice_name}")




def confirmed_target(client, timeout: float = 30.0) -> dict:
    """The room's cast target, once the host has published its first receiver state (#6132).

    The control socket answers before the first receiver poll finishes; until then the
    portal truthfully answers 409 NO_RECEIVER. Only that answer is retried, so any other
    refusal still fails at once.
    """
    seen = []

    def ask():
        status, target, _ = client.request("POST", "/api/uploads/target", {})
        seen.append(status)
        return target if status == 200 and target.get("target_id") else None

    target = until(ask, timeout, step=0.1)
    assert target, f"no cast target within {timeout}s; statuses {sorted(set(seen))}"
    return target


def action_when_started(client, action: str, timeout: float = 15.0, **fields) -> dict:
    """POST an action, retrying only the documented "still starting" 409 (cast.still_starting).

    The room refuses transport commands in words while the TV is still settling a LOAD, and
    tells the caller to try again. Any other refusal fails at once, so a real error is not hidden.
    """
    seen = []

    def ask():
        status, data, _ = client.request("POST", "/api/action", {"action": action, **fields})
        seen.append((status, data))
        if status == 409 and (data.get("code") == "cast.still_starting"
                              or "still starting" in str(data.get("error", ""))):
            return None
        return True

    until(ask, timeout, step=0.2)
    status, data = seen[-1]
    assert status in (200, 202), f"{action} returned {status}: {data} after {len(seen)} tries"
    return data


def test_action_when_started_retries_only_the_still_starting_refusal():
    class Scripted:
        def __init__(self, answers):
            self.answers = list(answers)

        def request(self, method, path, body):
            return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    starting = (409, {"ok": False, "error": "The TV or speaker is still starting this. Try again in a moment.",
                      "code": "cast.still_starting"}, b"")
    ok = (200, {"ok": True}, b"")
    assert action_when_started(Scripted([starting, starting, ok]), "volume", value=40) == {"ok": True}
    with pytest.raises(AssertionError, match="409"):
        action_when_started(Scripted([starting]), "volume", timeout=0.5, value=40)
    other = (409, {"ok": False, "error": "Receiver volume is unavailable"}, b"")
    with pytest.raises(AssertionError, match="unavailable"):
        action_when_started(Scripted([starting, other]), "volume", value=40)


def test_confirmed_target_waits_out_the_first_receiver_poll_and_only_that():
    class Slow:
        def __init__(self, answers):
            self.answers = list(answers)

        def request(self, method, path, body):
            return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    ready = (200, {"target_id": "abc"}, b"")
    refused = (409, {"error": "No reachable TV or speaker."}, b"")
    assert confirmed_target(Slow([refused, refused, ready]), timeout=5)["target_id"] == "abc"
    with pytest.raises(AssertionError, match="409"):
        confirmed_target(Slow([refused]), timeout=0.3)


def until(condition, timeout: float = 4.0, step: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(step)
    return condition()


class Service:
    """One daemon subprocess, its sandbox and its fake receiver; torn down by ``close``."""

    def __init__(self, extra_env: dict[str, str] | None = None, *, sandbox=None,
                 bare: bool = False) -> None:
        self.bare = bare  # True: no SMOOTHCAST_RECEIVER, so the daemon has no receiver owner
        self.sandbox = sandbox or e2e.Sandbox()
        self.receiver = FakeCastReceiver(port=0)
        # Several daemons transcode at once here; give the fake's HLS client a real
        # player's patience, not the 2 s unit-test default (a timeout read as "network").
        self.receiver.fetch_timeout = 10.0
        self.receiver.slow_segments(PLAY_PACE)
        self.receiver.start()
        self.extra_env = extra_env or {}
        self.media = [e2e.tiny_wav(self.sandbox.media / f"clip{i}.wav", 0.2 + i / 10)
                      for i in range(3)]
        self.proc: subprocess.Popen | None = None
        self.client = e2e.PortalClient(self.sandbox.portal_port)

    @property
    def socket(self) -> Path:
        return self.sandbox.socket_path

    def spawn(self) -> subprocess.Popen:
        sandbox = self.sandbox
        err = sandbox.root / f"daemon{time.monotonic_ns()}.err"
        env = {**sandbox.service_env(self.receiver.port), **self.extra_env}
        if self.bare:
            env.pop("SMOOTHCAST_RECEIVER", None)
        self.proc = subprocess.Popen(
            [sys.executable, str(DAEMON)], cwd=sandbox.root,
            env=env,
            stdout=subprocess.DEVNULL, stderr=err.open("wb"), start_new_session=True)
        self.proc.err_path = err  # type: ignore[attr-defined]
        return self.proc

    def ready(self, timeout: float = 30.0) -> bool:
        return bool(self.proc) and e2e.wait_for_socket(self.sandbox, self.proc, timeout)

    def api(self, command: str, args: dict | None = None, *,
            timeout: float = local_api_transport.READ_TIMEOUT) -> dict:
        return local_api_transport.request(self.socket, command, args or {}, timeout=timeout)

    def status(self) -> dict:
        reply = self.api("status")
        assert reply["ok"] is True, reply
        return reply["result"]

    def play(self, media: Path) -> dict:
        reply = self.api("play", {"media": str(media)})
        assert reply["ok"] is True, reply
        return reply["result"]

    def calls(self, kind: str) -> list[dict]:
        return [data for _, data in list(self.receiver.calls) if data.get("type") == kind]

    def stderr(self) -> str:
        path = getattr(self.proc, "err_path", None)
        return Path(path).read_text("utf-8", "replace")[-1500:] if path else ""

    def request_exit(self, signum: int) -> None:
        """Use the production graceful-stop contract on each platform."""
        assert self.proc is not None and self.proc.poll() is None
        if sys.platform == "win32":
            # Windows os.kill(pid, SIGTERM/SIGINT) is a hard process kill,
            # not delivery to the daemon's Python signal handlers.
            import daemon_service
            daemon_service.request_stop(
                self.proc.pid, path=self.socket.with_name(daemon_service.STOP_REQUEST_NAME))
        else:
            os.kill(self.proc.pid, signum)

    def failure(self) -> str:
        assert self.proc is not None
        return e2e.describe_failure(self.sandbox, self.proc, self.receiver)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            e2e.stop_process(self.proc)

    def close(self) -> None:
        self.stop()
        self.receiver.stop()
        self.sandbox.close()


def _own(root: Path, name: str):
    """(process, argv) of sandbox encoder processes on Linux, macOS and Windows."""
    marker = os.path.normcase(str(root))
    for process in psutil.process_iter(["cmdline"]):
        try:
            argv = process.info["cmdline"] or []
            if (argv and Path(argv[0]).name.casefold().removesuffix(".exe") == name.casefold()
                    and any(marker in os.path.normcase(arg) for arg in argv)):
                yield process, argv
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def own_processes(root: Path, name: str) -> list[str]:
    return [" ".join(argv) for _process, argv in _own(root, name)]


def process_facts(process: psutil.Process) -> str:
    """Who a leftover is: a shim's child, an orphan and a slow exit look different here."""
    def fact(read):
        try:
            return read()
        except (psutil.Error, OSError):
            return "?"

    parent = fact(process.parent)
    owner = "gone" if parent is None else parent if parent == "?" else f"{parent.pid} {fact(parent.name)}"
    return (f"pid={process.pid} parent=[{owner}] status={fact(process.status)} "
            f"age={fact(lambda: round(time.time() - process.create_time(), 1))}s exe={fact(process.exe)}")


# How long a daemon's ffmpeg children may outlive its stop. Slack covers slow process
# teardown on shared Windows runners; the failure message names what was still alive.
FFMPEG_EXIT_WAIT = 5.0


def assert_no_ffmpeg(root: Path, wait: float = FFMPEG_EXIT_WAIT) -> None:
    began = time.monotonic()
    if until(lambda: not own_processes(root, "ffmpeg"), wait):
        return
    alive = [f"{process_facts(process)} argv={' '.join(argv)[:300]}"
             for process, argv in _own(root, "ffmpeg")]
    raise AssertionError(f"ffmpeg leaked: waited {time.monotonic() - began:.1f}s of {wait}s; "
                         f"{len(alive)} still alive: {alive}")


@pytest.fixture(scope="module")
def fleet():
    """Daemons are slow to import, so start them together and share the wait."""
    names = {"main": {}, "term": {}, "idle": {}}
    services = {name: Service(extra, bare=name == "idle") for name, extra in names.items()}
    bus = start_private_bus(services)
    for service in services.values():
        service.spawn()
    try:
        for name, service in services.items():
            assert service.ready(), f"{name} daemon did not come up:\n{service.stderr()}"
        yield services
    finally:
        for service in services.values():
            service.close()
        if bus is not None:
            bus.terminate()
            bus.wait(5)


def start_private_bus(services: dict) -> subprocess.Popen | None:
    """A private session bus for scenario 9 only; never the desktop bus."""
    services["mpris"] = Service()
    try:
        bus = subprocess.Popen(
            ["dbus-daemon", "--session", "--nofork", "--print-address=1",
             f"--address=unix:path={services['mpris'].sandbox.root}/bus"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return None
    address = (bus.stdout.readline() or "").strip()
    services["mpris"].extra_env = {"DBUS_SESSION_BUS_ADDRESS": address}
    return bus


@pytest.fixture
def main(fleet):
    return fleet["main"]


@pytest.fixture
def auto_advance_service():
    """Start with an empty queue and a receiver untouched by transport scenarios."""
    service = Service()
    try:
        service.spawn()
        assert service.ready(), service.stderr()
        yield service
    finally:
        service.close()


@pytest.fixture
def refused_load_service():
    """Use a short confirmation window for the deliberate fake receiver refusal."""
    service = Service(extra_env={"SMOOTHCAST_TEST_RECEIVER_CONFIRM_TIMEOUT": "2"})
    try:
        service.spawn()
        assert service.ready(), service.stderr()
        yield service
    finally:
        service.close()


# -- 1: refusal before an owner is attached ------------------------------------------------

def test_scenario1_gi_is_blocked_and_commands_refuse_without_an_owner(fleet):
    """The ``idle`` daemon is started without SMOOTHCAST_RECEIVER: since #3190 a daemon told
    about a receiver attaches it, so refusal is only owed while none is attached."""
    main = running(fleet["idle"])
    blocked = subprocess.run([sys.executable, "-c", "import gi"], env=main.sandbox.env(),
                             capture_output=True, text=True, timeout=10)
    assert blocked.returncode != 0 and "gi is blocked" in blocked.stderr
    assert str(main.socket).startswith(str(main.sandbox.root))  # never the real runtime dir
    for command, args in (("play", {"media": str(main.media[0])}), ("pause", {}), ("resume", {}),
                          ("stop", {}), ("seek", {"position": 1.0}), ("volume", {"level": 0.5})):
        reply = main.api(command, args)
        assert reply["ok"] is True and reply["result"]["accepted"] is False, (command, reply)
        assert reply["result"]["reason"] == "no_receiver_owner", (command, reply)
    assert main.status()["room"]["playback"]["owner"] is None
    assert not main.receiver.calls, "a refused command must not reach the receiver"


# -- 2/3/5/6: the receiver owner -------------------------------------------------------

def test_scenario2_select_queue_play_reaches_the_fake_and_media_is_fetched(main):
    main.api("queue.add", {"media": str(main.media[0])})
    assert main.play(main.media[0])["accepted"] is True
    assert until(lambda: main.calls("LOAD"), LOAD_WAIT), main.failure()
    assert main.calls("CONNECT") and main.calls("LAUNCH")
    assert until(lambda: main.receiver.media_fetch_results or main.receiver.media_fetch_errors, LOAD_WAIT), main.failure()
    assert not main.receiver.media_fetch_errors, main.failure()
    assert any(r.bytes_received > 0 for r in main.receiver.media_fetch_results), main.failure()
    assert main.status()["room"]["playback"]["owner"] == "core"


def _transport_failure(main, wire, before):
    """Failure-only evidence from the hermetic receiver, not a transport retry."""
    status = main.receiver._media_status()
    facts = {key: status.get(key) for key in ("playerState", "mediaSessionId", "currentTime")}
    traffic = [(payload.get("type"), payload.get("requestId"), payload.get("mediaSessionId"))
               for _, payload in list(main.receiver.calls)[-40:]]
    return (f"expected {wire}, before={before}, observed={len(main.calls(wire))}; "
            f"fake status={facts}; recent wire={traffic}\n{main.failure()[-12000:]}")


def test_transport_failure_evidence_is_bounded():
    from types import SimpleNamespace

    receiver = SimpleNamespace(
        _media_status=lambda: {"playerState": "PAUSED", "mediaSessionId": 7,
                               "currentTime": 1.0, "media": {"contentId": "not-in-summary"}},
        calls=[("media", {"type": "PLAY", "requestId": i, "mediaSessionId": 7})
               for i in range(100)])
    service = SimpleNamespace(receiver=receiver, calls=lambda _: receiver.calls,
                              failure=lambda: "prefix-to-truncate" + "x" * 13000)
    detail = _transport_failure(service, "PLAY", 99)
    assert "expected PLAY, before=99, observed=100" in detail
    assert "'playerState': 'PAUSED'" in detail
    assert "('PLAY', 99, 7)" in detail and "('PLAY', 0, 7)" not in detail
    assert "not-in-summary" not in detail and "prefix-to-truncate" not in detail
    assert len(detail) < 14000


def test_scenario3_pause_resume_seek_volume_reach_the_fake(main):
    # A clip that ends before the receiver confirms playback is correctly refused as unconfirmed
    # (#7951), leaving nothing to pause. Transport needs media that outlives confirmation.
    long_clip = e2e.tiny_wav(main.sandbox.media / "scenario3-long.wav", 120.0)
    assert main.play(long_clip)["accepted"] is True
    for command, args, wire in (("pause", {}, "PAUSE"), ("resume", {}, "PLAY"),
                                ("seek", {"position": 0.1}, "SEEK"),
                                ("volume", {"level": 0.25}, "SET_VOLUME")):
        before = len(main.calls(wire))
        reply = main.api(command, args, timeout=TRANSPORT_WAIT)
        assert reply["ok"] and reply["result"]["accepted"] is True, (
            command, reply, _transport_failure(main, wire, before))
        assert until(lambda: len(main.calls(wire)) > before), _transport_failure(main, wire, before)
    # The receiver, not the daemon's cache, has to hold what was asked for.
    assert until(lambda: main.receiver._volume == pytest.approx(0.25)), main.receiver._volume


class PacedPortalStatus:
    """Poll actual status without treating rate limiting as a playback failure."""

    def __init__(self, client, *, clock=time.monotonic):
        self.client, self.clock = client, clock
        self.next_at = 0.0

    def __call__(self):
        if self.clock() < self.next_at:
            return {}
        status, data, headers = self.client.request("GET", "/api/status")
        self.next_at = self.clock() + 0.5
        if status == 429:
            assert data.get("code") == "room.rate_limited", data
            delay = int(headers["Retry-After"])
            assert delay >= 1, headers
            self.next_at = self.clock() + delay
            return {}
        assert status == 200, f"status returned {status}: {data}"
        return data["state"]


def test_paced_portal_status_respects_rate_limit_and_propagates_real_failures():
    now = [10.0]
    requests = []
    replies = iter([
        (200, {"state": {"volume": 40}}, {}),
        (429, {"code": "room.rate_limited"}, {"Retry-After": "2"}),
        (200, {"state": {"muted": True}}, {}),
        (503, {"error": "unavailable"}, {}),
    ])

    class Client:
        def request(self, method, path):
            requests.append((method, path))
            return next(replies)

    status = PacedPortalStatus(Client(), clock=lambda: now[0])
    assert status() == {"volume": 40}
    now[0] = 10.49
    assert status() == {} and len(requests) == 1
    now[0] = 10.5
    assert status() == {} and len(requests) == 2
    now[0] = 12.49
    assert status() == {} and len(requests) == 2
    now[0] = 12.5
    assert status() == {"muted": True}
    now[0] = 13.0
    with pytest.raises(AssertionError, match="503"):
        status()
    assert requests == [("GET", "/api/status")] * 4


def test_web_volume_and_mute_reach_the_fake_and_are_published_acknowledged(auto_advance_service):
    """#3764: the room page's volume slider and mute button work with no GTK window.
    A private daemon: the shared one may still be settling another scenario's LOAD."""
    main = auto_advance_service
    assert main.play(playable_clip(main))["accepted"] is True
    assert until(lambda: main.calls("LOAD"), LOAD_WAIT)
    client = main.client
    client.login()
    status = PacedPortalStatus(client)
    assert until(lambda: status().get("state") in ("PLAYING", "BUFFERING"), LOAD_WAIT)
    action_when_started(client, "volume", value=40)
    assert until(lambda: main.receiver._volume == pytest.approx(0.4), TRANSPORT_WAIT)
    assert until(lambda: status().get("volume") == 40, TRANSPORT_WAIT)
    client.action("mute")  # toggle from a fresh receiver read
    assert until(lambda: main.receiver._muted is True, TRANSPORT_WAIT)
    assert until(lambda: status().get("muted") is True, TRANSPORT_WAIT)
    client.action("mute")
    assert until(lambda: main.receiver._muted is False, TRANSPORT_WAIT)
    assert until(lambda: status().get("muted") is False, TRANSPORT_WAIT)


def playable_clip(service) -> Path:
    """Media of several HLS segments, so the fake stays PLAYING after its first one.

    With a one-segment clip PLAYING is followed at once by FINISHED, and the daemon's
    LOAD confirmation (latest status only) can miss it: the LOAD then stays unsettled
    for its whole 40 s window. Short enough (under the 48 s HLS window) that the small
    seeks stay in-stream.
    """
    return e2e.tiny_wav(service.sandbox.media / "playable.wav", 45.0)


def _stream_facts(service) -> dict:
    """The daemon's stream as written to its sandbox: mode, offset and encoder progress."""
    cache = next(iter(service.sandbox.root.rglob("session.json")), None)
    if cache is None:
        return {"session": None}
    try:
        state = json.loads(cache.read_text())
    except (OSError, ValueError) as exc:
        return {"session": repr(exc)}
    progress = cache.with_name("progress.log")
    tail = progress.read_text(errors="replace")[-400:].split() if progress.exists() else []
    return {"mode": state.get("mode"), "offset": state.get("offset"),
            "progress": [line for line in tail if line.startswith(("out_time=", "progress="))][-2:],
            "playlists": sorted(path.name for path in cache.parent.glob("*.m3u8"))}


def scrub_timeout_report(service, value, before, room_before, facts_before, seen) -> str:
    """Everything a red scrub run needs: what moved, the stream facts and the daemon's own report (#6159)."""
    return (f"scrub to {value}: LOAD/SEEK before={before} now="
            f"{(len(service.calls('LOAD')), len(service.calls('SEEK')))}\n"
            f"room before={room_before}\nstream before={facts_before}\n"
            f"stream now={_stream_facts(service)}\nrecent status={seen}\n{service.failure()}")


def test_scrub_timeout_report_carries_the_daemon_failure_report_and_receiver_counts():
    class Stub:
        sandbox = None

        def calls(self, kind):
            return [{"type": kind}] * (2 if kind == "LOAD" else 0)

        def failure(self):
            return "DAEMON-LOG-TAIL and receiver calls"

    stub = Stub()
    stub.sandbox = type("S", (), {"root": Path("/nonexistent-sandbox")})()
    report = scrub_timeout_report(stub, 60.0, (1, 0), {"state": "PLAYING"}, {"mode": "transcode"}, [])
    assert "DAEMON-LOG-TAIL and receiver calls" in report
    assert "now=(2, 0)" in report and "scrub to 60.0" in report


def _upload_in_chunks(client, path: Path) -> None:
    """The browser's flow for a file larger than one PUT: create, ranged PUTs, complete."""
    data = path.read_bytes()
    status, made, _ = client.request("POST", "/api/uploads",
                                     {"name": path.name, "size": len(data), "queue": True})
    assert status == 201, (status, made)
    step = int(made["chunk_size"])
    for start in range(0, len(data), step):
        chunk = data[start:start + step]
        status, reply, _ = client.request(
            "PUT", f"/api/uploads/{made['id']}", chunk,
            headers={"Content-Range": f"bytes {start}-{start + len(chunk) - 1}/{len(data)}",
                     "Content-Type": "application/octet-stream"})
        assert status == 200, (status, reply, start)
    status, done, _ = client.request("POST", f"/api/uploads/{made['id']}/complete", {})
    assert status == 202, (status, done)


def test_guest_scrub_outside_the_retained_hls_window_restarts_there_and_plays(auto_advance_service):
    """#5545: a guest who scrubs to a part of the film the live HLS window no longer (or
    does not yet) hold gets the stream restarted at that point, playing — not a SEEK the
    receiver cannot satisfy. A scrub inside the window stays an in-place SEEK."""
    service = auto_advance_service
    clip = e2e.tiny_wav(service.sandbox.media / "long.wav", 90.0)
    guest = e2e.PortalClient(service.sandbox.portal_port)
    guest.login("Guest")
    _upload_in_chunks(guest, clip)
    assert until(lambda: len(guest.queue_ids()) == 1), "the guest upload never reached the queue"
    target = confirmed_target(guest)
    guest.action("queue_play", id=guest.queue_ids()[0], cast_target=target["target_id"])
    state = PacedPortalStatus(guest)
    assert until(lambda: service.calls("LOAD"), LOAD_WAIT), service.failure()
    seen = []

    def seekable():
        doc = state()
        if doc:
            seen.append({key: doc.get(key) for key in ("state", "starting", "position", "duration",
                                                       "can_seek", "last_error")})
        return doc.get("can_seek") and doc.get("duration", 0) > 80

    assert until(seekable, LOAD_WAIT), (seen[-3:], service.status()["room"]["playback"])

    def scrub(value, *, loads, seeks, settles=True, states=("PLAYING", "BUFFERING")):
        before = len(service.calls("LOAD")), len(service.calls("SEEK"))
        room_before, facts_before = service.status()["room"]["playback"], _stream_facts(service)
        guest.action("seek", value=value)
        assert until(lambda: (len(service.calls("LOAD")), len(service.calls("SEEK")))
                     == (before[0] + loads, before[1] + seeks), LOAD_WAIT), scrub_timeout_report(
            service, value, before, room_before, facts_before, seen[-2:])
        if not settles:
            return

        def settled():
            doc = state()  # one paced read: an empty reply means "ask again"
            if doc:
                seen.append({key: doc.get(key) for key in ("state", "starting", "position",
                                                           "duration", "can_seek", "last_error")})
            return (doc.get("state") in states and not doc.get("starting")
                    and abs(doc.get("position", -99.0) - value) < 20
                    # A restarted stream keeps the whole 90 s axis and names its origin.
                    and doc.get("source_start") == value
                    and doc.get("can_seek") and abs(doc.get("duration", 0) - 90.0) < 1)

        assert until(settled, LOAD_WAIT), (value, seen[-3:])

    def encoded() -> float:
        for line in _stream_facts(service).get("progress", []):
            # ffmpeg reports "out_time=N/A" until it has encoded its first frame.
            if line.startswith("out_time=") and line.count(":") == 2:
                hours, minutes, seconds = line.split("=", 1)[1].split(":")
                return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        return 0.0

    # The encoder runs at playback pace, so 60 s is far ahead of anything in the playlist.
    scrub(60.0, loads=1, seeks=0)   # ahead of the encoder: restart at 60 s and play
    guest.action("play_pause")
    assert until(lambda: state().get("state") == "PAUSED", TRANSPORT_WAIT), service.status()["room"]["playback"]
    # Scrubbed while paused, before this stream: restarts at 20 s and stays paused.
    scrub(20.0, loads=1, seeks=0, states=("PAUSED",))
    assert until(lambda: encoded() >= 12.0, LOAD_WAIT), _stream_facts(service)
    # Already encoded and retained: an instant in-place seek, no restart. (The fake fetches
    # its short stream once and then finishes, so only the wire command is asserted.)
    scrub(22.0, loads=0, seeks=1, settles=False)


def test_scenario5_finish_auto_advances_and_stop_releases_with_no_leaked_ffmpeg(auto_advance_service):
    service = auto_advance_service
    service.client.login()
    service.client.set_setting("autonext", True)  # opt in to "Play next film automatically"
    # The last item must outlive confirmation (an ended clip is rightly unconfirmed, #7951)
    # so STOP has live playback to release; item 1 stays short so it finishes and advances.
    e2e.tiny_wav(service.media[1], 20.0)
    # Item 1 must also outlive confirmation on a slow runner (a 0.2 s clip ends before the fake
    # receiver is observed playing, so its LOAD is refused unconfirmed); it still finishes soon.
    e2e.tiny_wav(service.media[0], 4.0)
    for path in service.media[:2]:
        service.client.upload(path)
    assert until(lambda: len(service.client.queue_ids()) == 2), "uploads never reached the queue"
    first, _second = service.client.queue_ids()
    queued = [entry["item"] for entry in service.status()["room"]["queue"]["items"]]
    assert len(queued) == 2, queued
    assert not service.calls("LOAD")
    # Match the browser's explicit device confirmation before an authenticated
    # first LOAD; this fixture is a real HTTP client, so it must carry the target.
    target = confirmed_target(service.client)
    receipt = service.client.action("queue_play", id=first, cast_target=target["target_id"])
    # A replay of item 1 could also send two LOADs. Require the core to report item 2 (#3238).
    # Retain a bounded transition history so a red run distinguishes a failed LOAD,
    # a missing finish and a rejected successor without changing the test deadline.
    transitions = []
    previous = None

    def advanced():
        nonlocal previous
        state = service.status()["room"]["playback"]
        loads = len(service.calls("LOAD"))
        observation = (state.get("owner"), state.get("status"), state.get("item"), loads)
        if observation != previous:
            previous = observation
            if len(transitions) < 32:
                transitions.append(observation)
        return state["item"] == queued[1] and loads >= 2

    assert until(advanced, 2 * LOAD_WAIT + PLAY_PACE), (
        f"finish did not advance to item 2; queue={queued!r}; "
        f"initial action={receipt!r}; transitions (owner, status, item, LOADs)={transitions!r}; "
        f"last={previous!r}\n{service.failure()}"
    )
    assert service.client.state()["active"] is True
    assert service.api("stop", timeout=TRANSPORT_WAIT)["result"]["accepted"] is True
    playback = service.status()["room"]["playback"]
    assert playback["owner"] is None and playback["status"] == "idle"
    assert_no_ffmpeg(service.sandbox.root)


def test_scenario6_refused_load_and_receiver_drop_are_reported_not_silent(refused_load_service):
    # A previous scenario can exhaust the same-media recovery budget. This
    # journey injects its own first refusal and destroys its own receiver.
    main = refused_load_service
    portal = e2e.PortalClient(main.sandbox.portal_port)
    portal.login("Host")

    def portal_state():  # the portal rate-limits status reads: a 429 is "ask again later"
        try:
            return portal.state()
        except AssertionError:
            return {}

    main.receiver.error_command("LOAD", "fake refusal")
    # LOAD runs on the owner's worker (#3343): play is accepted, then the
    # shortened test-only receiver-confirmation window reports the refusal.
    assert main.play(main.media[0])["accepted"] is True

    def refusal():
        state = portal_state()
        return state if state.get("last_error") and not state["active"] else None

    reported = until(refusal, 10, 0.2)
    assert reported, "a refused LOAD was not reported in the portal status"
    assert main.status()["room"]["playback"]["owner"] is None, "ownership held for failed media"
    assert reported["cast_recovery"], "a refused LOAD offered no one-click recovery"
    main.receiver.command_errors.clear()
    offer = reported["cast_recovery"]  # the room page's one click (#3579)
    stale = portal.state()
    ack = portal.action("recover", client_id="e2e", command_id="e2e-recover-1",
                        expected_session_id=stale["session_id"], expected_revision=stale["revision"],
                        payload={"token": offer["token"]})
    assert ack["ok"], ack
    assert until(lambda: portal_state().get("active"), 20, 1.0), "recover did not replay the media"
    assert portal_state().get("cast_recovery") is None, "a spent offer stayed on the page"
    again = portal.state()
    status, _data, _ = portal.request("POST", "/api/action", {
        "action": "recover", "client_id": "e2e", "command_id": "e2e-recover-2",
        "expected_session_id": again["session_id"], "expected_revision": again["revision"],
        "payload": {"token": offer["token"]}})
    assert status == 409, "a spent recovery token must not retry again"
    main.receiver.stop()  # the receiver disappears mid-play
    dropped = until(lambda: (lambda st: st if st.get("last_error") and not st["active"] else None)(
        portal_state() or {"active": True}), 30, 1.0)
    assert dropped, "receiver drop left the room claiming it was still playing"
    assert main.status()["room"]["playback"]["owner"] is None


def kill_own_encoders(root: Path, politely: bool = False) -> None:
    """Kill the sandbox's FFmpeg processes, on Linux, macOS and Windows; politely sends SIGTERM."""
    for process in psutil.process_iter(["cmdline"]):
        try:
            argv = process.info["cmdline"] or []
            if (argv and Path(argv[0]).name.casefold().removesuffix(".exe") == "ffmpeg"
                    and any(os.path.normcase(str(root)) in os.path.normcase(a)
                            for a in argv)):
                (process.terminate if politely else process.kill)()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def test_encoder_death_mid_play_is_reported_not_left_playing(auto_advance_service):
    """The source of a stream (a lost mesh peer included, #7954) ends as an encoder exit while
    the receiver stays up: the room must stop claiming playback and say why, never sit on
    'Playing' with a stalled stream."""
    service = auto_advance_service
    portal = e2e.PortalClient(service.sandbox.portal_port)
    portal.login("Host")

    def portal_state():
        try:
            return portal.state()
        except AssertionError:
            return {}

    # Long enough that the encoder is still running when it is killed, so the exit is a
    # death and not an ordinary finish.
    long_clip = e2e.tiny_wav(service.sandbox.media / "long.wav", 3600.0, rate=8000)
    assert service.play(long_clip)["accepted"] is True
    assert until(lambda: own_processes(service.sandbox.root, "ffmpeg"), LOAD_WAIT, 0.2), \
        f"no encoder started\nstatus={service.status()}\n{service.failure()}"
    assert until(lambda: portal_state().get("active"), LOAD_WAIT, 0.5)
    kill_own_encoders(service.sandbox.root)
    seen = []

    def settled():
        state = portal_state() or {"active": True}
        seen.append((state.get("active"), bool(state.get("last_error"))))
        return state if not state.get("active") else None

    final = until(settled, 90, 1.0)
    assert final, f"encoder death left the room claiming playback; last={seen[-3:]}\n{service.failure()}"
    assert final.get("last_error") or final.get("cast_recovery"), \
        "playback ended with no reason or recovery offer"


def test_encoder_death_after_playing_is_reported(auto_advance_service):
    """#8904: the death happens after the receiver confirmed PLAYING, not during the start."""
    service = auto_advance_service
    clip = e2e.tiny_wav(service.sandbox.media / "playing.wav", 600.0, rate=48000)
    assert service.play(clip)["accepted"] is True
    assert until(lambda: service.calls("LOAD"), LOAD_WAIT)
    portal = service.client
    portal.login()
    status = PacedPortalStatus(portal)
    assert until(lambda: (lambda doc: doc.get("state") == "PLAYING" and not doc.get("starting"))(status()),
                 LOAD_WAIT), service.failure()
    assert own_processes(service.sandbox.root, "ffmpeg"), "the encoder had already finished"
    kill_own_encoders(service.sandbox.root)
    assert until(lambda: status().get("last_error") == "The media converter stopped unexpectedly.",
                 TRANSPORT_WAIT), service.failure()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot ask FFmpeg to finish its playlist")
def test_an_encoder_ended_politely_mid_play_is_not_a_finished_item(auto_advance_service):
    """#8953: on SIGTERM FFmpeg closes the playlist, so the receiver plays out and reports FINISHED."""
    service = auto_advance_service
    service.receiver.follow_live = True   # play on to the end of the playlist, as a TV does
    clip = e2e.tiny_wav(service.sandbox.media / "polite.wav", 3600.0, rate=8000)
    assert service.play(clip)["accepted"] is True
    assert until(lambda: service.calls("LOAD"), LOAD_WAIT)
    portal = service.client
    portal.login()
    status = PacedPortalStatus(portal)
    assert until(lambda: (lambda doc: doc.get("state") == "PLAYING" and not doc.get("starting"))(status()),
                 LOAD_WAIT), service.failure()
    assert own_processes(service.sandbox.root, "ffmpeg"), "the encoder had already finished"
    kill_own_encoders(service.sandbox.root, politely=True)
    assert until(lambda: not own_processes(service.sandbox.root, "ffmpeg"), TRANSPORT_WAIT)
    assert until(lambda: status().get("last_error", "").startswith("Playback ended early"),
                 TRANSPORT_WAIT), service.failure()
    assert until(lambda: status().get("cast_recovery"), TRANSPORT_WAIT), "nothing offers the rest"


# -- 4: authenticated portal: runs today ---------------------------------------------------

def test_scenario4_portal_guest_join_queue_add_remove_and_cas_conflict(main):
    host = e2e.PortalClient(main.sandbox.portal_port)
    host.login("Host")
    for path in main.media[:2]:
        host.upload(path)
    guest = e2e.PortalClient(main.sandbox.portal_port)
    joined = guest.login("Guest")
    assert joined["ok"] is True and joined["csrf"] != host.csrf  # separate session
    ids = guest.queue_ids()
    assert len(ids) >= 2
    stale = guest.state()["queue_revision"]
    status, data, _ = guest.request("POST", "/api/action", {
        "action": "queue_remove", "id": ids[0], "queue_command_id": "e2e-stale",
        "queue_revision": stale + 99})
    assert status == 409 and data.get("conflict") is True, (status, data)
    assert guest.queue_ids() == ids, "a rejected CAS edit must not change the queue"
    guest.queue_edit("queue_remove", id=ids[0])
    assert guest.queue_ids() == ids[1:]
    assert host.queue_ids() == ids[1:]  # the host sees the guest's edit
    guest.upload(main.media[2])
    assert len(host.queue_ids()) == len(ids)
    # Bulk edit via the real authenticated daemon, not a desktop-shaped fake.
    before = guest.queue_ids()
    assert len(before) >= 2
    guest.queue_edit("queue_move", ids=[before[-1]], direction="earlier")
    moved = before[:-2] + [before[-1], before[-2]]
    assert host.queue_ids() == guest.queue_ids() == moved
    guest.queue_edit("queue_remove", ids=moved[-2:])
    assert host.queue_ids() == guest.queue_ids() == moved[:-2]


# -- 7: single owner -----------------------------------------------------------------------

def test_scenario7_second_daemon_gets_already_running(main):
    twin = subprocess.Popen(
        [sys.executable, str(DAEMON)], cwd=main.sandbox.root, env=main.sandbox.service_env(
            main.receiver.port), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        start_new_session=True)
    try:
        assert twin.wait(45) == ALREADY_RUNNING, twin.stderr.read()
    finally:
        if twin.poll() is None:
            os.killpg(twin.pid, signal.SIGKILL)
        twin.stderr.close()
    assert main.proc.poll() is None and main.status()["room"]["queue"] is not None


def test_scenario7_second_process_with_same_profile_yields_exactly_one_owner(main):
    """The stand-in for a GTK app: another runtime dir, same HOME/config, same fake receiver.

    The runtime-dir locks cannot see it, so the profile's ``owner.lock`` must: the rival
    comes up but attaches no receiver, and its play is refused (#3260)."""
    rival_box = e2e.Sandbox()
    profile = {"HOME": str(main.sandbox.home),
               "XDG_CONFIG_HOME": str(main.sandbox.root / "config"),
               "XDG_DATA_HOME": str(main.sandbox.root / "data")}
    if sys.platform == "win32":
        # Share the profile lock, not LOCALAPPDATA (the Windows IPC root).
        profile.update(USERPROFILE=str(main.sandbox.home),
                       APPDATA=str(main.sandbox.root / "config"))
    rival = Service(profile, sandbox=rival_box)
    rival.receiver.stop()
    rival.receiver = main.receiver
    try:
        rival.spawn()
        assert rival.ready(), rival.stderr()
        replies = [main.api("play", {"media": str(main.media[0])})["result"],
                   rival.api("play", {"media": str(main.media[1])})["result"]]
        assert sum(1 for r in replies if r["accepted"]) == 1, replies
        assert len({d.get("sessionId") for d in main.calls("LAUNCH")}) <= 1
    finally:
        rival.stop()
        rival.sandbox.close()


# -- 8: shutdown and restart ---------------------------------------------------------------

def test_scenario8_sigterm_while_idle_exits_cleanly_and_removes_the_socket(fleet):
    service = running(fleet["idle"])
    service.request_exit(signal.SIGTERM)
    assert service.proc.wait(10) == 0, service.stderr()
    assert not service.socket.exists()


def running(service) -> "Service":
    """Reuse the idle daemon (no extra concurrent daemon), restarting it if a test stopped it."""
    if service.proc is None or service.proc.poll() is not None:
        service.spawn()
        assert service.ready(), service.stderr()
    return service


def test_scenario8_sigint_exits_cleanly_removes_the_socket_and_leaves_no_children(fleet):
    service = running(fleet["idle"])
    service.request_exit(signal.SIGINT)
    assert service.proc.wait(10) == 0, service.stderr()
    assert not service.socket.exists()
    assert_no_ffmpeg(service.sandbox.root)


def test_scenario8_queue_is_restored_after_a_sigterm_restart(fleet):
    service = running(fleet["idle"])
    assert service.api("queue.add", {"media": str(service.media[0])})["result"]["accepted"] is True
    assert service.status()["room"]["queue"]["items"]
    service.request_exit(signal.SIGTERM)
    assert service.proc.wait(10) == 0, service.stderr()
    assert not service.socket.exists()
    service.spawn()
    assert service.ready(), service.stderr()
    items = service.status()["room"]["queue"]["items"]
    assert [Path(row["item"]).name for row in items] == [service.media[0].name]


def test_scenario8_sigterm_mid_play_stops_saves_state_and_restart_offers_checkpoint(fleet):
    term = fleet["term"]
    term.api("queue.add", {"media": str(term.media[1])})
    # The fixture's default clips are 0.2 s long. Let this one run long enough
    # that a slow fake receiver can fetch its first segment and still be playing.
    media = e2e.tiny_wav(term.sandbox.media / "sigterm-mid-play.wav", 30.0)
    assert term.play(media)["accepted"] is True
    assert until(lambda: term.calls("LOAD"), LOAD_WAIT), term.failure()

    def receiver_playing():
        status = term.receiver._media_status()
        return status if status.get("playerState") == "PLAYING" and status.get("currentTime", 0) > 0 else None

    assert until(receiver_playing, LOAD_WAIT), term.failure()
    deadline = time.monotonic() + SHUTDOWN_WAIT
    term.request_exit(signal.SIGTERM)
    assert term.proc.wait(max(0.0, deadline - time.monotonic())) == 0, term.failure()
    # The receiver records commands on its own worker, independently of daemon exit.
    remaining = max(0.0, deadline - time.monotonic())
    assert term.calls("STOP") or until(lambda: term.calls("STOP"), remaining), (
        "Receiver did not record STOP after SIGTERM\n" + term.failure()
    )
    checkpoints = list(term.sandbox.root.rglob("room-checkpoint.json"))
    assert checkpoints and json.loads(checkpoints[0].read_text("utf-8")), "no state saved"
    assert_no_ffmpeg(term.sandbox.root)
    term.spawn()
    assert term.ready(), term.stderr()
    assert term.status()["room"].get("checkpoint"), "restart did not offer the checkpoint"


def test_scenario8_update_restart_scope_none_does_not_interrupt_live_playback(auto_advance_service):
    # Own daemon: on a shared one, this play can supersede an earlier test's LOAD still in
    # flight, whose cleanup STOP then lands after the baseline and reads as the restart's (#9922).
    main = auto_advance_service
    import restart_scope
    assert main.play(main.media[0])["accepted"] is True
    assert until(lambda: main.calls("LOAD"), LOAD_WAIT), main.failure()
    stops = len(main.calls("STOP"))
    reply = main.api("restart", {"scope": restart_scope.SCOPE_NONE})
    assert reply["ok"] and reply["result"]["accepted"] is True, reply
    assert main.proc.poll() is None
    assert len(main.calls("STOP")) == stops
    assert main.status()["room"]["playback"]["status"] in ("playing", "buffering")


def test_update_restart_never_interrupts_live_playback_or_hides_the_queue(auto_advance_service):
    """Ring 2 guard (#7903): whatever an update does with a core restart while a cast is live,
    the stream must not be stopped, the daemon must stay up, and the queued row stays visible."""
    import restart_scope
    main = auto_advance_service  # no earlier cast to supersede: any STOP is the restart's (#9922)
    assert main.play(main.media[0])["accepted"] is True
    assert until(lambda: main.calls("LOAD"), LOAD_WAIT), main.failure()  # the TV has our stream
    assert main.api("queue.add", {"media": str(main.media[1])})["ok"]
    stops = len(main.calls("STOP"))
    before = list(main.status()["room"]["queue"])
    assert before, "queued item is not visible to the room straight after the cast"
    main.api("restart", {"scope": restart_scope.SCOPE_CORE})  # refusal or acceptance are both fine
    assert main.proc.poll() is None, main.failure()
    assert len(main.calls("STOP")) == stops, "a core restart stopped the live stream"
    room = main.status()["room"]
    assert room["playback"]["status"] in ("playing", "buffering")
    assert list(room["queue"]) == before


# -- 9: MPRIS ------------------------------------------------------------------------------

def test_scenario9_mpris_controls_playback_on_the_private_bus(fleet):
    """Wired since 73898eea (``headless_portal.start_mpris``). The daemon runs on this
    interpreter, so it can publish only where the declared Linux dependency dbus-fast is
    installed (CI's ``.[dev]`` lanes); elsewhere the daemon logs one line and runs on."""
    pytest.importorskip("dbus_fast", reason="dbus-fast (declared Linux dependency) is not "
                        "installed for this interpreter; MPRIS gate step UNVERIFIED here")
    service = fleet["mpris"]
    address = service.extra_env.get("DBUS_SESSION_BUS_ADDRESS", "")
    assert address.startswith("unix:") and str(service.sandbox.root) in address  # never the desktop bus
    names = until(lambda: MPRIS_NAME in subprocess.run(
        ["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.DBus",
         "/org/freedesktop/DBus", "org.freedesktop.DBus.ListNames"],
        env={**service.sandbox.env(), "DBUS_SESSION_BUS_ADDRESS": address},
        capture_output=True, text=True, timeout=10).stdout, 5)
    assert names, "daemon never claimed the MPRIS name"

    player = "org.mpris.MediaPlayer2.Player"

    def request(method, *args):
        result = subprocess.run(
            ["dbus-send", f"--bus={address}", "--print-reply", f"--dest={MPRIS_NAME}",
             "/org/mpris/MediaPlayer2", method, *args],
            env=service.sandbox.env(), capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr
        return result.stdout

    def property_value(name):
        return request("org.freedesktop.DBus.Properties.Get", f"string:{player}", f"string:{name}")

    def command(method, wire, *args):
        before = len(service.calls(wire))
        request(f"{player}.{method}", *args)
        if not until(lambda: len(service.calls(wire)) > before, TRANSPORT_WAIT):
            try:
                bus_status = property_value("PlaybackStatus").strip()
            except (AssertionError, OSError, subprocess.SubprocessError) as exc:
                bus_status = f"unavailable ({type(exc).__name__})"
            pytest.fail(f"MPRIS {method}: no receiver {wire}; bus state: {bus_status}\n"
                        + service.failure())

    service.receiver.slow_segments(30)
    assert service.play(playable_clip(service))["accepted"] is True
    assert until(lambda: service.calls("LOAD"), LOAD_WAIT), "fake never received LOAD"
    assert until(lambda: "boolean true" in property_value("CanSeek"), LOAD_WAIT), "loaded track cannot seek"
    command("Pause", "PAUSE")
    assert until(lambda: '"Paused"' in property_value("PlaybackStatus"))
    # MPRIS Seek is relative: the offset is added to where the paused track stands.
    paused_at = int(re.search(r"int64 (\d+)", property_value("Position"))[1]) / 1_000_000
    command("Seek", "SEEK", "int64:100000")
    assert service.calls("SEEK")[-1]["currentTime"] == pytest.approx(paused_at + 0.1, abs=1e-5)
    metadata = property_value("Metadata")
    track = re.search(r'object path "(/org/mpris/MediaPlayer2/Track/[^\"]+)"', metadata)
    assert track is not None, metadata
    command("SetPosition", "SEEK", f"objpath:{track[1]}", "int64:50000")
    assert service.calls("SEEK")[-1]["currentTime"] == pytest.approx(0.05)
    request(f"{player}.OpenUri", "string:file:///unused")
    command("Play", "PLAY")
    command("Stop", "STOP")
    assert until(lambda: '"Stopped"' in property_value("PlaybackStatus"))
    assert "boolean false" in property_value("CanSeek")



def test_failure_report_names_daemon_state_and_live_sandbox_processes(tmp_path):
    """A red run says whether the daemon and its HLS server were still alive (#7480)."""
    class Done:
        err_path = None

        def poll(self):
            return 3

    class Box:
        root = tmp_path

    report = e2e.describe_failure(Box(), Done(), None)
    assert "--- daemon ---\nexited with 3" in report
    assert "sandbox processes:\n(none)" in report
    assert e2e.live_processes(tmp_path) == []


def test_leftover_ffmpeg_report_names_pid_parent_age_and_executable(tmp_path):
    fake = tmp_path / "ffmpeg"
    code = "import sys; sys.stdin.read()"
    # The running interpreter image, not sys.executable: a macOS framework python is a
    # launcher that re-execs and overwrites argv[0], so the stand-in loses its name.
    child = subprocess.Popen([str(fake), "-c", code, str(tmp_path)],
                             executable=psutil.Process().exe(), stdin=subprocess.PIPE)
    try:
        assert until(lambda: own_processes(tmp_path, "ffmpeg")), (
            f"stand-in never appeared: status={child.poll()} "
            f"cmdline={psutil.Process(child.pid).cmdline()}")
        with pytest.raises(AssertionError) as red:
            assert_no_ffmpeg(tmp_path, wait=0.0)
        for fact in (f"pid={child.pid} ", f"parent=[{os.getpid()} ", "age=", "exe=", "argv="):
            assert fact in str(red.value)
    finally:
        child.communicate(timeout=30)
