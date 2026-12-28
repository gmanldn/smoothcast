"""An update restart waits for people who are watching without a cast (#5600).

The installed daemon is one process. When it restarts for an update, every open media
stream is cut: a guest playing in the browser, a room screen, a mesh peer playing or
copying a file from this node. The idle gate knew about casts, uploads, link downloads
and inbound mesh copies, but not about these, so it restarted under them.

Everything here is loopback or in-process. No GUI, receiver or update service is used.
"""
from __future__ import annotations

from http.client import HTTPConnection
import hashlib
import io
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import headless_owner  # noqa: E402
import media_activity  # noqa: E402
import mesh_files  # noqa: E402
import network_recovery  # noqa: E402
import portal_media  # noqa: E402
import portal_screens  # noqa: E402
import portal_update_runner  # noqa: E402
import update_admission  # noqa: E402

MIB = 1024 * 1024


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def activity(monkeypatch):
    """A private tracker on a hand-driven clock, so nothing leaks between tests."""
    clock = Clock()
    tracker = media_activity.StreamActivity(clock)
    tracker.clock = clock
    monkeypatch.setattr(media_activity, "shared", tracker)
    return tracker


# -- the tracker ----------------------------------------------------------------------


def test_a_delivery_is_busy_while_it_runs_and_a_small_one_leaves_nothing_behind(activity):
    assert activity.busy() is False
    with activity.serving() as sent:
        assert activity.busy() is True
        sent.add(media_activity.LINGER_MIN_BYTES - 1)
    assert activity.busy() is False


def test_a_real_stream_lingers_for_the_gap_between_a_players_requests_then_expires(activity):
    with activity.serving() as sent:
        sent.add(media_activity.LINGER_MIN_BYTES)
    assert activity.busy() is True
    activity.clock.now += media_activity.LINGER_SECONDS - 0.01
    assert activity.busy() is True
    activity.clock.now += 0.02
    assert activity.busy() is False


def test_a_later_small_read_neither_extends_nor_shortens_the_linger(activity):
    with activity.serving() as sent:
        sent.add(4 * MIB)
    activity.clock.now += 20
    with activity.serving() as sent:
        sent.add(10)
    activity.clock.now += media_activity.LINGER_SECONDS - 20 - 0.01
    assert activity.busy() is True
    activity.clock.now += 0.02
    assert activity.busy() is False


def test_periodic_small_reads_never_hold_an_update_off(activity):
    for _ in range(500):  # a peer probing headers and thumbnails every second, for ever
        with activity.serving() as sent:
            sent.add(64 * 1024)
        assert activity.busy() is False
        activity.clock.now += 1.0


def test_a_delivery_that_raises_is_released(activity):
    with pytest.raises(RuntimeError):
        with activity.serving():
            raise RuntimeError("client vanished")
    assert activity.busy() is False


def test_overlapping_deliveries_are_counted_until_the_last_one_ends(activity):
    first, second = activity.serving(), activity.serving()
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    assert activity.busy() is True
    second.__exit__(None, None, None)
    assert activity.busy() is False


def test_negative_or_odd_byte_counts_cannot_fake_or_hide_a_stream(activity):
    with activity.serving() as sent:
        sent.add(-5 * MIB)
        sent.add(100)
    assert activity.busy() is False


