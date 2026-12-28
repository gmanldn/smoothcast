"""An audio edit reaches the current headless cast (Refs #6326): fake encoder, no TV."""
import pathlib
from types import SimpleNamespace

import pytest

import cast_receiver_port
import config_defaults
import headless_audio_live
from headless_owner import HeadlessOwner


class Session:
    def __init__(self, loads):
        self.loads = loads
        self.state = None

    def start_transcode(self, info, start, **kwargs):
        self.loads.append((start, kwargs))
        self.state = SimpleNamespace(stream_url="http://192.0.2.1/stream.m3u8", file="", mode="transcode",
                                     offset=start, duration=600.0, speed=1.0, device="tv")

    def stop(self, *args, **kwargs):
        return True


@pytest.fixture
def cast(monkeypatch, tmp_path):
    film = tmp_path / "Film.mkv"
    film.write_bytes(b"x")
    loads, timers, cfg = [], [], dict(config_defaults.DEFAULTS)
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path, **kw: SimpleNamespace(
        path=pathlib.Path(path), duration=600.0, title="Film", is_audio_only=False, subtitle_tracks=[],
        browser_source=None, width=1280, height=720))
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009", cfg=cfg,
                                               session_factory=lambda: Session(loads))
    monkeypatch.setattr(port, "_connect", lambda: "tv")
    monkeypatch.setattr(port, "_stop_session", lambda *a, **k: None)
    monkeypatch.setattr(port, "position", lambda: 42.0)
    url = "http://192.0.2.1/stream.m3u8"
    tv = {"content_id": url, "player_state": "PLAYING"}
    port._device = "tv"
    monkeypatch.setattr(port, "_own_backend", lambda _: lambda *a, **k: dict(tv) if tv else None)

    def schedule(delay, work):
        entry = [work]
        timers.append(entry)
        return lambda: entry.__setitem__(0, None)

    owner = HeadlessOwner(port=port, settings=lambda: cfg, schedule=schedule)
    assert owner.handle("play", {"media": str(film)})["accepted"]

    def settle():
        while timers:
            work = timers.pop(0)[0]
            if work is not None:
                work()

    return SimpleNamespace(owner=owner, port=port, cfg=cfg, loads=loads, timers=timers, settle=settle, tv=tv)


def edit(cast, **values):
    cast.cfg.update(values)
    cast.owner.audio_settings_changed()


def test_a_burst_of_edits_restarts_once_at_the_current_position(cast):
    edit(cast, audio_gain=12.0)
    edit(cast, compressor_preset="broadcast", eq_preset="custom",
         eq_bands=[{"type": "peaking", "frequency": 1000.0, "gain": 9.0, "q": 1.0}])
    cast.settle()
    assert [start for start, _ in cast.loads] == [0.0, 42.0]
    heard = cast.loads[-1][1]
    assert heard["audio_gain_db"] == 12.0 and heard["master_strip"].compressor_preset == "broadcast"


def test_values_the_encoder_ignores_and_reverted_edits_do_not_restart(cast):
    edit(cast, ducking_db=-6.0)
    edit(cast, audio_gain=12.0)
    edit(cast, audio_gain=config_defaults.DEFAULTS["audio_gain"])
    cast.settle()
    assert len(cast.loads) == 1


def test_paused_cast_applies_the_edit_on_resume(cast, monkeypatch):
    monkeypatch.setattr(cast.port, "pause", lambda: True)
    assert cast.owner.handle("pause", {})["accepted"]
    edit(cast, audio_gain=12.0)
    cast.settle()
    assert len(cast.loads) == 1
    assert cast.owner.handle("resume", {})["accepted"]
    assert [start for start, _ in cast.loads] == [0.0, 42.0]


@pytest.mark.parametrize("paused", [False, True])
def test_an_audio_restart_keeps_the_same_cast(cast, monkeypatch, paused):
    """#8530: a new cast session would drop generated captions and end the TV opt-in."""
    session = cast.owner.cast_session
    monkeypatch.setattr(cast.port, "pause", lambda: True)
    if paused:
        assert cast.owner.handle("pause", {})["accepted"]
    edit(cast, audio_gain=12.0)
    cast.settle()
    if paused:
        assert cast.owner.handle("resume", {})["accepted"]
    assert len(cast.loads) == 2 and cast.owner.cast_session == session


def test_a_tv_remote_pause_is_not_restarted_until_the_tv_plays_again(cast):
    cast.tv["player_state"] = "PAUSED"
    edit(cast, audio_gain=12.0)
    cast.timers.pop()[0]()
    assert len(cast.loads) == 1 and len(cast.timers) == 1
    cast.tv["player_state"] = "PLAYING"
    cast.settle()
    assert len(cast.loads) == 2