def test_many_threads_leave_the_count_at_zero(activity):
    def stream():
        for _ in range(200):
            with activity.serving() as sent:
                sent.add(1)

    threads = [threading.Thread(target=stream) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert activity.busy() is False


def test_reset_forgets_only_the_linger(activity):
    with activity.serving() as sent:
        sent.add(2 * MIB)
    with activity.serving():
        activity.reset()
        assert activity.busy() is True  # a delivery in flight is never forgotten
    assert activity.busy() is False


# -- the real delivery functions --------------------------------------------------------


class Handler:
    """The slice of BaseHTTPRequestHandler the delivery functions use."""

    def __init__(self, *, range_header: str | None = None, on_write=None, fail_after: int | None = None):
        self.headers = {"Range": range_header} if range_header else {}
        self.written = 0
        self.statuses: list[int] = []
        self._on_write, self._fail_after = on_write, fail_after
        self.wfile = SimpleNamespace(write=self._write)

    def _write(self, chunk: bytes) -> None:
        if self._fail_after is not None and self.written >= self._fail_after:
            raise BrokenPipeError("viewer closed the tab")
        if self._on_write is not None:
            self._on_write()
        self.written += len(chunk)

    def headers_out(self, status: int, _headers: dict) -> None:
        self.statuses.append(status)


@pytest.fixture
def film(tmp_path) -> Path:
    path = tmp_path / "film.mp4"
    path.write_bytes(os.urandom(3 * MIB))
    return path


def test_direct_play_is_busy_for_every_byte_and_then_lingers(activity, film):
    seen = []
    handler = Handler(on_write=lambda: seen.append(activity.busy()))
    portal_media.serve_direct(handler, film, "video/mp4", write_headers=handler.headers_out)
    assert handler.written == 3 * MIB and seen and all(seen)
    assert activity.busy() is True  # the player's next range request is moments away
    activity.clock.now += media_activity.LINGER_SECONDS + 0.01
    assert activity.busy() is False


def test_a_head_request_or_a_small_range_is_not_somebody_watching(activity, film):
    handler = Handler()
    portal_media.serve_direct(handler, film, "video/mp4", head=True, write_headers=handler.headers_out)
    assert handler.written == 0 and activity.busy() is False
    handler = Handler(range_header="bytes=0-65535")
    portal_media.serve_direct(handler, film, "video/mp4", write_headers=handler.headers_out)
    assert handler.statuses == [206] and handler.written == 65536 and activity.busy() is False


BLOCK = 256 * 1024  # what mesh playback reads at a time


def _read_blocks(film, clock, count: int, every: float, *, size: int = BLOCK, peer: str = "192.168.1.20"):
    """One viewer's ranged reads through the real delivery; the gate's answer after each."""
    answers = []
    for index in range(count):
        first = index * size % (2 * MIB)
        handler = Handler(range_header=f"bytes={first}-{first + size - 1}")
        handler.client_address = (peer, 40000 + index)  # a new connection for every block
        portal_media.serve_direct(handler, film, "video/mp4", mesh_generation=True,
                                  write_headers=handler.headers_out)
        assert handler.written == size
        answers.append(portal_update_runner.room_viewers_active(SimpleNamespace(screens=None)))
        clock.now += every
    return answers


# 6 Mbit/s, 480 kbit/s and 96 kbit/s: seconds between blocks, and blocks until it counts as watching.
@pytest.mark.parametrize("every, warm_up", [(0.35, 4), (4.5, 4), (22.0, 12)])
def test_a_mesh_player_holds_the_gate_between_its_small_reads(activity, film, every, warm_up):
    answers = _read_blocks(film, activity.clock, 40, every)
    assert all(answers[warm_up:]), answers
    activity.clock.now += media_activity.LINGER_SECONDS - every - 0.01  # since the last read
    assert activity.busy() is True
    activity.clock.now += 0.02
    assert activity.busy() is False  # it stopped or vanished: nothing else is needed


def test_slow_small_reads_never_hold_the_gate(activity, film):
    """A 64 KiB probe every ten seconds, for an hour."""
    assert not any(_read_blocks(film, activity.clock, 360, 10.0, size=64 * 1024))


def test_many_small_readers_are_not_added_up_into_one_viewer(activity, film):
    assert not any(any(_read_blocks(film, activity.clock, 3, 0.0, peer=f"192.168.1.{host}"))
                   for host in range(2, 40))


def test_the_viewers_remembered_are_bounded_and_forgotten(activity):
    for host in range(3 * media_activity.MAX_VIEWERS):
        with activity.serving(f"viewer-{host}") as sent:
            sent.add(1)
    assert len(activity._read) == media_activity.MAX_VIEWERS
    activity.reset()
    assert not activity._read


def test_an_unsatisfiable_range_leaves_nothing_behind(activity, film):
    handler = Handler(range_header="bytes=999999999-")
    portal_media.serve_direct(handler, film, "video/mp4", write_headers=handler.headers_out)
    assert handler.statuses == [416] and activity.busy() is False


def test_a_viewer_who_leaves_early_frees_the_gate_at_once(activity, film):
    handler = Handler(fail_after=128 * 1024)  # the tab closed after the first chunks
    portal_media.serve_direct(handler, film, "video/mp4", write_headers=handler.headers_out)
    assert handler.written < media_activity.LINGER_MIN_BYTES
    assert activity.busy() is False


def test_a_viewer_who_leaves_after_really_watching_still_lingers_briefly(activity, film):
    handler = Handler(fail_after=2 * MIB)  # a seek: the player drops this request and asks again
    portal_media.serve_direct(handler, film, "video/mp4", write_headers=handler.headers_out)
    assert activity.busy() is True


def test_a_missing_or_swapped_file_never_counts_as_a_stream(activity, tmp_path):
    with pytest.raises(portal_media.MediaError):
        portal_media.serve_direct(Handler(), tmp_path / "gone.mp4", "video/mp4",
                                  write_headers=lambda *_: None)
    assert activity.busy() is False


class Encoder:
    """Stands in for the FFmpeg child: a pipe that yields ``chunks`` then ends."""

    def __init__(self, chunks: list[bytes]) -> None:
        self.stdout = io.BytesIO(b"".join(chunks))
        self.killed = False

    def poll(self):
        return None if not self.killed else -9

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout=None) -> int:
        return 0


@pytest.fixture
def ffmpeg(monkeypatch):
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(portal_media.process_priority, "lower", lambda proc: None)
    monkeypatch.setattr(portal_media.process_priority, "launch_kwargs", lambda: {})


def test_a_converted_stream_is_busy_from_encoder_start_to_the_last_byte(activity, film, ffmpeg):
    seen = []
    handler = Handler(on_write=lambda: seen.append(activity.busy()))
    during_start = []

    def popen(*_args, **_kwargs):
        during_start.append(activity.busy())  # the encoder is already somebody's film
        return Encoder([os.urandom(2 * MIB)])

    portal_media.serve_transcode(handler, film, "video", 0.0, "video/mp4",
                                 write_headers=handler.headers_out, popen=popen)
    assert during_start == [True] and seen and all(seen)
    assert handler.written == 2 * MIB and activity.busy() is True


def test_a_conversion_that_produces_nothing_is_reported_and_leaves_nothing_behind(activity, film, ffmpeg):
    with pytest.raises(portal_media.MediaError) as failed:
        portal_media.serve_transcode(Handler(), film, "video", 0.0, "video/mp4",
                                     write_headers=lambda *_: None, popen=lambda *a, **k: Encoder([]))
    assert failed.value.status == 502 and activity.busy() is False


def test_a_refused_conversion_slot_is_a_real_503_and_not_a_stream(activity, film, ffmpeg):
    held = [portal_media.transcode_slot() for _ in range(portal_media.MAX_TRANSCODES)]
    for slot in held:
        slot.__enter__()
    try:
        with pytest.raises(portal_media.MediaError) as refused:
            portal_media.serve_transcode(Handler(), film, "video", 0.0, "video/mp4",
                                         write_headers=lambda *_: None,
                                         popen=lambda *a, **k: Encoder([b"x"]))
        assert refused.value.status == 503 and activity.busy() is False
    finally:
        for slot in held:
            slot.__exit__(None, None, None)


def test_a_head_probe_of_a_conversion_starts_no_encoder_and_no_stream(activity, film, ffmpeg):
    started = []
    portal_media.serve_transcode(Handler(), film, "video", 0.0, "video/mp4", head=True,
                                 write_headers=lambda *_: None,
                                 popen=lambda *a, **k: started.append(1))
    assert not started and activity.busy() is False


# -- room screens ---------------------------------------------------------------------


def _screen(registry, state: str, key: str = "k1"):
    screen = registry.register(key, "guest-" + key, "Kitchen tablet", ["mp4"])
    registry.report(screen.id, key, {"state": state, "position": 12.0, "item": "item-1"})
    return screen


@pytest.mark.parametrize("state", sorted(portal_update_runner.WATCHING_STATES))
def test_a_screen_that_is_loading_playing_paused_or_buffering_is_somebody_watching(activity, state):
    registry = portal_screens.ScreenRegistry()
    _screen(registry, state)
    assert portal_update_runner.room_viewers_active(SimpleNamespace(screens=registry)) is True


@pytest.mark.parametrize("state", ["idle", "ended", "error"])
def test_a_screen_with_nothing_on_it_does_not_hold_an_update(activity, state):
    registry = portal_screens.ScreenRegistry()
    _screen(registry, state)
    assert portal_update_runner.room_viewers_active(SimpleNamespace(screens=registry)) is False


def test_every_reportable_screen_state_is_classified():
    quiet = {"idle", "ended", "error"}
    assert portal_update_runner.WATCHING_STATES | quiet == portal_screens.STATES
    assert not portal_update_runner.WATCHING_STATES & quiet


def test_a_screen_that_walked_away_mid_film_expires_and_frees_the_gate(activity):
    clock = Clock()
    registry = portal_screens.ScreenRegistry(clock=clock)
    _screen(registry, "playing")
    server = SimpleNamespace(screens=registry)
    assert portal_update_runner.room_viewers_active(server) is True
    clock.now += portal_screens.SCREEN_TTL + 1
    assert portal_update_runner.room_viewers_active(server) is False


def test_one_watching_screen_among_idle_ones_is_enough(activity):
    registry = portal_screens.ScreenRegistry()
    _screen(registry, "idle", "k1")
    _screen(registry, "ended", "k2")
    assert portal_update_runner.room_viewers_active(SimpleNamespace(screens=registry)) is False
    _screen(registry, "paused", "k3")
    assert portal_update_runner.room_viewers_active(SimpleNamespace(screens=registry)) is True


@pytest.mark.parametrize("screens", [
    SimpleNamespace(snapshot=lambda: (_ for _ in ()).throw(RuntimeError("registry closed"))),
    SimpleNamespace(snapshot=lambda: ["not a row"]),
    SimpleNamespace(snapshot=lambda: None),
])
def test_unreadable_screen_evidence_is_treated_as_watching(activity, screens):
    assert portal_update_runner.room_viewers_active(SimpleNamespace(screens=screens)) is True


def test_a_tracker_that_cannot_answer_is_treated_as_watching(monkeypatch):
    real_tracker = media_activity.shared
    with monkeypatch.context() as patch:
        patch.setattr(media_activity, "shared", SimpleNamespace(busy=lambda: None))
        assert portal_update_runner.room_viewers_active(SimpleNamespace()) is True
        patch.setattr(media_activity, "shared", SimpleNamespace(busy=lambda: 1 / 0))
        assert portal_update_runner.room_viewers_active(SimpleNamespace()) is True
    assert media_activity.shared is real_tracker