def test_a_pause_already_seen_in_status_waits_without_reading_the_tv(cast, monkeypatch):
    monkeypatch.setattr(cast.port, "playback_display", lambda media: (42.0, 1.0, "PAUSED"))
    monkeypatch.setattr(cast.port, "live_state", lambda media: pytest.fail("no read while paused"))
    edit(cast, audio_gain=12.0)
    for _ in range(headless_audio_live.ATTEMPTS + 5):
        cast.timers.pop()[0]()
    assert len(cast.loads) == 1 and len(cast.timers) == 1


@pytest.mark.parametrize("now_on_tv", [
    {"content_id": "http://other.example/film.mp4", "player_state": "PLAYING"},
    {"content_id": "http://other.example/film.mp4", "player_state": "BUFFERING"},
    {"player_state": "IDLE"},
], ids=["another sender", "another sender loading", "idle"])
def test_a_tv_that_left_our_stream_is_not_loaded_over(cast, now_on_tv):
    cast.tv.clear()
    cast.tv.update(now_on_tv)
    edit(cast, audio_gain=12.0)
    cast.settle()
    assert len(cast.loads) == 1


def test_an_unreadable_tv_is_retried_then_left_alone(cast):
    cast.tv.clear()
    edit(cast, audio_gain=12.0)
    cast.settle()
    assert len(cast.loads) == 1


def test_no_confirmed_position_waits_then_gives_up_without_restarting_at_zero(cast, monkeypatch):
    monkeypatch.setattr(cast.port, "position", lambda: None)
    edit(cast, audio_gain=12.0)
    cast.timers.pop()[0]()
    assert len(cast.loads) == 1 and len(cast.timers) == 1
    monkeypatch.setattr(cast.port, "position", lambda: 50.0)
    cast.settle()
    assert cast.loads[-1][0] == 50.0
    monkeypatch.setattr(cast.port, "position", lambda: None)
    edit(cast, audio_gain=3.0)
    for _ in range(headless_audio_live.ATTEMPTS):
        cast.timers.pop()[0]()
    assert len(cast.loads) == 2 and not cast.timers


def test_shutdown_cancels_a_waiting_restart(cast):
    edit(cast, audio_gain=12.0)
    cast.owner.begin_shutdown()
    cast.settle()
    assert len(cast.loads) == 1


def test_an_edit_while_a_load_is_pending_is_applied_after_it(cast):
    workers = []
    cast.owner._spawn = lambda work: workers.append(work) or True
    assert cast.owner.handle("play", {"media": cast.owner.room.snapshot()["playback"]["item"]})["accepted"]
    edit(cast, audio_gain=12.0)
    cast.timers.pop()[0]()
    assert len(cast.loads) == 1 and len(cast.timers) == 1  # LOAD not settled: wait, do not restart
    cast.cfg.update(audio_gain=18.0)
    workers.pop()()
    cast.cfg.update(audio_gain=3.0)  # the LOAD above read 18
    cast.settle()
    workers.pop()()
    assert [(start, kw["audio_gain_db"]) for start, kw in cast.loads[1:]] == [(0.0, 18.0), (42.0, 3.0)]


def test_saving_audio_settings_on_the_room_page_asks_the_owner(monkeypatch):
    import headless_portal_ops
    import portal_host_ops

    calls, published = [], []
    host = SimpleNamespace(cfg={}, _save=lambda cfg: None,
                           _publish_portal_status=lambda: published.append(1),
                           owner=SimpleNamespace(audio_settings_changed=lambda: calls.append(1)))
    monkeypatch.setattr(portal_host_ops, "require_host", lambda *a: None)
    monkeypatch.setattr(portal_host_ops, "settings_update", lambda *a, **k: {})
    monkeypatch.setattr(portal_host_ops, "music_autogain", lambda *a, **k: "on")
    for operation in ("settings_update", "music_autogain"):
        headless_portal_ops.HeadlessOpsMixin._portal_route(host, operation, {}, None, None)
    assert len(calls) == 2
    assert published  # #10336: the other open pages hear of it without waiting for the next refresh


def test_the_restart_uses_the_playhead_not_the_last_report(cast, monkeypatch):
    """Refs #9641: the TV reports rarely; its place is projected between reports."""
    now = [1000.0]
    monkeypatch.setattr("headless_position.time.monotonic", lambda: now[0])
    cast.port._session.state.file = cast.owner.snapshot()["playback"]["item"]
    cast.port.clock.observe({"current_time": 10.0, "player_state": "PLAYING"}, True)
    now[0] += 20.0
    edit(cast, audio_gain=12.0)
    cast.settle()
    assert [start for start, _ in cast.loads] == [0.0, 30.0]


@pytest.mark.parametrize("stale", [600.0, 599.0, 700.0])
def test_a_stale_report_at_the_end_restarts_safely_short_of_it(cast, monkeypatch, stale):
    monkeypatch.setattr(cast.port, "position", lambda: stale)
    monkeypatch.setattr(cast.port, "playback_display", lambda media: (stale, 1.0, "PLAYING"))
    edit(cast, audio_gain=12.0)
    cast.settle()
    assert cast.loads[-1][0] == 600.0 - headless_audio_live.END_MARGIN