@pytest.mark.parametrize("attrs", [
    {"link_jobs": SimpleNamespace(snapshot=lambda: (_ for _ in ()).throw(RuntimeError("journal closed")))},
    {"link_jobs": SimpleNamespace(snapshot=lambda: ["not a row"])},
    {"link_jobs": SimpleNamespace(snapshot=lambda: None)},
    {"uploads": SimpleNamespace(transfers_active=lambda: 1 / 0)},
    {"uploads": SimpleNamespace(transfers_active=lambda: False,
                                room_transfers=lambda: (_ for _ in ()).throw(OSError("gone")))},
])
def test_unreadable_transfer_evidence_is_treated_as_in_flight(activity, attrs):
    """Like viewer evidence, an unreadable job/upload registry must never read as idle."""
    assert portal_update_runner.room_transfers_active(SimpleNamespace(**attrs)) is True


def test_a_room_with_no_screens_and_no_streams_is_idle(activity):
    assert portal_update_runner.room_viewers_active(SimpleNamespace()) is False
    assert portal_update_runner.room_transfers_active(SimpleNamespace()) is False


# -- the daemon's own gate ------------------------------------------------------------


@pytest.fixture
def daemon(activity, monkeypatch, tmp_path):
    """``attach_daemon``'s real busy and quit closures over a real owner and screen registry."""
    monkeypatch.setattr(sys, "platform", "linux")
    made = {}

    def build(cfg, *, root, busy, quit_app, idle_only, page_open):
        made.update(busy=busy, quit=quit_app, idle_only=idle_only)
        return SimpleNamespace(snapshot=lambda: {"state": "available"}, check=lambda: {},
                               apply=lambda **_: {"ok": True})

    owner = headless_owner.HeadlessOwner()
    server = SimpleNamespace(screens=portal_screens.ScreenRegistry())
    stop = threading.Event()
    portal_update_runner.attach_daemon(SimpleNamespace(host=SimpleNamespace(cfg={}), server=server),
                                       owner, stop, {}, root=tmp_path / "installed", build=build)
    return SimpleNamespace(owner=owner, server=server, stop=stop, activity=activity, **made)


def _refused(daemon) -> bool:
    with pytest.raises(RuntimeError):
        daemon.quit()
    return not daemon.stop.is_set() and daemon.owner.update_busy() is False  # owner left open


def test_an_idle_daemon_may_restart(daemon):
    assert daemon.idle_only is True and daemon.busy() is False
    daemon.quit()
    assert daemon.stop.is_set()


def test_the_daemon_does_not_restart_under_a_browser_stream(daemon, film):
    during = []

    def watching():
        during.append((daemon.busy(), _refused(daemon),
                       update_admission.Admission().reserve(daemon.busy)))

    handler = Handler(on_write=watching)
    portal_media.serve_direct(handler, film, "video/mp4", write_headers=handler.headers_out)
    assert during and all(row == (True, True, False) for row in during)
    # Between two range requests the film is still on somebody's screen.
    assert daemon.busy() is True and _refused(daemon)
    daemon.activity.clock.now += media_activity.LINGER_SECONDS + 0.01
    assert daemon.busy() is False
    assert update_admission.Admission().reserve(daemon.busy) is True
    daemon.quit()
    assert daemon.stop.is_set()


def test_the_daemon_does_not_restart_under_a_converted_stream(daemon, film, ffmpeg):
    during = []
    handler = Handler(on_write=lambda: during.append((daemon.busy(), _refused(daemon))))
    portal_media.serve_transcode(handler, film, "video", 0.0, "video/mp4",
                                 write_headers=handler.headers_out,
                                 popen=lambda *a, **k: Encoder([os.urandom(MIB + 1)]))
    assert during and all(row == (True, True) for row in during)


def test_the_daemon_does_not_restart_under_a_watching_or_paused_screen(daemon):
    screen = _screen(daemon.server.screens, "playing")
    assert daemon.busy() is True and _refused(daemon)
    daemon.server.screens.report(screen.id, "k1", {"state": "paused", "position": 30.0, "item": "item-1"})
    assert daemon.busy() is True and _refused(daemon)
    assert update_admission.Admission().reserve(daemon.busy) is False
    daemon.server.screens.report(screen.id, "k1", {"state": "ended", "position": 60.0, "item": "item-1"})
    assert daemon.busy() is False
    daemon.quit()
    assert daemon.stop.is_set()


def test_a_stream_that_starts_after_the_check_still_stops_the_quit(daemon, film):
    assert daemon.busy() is False  # the updater looked: idle
    with daemon.activity.serving():  # a guest pressed play before the quit ran
        assert _refused(daemon)
    daemon.quit()
    assert daemon.stop.is_set()


def test_a_cast_still_holds_the_gate_exactly_as_before(daemon, monkeypatch):
    monkeypatch.setattr(daemon.owner, "update_busy", lambda: True)
    assert daemon.busy() is True
    with pytest.raises(RuntimeError):
        daemon.quit()
    assert not daemon.stop.is_set()


def test_an_address_change_restart_also_waits_for_a_viewer(daemon, film):
    monitor = SimpleNamespace(observe=lambda _address: "192.168.0.50")
    hosted = SimpleNamespace(server=daemon.server)
    daemon.server.server_address = ("192.168.0.20", 666)
    with daemon.activity.serving():
        assert network_recovery.recover_if_idle(monitor, hosted, daemon.owner, daemon.stop) is False
    assert not daemon.stop.is_set() and daemon.owner.update_busy() is False
    assert network_recovery.recover_if_idle(monitor, hosted, daemon.owner, daemon.stop) is True
    assert daemon.stop.is_set()


# -- a mesh peer reading a file from this node, over real HTTP -------------------------


DATA = os.urandom(24 * MIB)  # larger than loopback socket buffers: the server must wait for the reader


@pytest.fixture
def origin(tmp_path, activity):
    import library_folders as lf
    import library_index_v2 as li
    from test_room_conformance import RoomHarness

    library = tmp_path / "lib"
    library.mkdir()
    (library / "Film (2001).mkv").write_bytes(DATA)
    index = li.LibraryIndexer(tmp_path / "o.sqlite3", probe=lambda p: {})
    index.set_folders([lf.LibraryFolder("f_1", str(library), "Films", "video", True)])
    index.scan_all()
    key = index.snapshot_page(None)[0][0]["content_key"]
    harness = RoomHarness(count=1)
    harness.server.mesh_files = mesh_files.MeshFiles(index.resolve_path, lambda k: [], lambda o: None)
    yield harness, key
    harness.close()


def _until(condition, seconds: float = 10.0) -> bool:
    waited = threading.Event()
    for _ in range(int(seconds / 0.02)):
        if condition():
            return True
        waited.wait(0.02)
    return bool(condition())


def test_a_peer_reading_a_file_holds_the_gate_until_it_has_finished(origin, activity):
    harness, key = origin
    port = harness.server.server_address[1]
    assert portal_update_runner.room_transfers_active(harness.server) is False
    peer = HTTPConnection("127.0.0.1", port, timeout=20)
    peer.request("GET", f"/mesh/file/{key}", headers={"Host": f"127.0.0.1:{port}"})
    reply = peer.getresponse()
    head = reply.read(64 * 1024)  # the peer is mid-film: it reads at playback speed, not all at once
    assert reply.status == 200 and head == DATA[:64 * 1024]
    assert _until(lambda: portal_update_runner.room_transfers_active(harness.server))
    for _ in range(25):  # and it stays held for as long as the peer keeps the stream open
        assert portal_update_runner.room_transfers_active(harness.server) is True
    rest = reply.read()
    peer.close()
    assert hashlib.sha256(head + rest).hexdigest() == hashlib.sha256(DATA).hexdigest()
    assert _until(lambda: activity._active == 0)
    assert portal_update_runner.room_transfers_active(harness.server) is True  # lingers
    activity.clock.now += media_activity.LINGER_SECONDS + 0.01
    assert portal_update_runner.room_transfers_active(harness.server) is False


def test_a_peer_that_drops_the_connection_mid_file_does_not_hold_the_gate_for_ever(origin, activity):
    harness, key = origin
    port = harness.server.server_address[1]
    peer = HTTPConnection("127.0.0.1", port, timeout=20)
    peer.request("GET", f"/mesh/file/{key}", headers={"Host": f"127.0.0.1:{port}"})
    reply = peer.getresponse()
    reply.read(64 * 1024)
    assert _until(lambda: portal_update_runner.room_transfers_active(harness.server))
    peer.sock.close()  # the peer node vanished
    peer.close()
    assert _until(lambda: activity._active == 0, 20)
    activity.clock.now += media_activity.LINGER_SECONDS + 0.01
    assert portal_update_runner.room_transfers_active(harness.server) is False


def test_a_peers_header_probes_and_small_ranges_do_not_hold_the_gate(origin, activity):
    harness, key = origin
    port = harness.server.server_address[1]
    for headers, method in (({}, "HEAD"), ({"Range": "bytes=0-4095"}, "GET"), ({"Range": "bytes=-4096"}, "GET")):
        peer = HTTPConnection("127.0.0.1", port, timeout=10)
        peer.request(method, f"/mesh/file/{key}", headers={"Host": f"127.0.0.1:{port}", **headers})
        reply = peer.getresponse()
        reply.read()
        peer.close()
        assert reply.status in (200, 206)
        assert _until(lambda: activity._active == 0)
        assert portal_update_runner.room_transfers_active(harness.server) is False


@pytest.fixture
def relay(origin):
    """A second room that has no copy of the film and relays it from the first."""
    from test_room_conformance import RoomHarness

    home, key = origin
    port = home.server.server_address[1]
    proxy = RoomHarness(count=1)
    proxy.server.mesh_files = mesh_files.MeshFiles(
        lambda k: None, lambda k: ["home"], lambda o: f"http://127.0.0.1:{port}/")
    yield proxy, key
    proxy.close()


def _open(port: int, path: str, *, method: str = "GET", headers: dict | None = None):
    peer = HTTPConnection("127.0.0.1", port, timeout=20)
    peer.request(method, path, headers={"Host": f"127.0.0.1:{port}", **(headers or {})})
    return peer, peer.getresponse()


def test_a_relayed_film_holds_the_gate_on_the_relaying_node_until_it_is_delivered(relay, activity):
    proxy, key = relay
    peer, reply = _open(proxy.server.server_address[1], f"/mesh/file/{key}")
    head = reply.read(64 * 1024)
    assert reply.status == 200 and head == DATA[:64 * 1024]
    for _ in range(25):
        assert portal_update_runner.room_transfers_active(proxy.server) is True
    rest = reply.read()
    peer.close()
    assert hashlib.sha256(head + rest).hexdigest() == hashlib.sha256(DATA).hexdigest()
    assert _until(lambda: activity._active == 0)
    assert activity.busy() is True  # really delivered: the next range request is moments away
    activity.clock.now += media_activity.LINGER_SECONDS + 0.01
    assert portal_update_runner.room_transfers_active(proxy.server) is False


def test_relayed_header_probes_and_small_ranges_do_not_hold_the_gate(relay, activity):
    proxy, key = relay
    port = proxy.server.server_address[1]
    for headers, method in (({}, "HEAD"), ({"Range": "bytes=0-4095"}, "GET"),
                            ({"Range": f"bytes={len(DATA) - 4096}-{len(DATA) - 1}"}, "GET")):
        peer, reply = _open(port, f"/mesh/file/{key}", method=method, headers=headers)
        reply.read()
        peer.close()
        assert reply.status in (200, 206), (method, headers, reply.status)
        assert _until(lambda: activity._active == 0)
        assert portal_update_runner.room_transfers_active(proxy.server) is False


def test_a_relayed_film_abandoned_at_its_first_bytes_counts_what_was_sent_not_what_was_promised(
        relay, activity):
    proxy, key = relay
    peer, reply = _open(proxy.server.server_address[1], f"/mesh/file/{key}")
    reply.read(1024)
    peer.sock.close()
    peer.close()
    assert _until(lambda: activity._active == 0, 20)
    # Loopback buffers swallow some megabytes before the write fails, so a linger is fair;
    # what must never happen is a stuck in-flight count.
    activity.clock.now += media_activity.LINGER_SECONDS + 0.01
    assert portal_update_runner.room_transfers_active(proxy.server) is False


def test_the_relay_restores_the_handlers_own_writer(relay, activity):
    proxy, key = relay
    seen = []
    pump = mesh_files.MeshFiles._pump

    def spy(self, handler, *args, **kwargs):
        seen.append(type(handler.wfile))
        try:
            return pump(self, handler, *args, **kwargs)
        finally:
            seen.append(handler)

    proxy.server.mesh_files._pump = spy.__get__(proxy.server.mesh_files)
    peer, reply = _open(proxy.server.server_address[1], f"/mesh/file/{key}",
                        headers={"Range": "bytes=0-99"})
    assert reply.read() == DATA[:100]
    peer.close()
    assert _until(lambda: len(seen) == 2 and activity._active == 0)
    assert seen[0] is media_activity.CountedWriter
    assert not isinstance(seen[1].wfile, media_activity.CountedWriter)


def test_a_counted_writer_reports_only_what_was_written():
    sent = media_activity.Sent()
    sink = io.BytesIO()
    writer = media_activity.CountedWriter(sink, sent)
    writer.write(b"abc")
    writer.flush()  # everything else passes straight through
    assert (sink.getvalue(), sent.count) == (b"abc", 3)

    def refuse(_chunk):
        raise BrokenPipeError

    writer = media_activity.CountedWriter(SimpleNamespace(write=refuse), sent)
    with pytest.raises(BrokenPipeError):
        writer.write(b"lost")
    assert sent.count == 3


# -- a guest's browser and a room screen, over real HTTP --------------------------------


@pytest.fixture
def room(tmp_path, activity):
    from test_portal_screens_http import Rig

    rig = Rig(tmp_path)
    yield rig
    rig.close()


def _watch(rig, path: str, cookie: str, csrf: str | None = None):
    headers = {"Host": rig.host, "Cookie": cookie}
    if csrf:
        headers["X-CSRF-Token"] = csrf
    viewer = HTTPConnection("127.0.0.1", rig.port, timeout=20)
    viewer.request("GET", path, headers=headers)
    return viewer, viewer.getresponse()


def _held_until_delivered(rig, activity, viewer, reply, expected: bytes) -> None:
    head = reply.read(64 * 1024)  # the player has the first frames and is reading at film speed
    assert reply.status in (200, 206) and head == expected[:64 * 1024]
    for _ in range(25):
        assert portal_update_runner.room_transfers_active(rig.server) is True
    rest = reply.read()
    viewer.close()
    assert hashlib.sha256(head + rest).hexdigest() == hashlib.sha256(expected).hexdigest()
    assert _until(lambda: activity._active == 0)
    assert portal_update_runner.room_transfers_active(rig.server) is True
    activity.clock.now += media_activity.LINGER_SECONDS + 0.01
    assert portal_update_runner.room_transfers_active(rig.server) is False


def test_a_room_screen_playing_a_file_holds_the_gate_by_its_stream_alone(room, activity):
    cookie, _csrf = room.login()
    item = room.add("film.mp4", DATA)
    assert portal_update_runner.room_transfers_active(room.server) is False
    viewer, reply = _watch(room, f"/api/media/{item}", cookie)
    _held_until_delivered(room, activity, viewer, reply, DATA)


def test_a_guest_playing_on_their_own_phone_holds_the_gate(room, activity):
    cookie, _csrf = room.login()
    item = room.add("film.mp4", DATA)
    status, doc = room.json("GET", f"/api/media/{item}?preview=1", cookie=cookie)
    assert status == 200 and portal_update_runner.room_transfers_active(room.server) is False
    viewer, reply = _watch(room, f"/api/media/{item}?preview=1&generation={doc['generation']}", cookie)
    _held_until_delivered(room, activity, viewer, reply, DATA)


def test_a_guest_seeking_on_their_own_phone_holds_the_gate_for_the_ranged_read(room, activity):
    cookie, _csrf = room.login()
    item = room.add("film.mp4", DATA)
    _status, doc = room.json("GET", f"/api/media/{item}?preview=1", cookie=cookie)
    viewer = HTTPConnection("127.0.0.1", room.port, timeout=20)
    viewer.request("GET", f"/api/media/{item}?preview=1&generation={doc['generation']}",
                   headers={"Host": room.host, "Cookie": cookie, "Range": f"bytes={4 * MIB}-"})
    _held_until_delivered(room, activity, viewer, viewer.getresponse(), DATA[4 * MIB:])


def test_a_guest_playing_a_converted_copy_on_their_own_phone_holds_the_gate(room, activity, tmp_path):
    import tempfile
    from portal_local_preview_http import Renditions
    from portal_local_rendition_admission import RenditionAdmission
    from portal_local_rendition_cache import RenditionCache

    def prepare(path, directory, kind, generation, **_kwargs):
        target = Path(tempfile.mkdtemp(dir=directory)) / "media.mp4"
        target.write_bytes(DATA)
        return target

    room.server.local_renditions.close()
    room.server.local_renditions = Renditions(lambda: RenditionAdmission(
        tmp_path / "renditions", cache_factory=lambda root: RenditionCache(
            root, budget=64 * MIB, job_bytes=64 * MIB, prepare=prepare)))
    item = room.add("original.avi", b"original media")
    cookie, csrf = room.login()
    url = f"/api/media/{item}?preview=1"
    status, doc = room.json("GET", url + "&prepare=1", cookie=cookie, csrf=csrf)
    assert status in (200, 202), doc
    poll = url + "&prepare=1&generation=" + doc["generation"]
    assert _until(lambda: room.json("GET", poll, cookie=cookie, csrf=csrf)[0] != 202, 20)
    status, ready = room.json("GET", poll, cookie=cookie, csrf=csrf)
    assert status == 200, ready
    activity.reset()  # preparing read nothing through the stream path; start from a clean gate
    assert portal_update_runner.room_transfers_active(room.server) is False
    viewer, reply = _watch(
        room, f"{url}&generation={doc['generation']}&rendition={ready['rendition']}", cookie)
    _held_until_delivered(room, activity, viewer, reply, DATA)


def test_metadata_and_head_requests_for_a_film_do_not_hold_the_gate(room, activity):
    cookie, _csrf = room.login()
    item = room.add("film.mp4", DATA)
    status, doc = room.json("GET", f"/api/media/{item}?preview=1", cookie=cookie)
    stream = f"/api/media/{item}?preview=1&generation={doc['generation']}"
    assert room.request("HEAD", stream, cookie=cookie)[0] == 200
    assert room.request("HEAD", f"/api/media/{item}", cookie=cookie)[0] == 200
    assert room.request("GET", stream, cookie=cookie, headers={"Range": "bytes=0-1023"})[0] == 206
    assert room.request("GET", f"/api/media/{item}", cookie=cookie,
                        headers={"Range": "bytes=999999999-"})[0] == 416
    assert room.request("GET", f"/api/media/{item}")[0] == 401
    assert _until(lambda: activity._active == 0)
    assert portal_update_runner.room_transfers_active(room.server) is False


def test_a_registered_screen_holds_the_gate_by_its_report_even_with_no_stream_open(room, activity):
    cookie, csrf = room.login()
    screen = room.register(cookie, csrf)
    assert portal_update_runner.room_transfers_active(room.server) is False  # registered, idle
    status, _doc = room.json("POST", f"/api/screens/{screen['id']}/report",
                             {"state": "paused", "position": 4.0}, cookie=cookie, csrf=csrf)
    assert status == 200
    assert portal_update_runner.room_transfers_active(room.server) is True
    room.json("POST", f"/api/screens/{screen['id']}/report",
              {"state": "ended", "position": 12.0}, cookie=cookie, csrf=csrf)
    assert portal_update_runner.room_transfers_active(room.server) is False


# -- the guest's own page, once the room has been updated under it -----------------------


def _update_notice(checks: str) -> None:
    import shutil
    import subprocess

    import portal

    if not shutil.which("node"):
        pytest.skip("requires Node.js")
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    script = source[source.index("function showUpdateNotice(){"):source.index("const clientHeaders=")]
    harness = r"""
const assert=require("node:assert/strict");
const PAGE_BUILD="old",CLIENT_SCHEMA=1;
let stalePage=false,uploading=false,casting=false,reloads=0,resets=0,watching=false;
const watches=[],setInterval=fn=>watches.push(fn),clearInterval=id=>{watches[id-1]=null};
const elements=new Map();
const document={getElementById(id){
  if(!elements.has(id))elements.set(id,{hidden:false,dataset:{},files:[],focus(){},addEventListener(){}});
  return elements.get(id);
}};
const location={reload(){reloads++}};
const window={scLocalPreview:{active:()=>watching,reset(){resets++;watching=false}}};
const roomEvents={stop(){}};
function stopPlayhead(){}
async function syncRemoteWakeLock(){}
"""
    subprocess.run(["node", "-"], input=harness + script + checks, text=True, check=True, timeout=30)


def test_a_guest_watching_on_their_phone_keeps_the_film_when_the_room_has_updated():
    _update_notice(r"""
watching=true;
assert.equal(reloadForChangedBuild({build:"new",client_schema:1}),true);
assert.equal(resets,0,"the film on this phone was stopped by an update");
assert.equal(reloads,0,"the page reloaded under somebody watching");
assert.equal(document.getElementById("updateNotice").hidden,true);
assert.equal(document.getElementById("updateBtn").dataset.pageRollPending,"1");
for(let i=0;i<120;i++)watches[0]();           // two minutes of film, paused or playing
assert.equal(reloads,0);assert.equal(resets,0);
watching=false;                               // the film ended, or they pressed Stop
watches[0]();
assert.equal(reloads,1);assert.equal(watches[0],null,"moves on exactly once");
""")


def test_a_page_with_nobody_watching_still_moves_to_the_new_version_at_once():
    _update_notice(r"""
assert.equal(reloadForChangedBuild({build:"new",client_schema:1}),true);
assert.equal(resets,1);assert.equal(reloads,1);assert.equal(watches.length,0);
""")


def test_a_page_without_the_local_player_still_moves_on():
    _update_notice(r"""
delete window.scLocalPreview;
showUpdateNotice();
assert.equal(reloads,1);
""")


def test_an_upload_and_a_film_together_both_have_to_finish_first():
    _update_notice(r"""
watching=true;uploading=true;
showUpdateNotice();
watching=false;watches[0]();assert.equal(reloads,0,"the upload is still going");
uploading=false;watches[0]();assert.equal(reloads,1);
""")


# -- the guest's own page when the room does restart ------------------------------------


@pytest.mark.skipif(not __import__("shutil").which("node"), reason="requires Node.js")
def test_a_page_playing_on_the_guests_own_device_keeps_the_film_through_a_new_build():
    """A clip that is already fully buffered has no stream open, so the room may restart.

    The page must then leave the guest's player alone and move to the new build only when
    the film is over or stopped. It used to reset the player and reload at once."""
    import subprocess

    import portal

    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    script = source[source.index("function showUpdateNotice(){"):source.index("const clientHeaders=")]
    harness = r"""
const assert = require("node:assert/strict");
const PAGE_BUILD="old",CLIENT_SCHEMA=1;
let stalePage=false,uploading=false,casting=false,reloads=0,resets=0,watching=true,confirms=0;
const watches=[],setInterval=fn=>watches.push(fn),clearInterval=id=>{watches[id-1]=null};
const elements=new Map(),clicks={};
const document={getElementById(id){
  if(!elements.has(id))elements.set(id,{hidden:false,dataset:{},files:[],focus(){},
    addEventListener(type,fn){clicks[id]=fn}});
  return elements.get(id);
}};
const location={reload(){reloads++}};
const window={scLocalPreview:{active:()=>watching,reset(){resets++}},
              confirm(){confirms++;return false}};
const roomEvents={stop(){}};
function stopPlayhead(){}
async function syncRemoteWakeLock(){}
"""
    checks = r"""
assert.equal(reloadForChangedBuild({build:"new",client_schema:1}),true);
assert.equal(resets,0,"the film the guest is watching was reset");
assert.equal(reloads,0,"the page reloaded under the guest's film");
assert.equal(document.getElementById("updateNotice").hidden,true);
assert.equal(document.getElementById("updateBtn").dataset.pageRollPending,"1");
assert.equal(watches.length,1);
for(let tick=0;tick<600;tick++)watches[0]();           // ten minutes of film
assert.equal(reloads,0);assert.equal(resets,0);
clicks.reloadNow();                                     // an explicit reload still asks first
assert.equal(confirms,1);assert.equal(reloads,0);
watching=false;                                         // the film ended, or the guest pressed Stop
watches[0]();
assert.equal(reloads,1);assert.equal(watches[0],null);

// Nobody watching: the page still drops the idle player and moves on at once.
stalePage=false;reloads=0;resets=0;
showUpdateNotice();
assert.equal(resets,1);assert.equal(reloads,1);

// An older player build without active() is treated as not watching, never as an error.
stalePage=false;reloads=0;window.scLocalPreview={reset(){resets++}};
showUpdateNotice();
assert.equal(reloads,1);
stalePage=false;reloads=0;delete window.scLocalPreview;
showUpdateNotice();
assert.equal(reloads,1);
"""
    subprocess.run(["node", "-"], input=harness + script + checks, text=True, check=True, timeout=30)


def test_the_local_player_reports_whether_somebody_is_watching():
    import portal_local_preview

    assert "active(){return running}" in portal_local_preview.SCRIPT
