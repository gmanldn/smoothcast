"""The receiver LOAD owns one admitted mesh decoder source, never a browser URL."""
from pathlib import Path
from types import SimpleNamespace

import pytest

import cast_receiver_port
import mesh_playback_source
from mesh_playback_source import MeshPlaybackSource
from growing_file import Cancelled
import streamer


def make_source():
    item = MeshPlaybackSource(SimpleNamespace(peer_url=lambda origin: "http://127.0.0.1:666/"),
                              "qh:" + "a" * 32, "peer", "http://127.0.0.1:666/",
                              1024, "generation")
    return item


def closed(source):
    with pytest.raises(Cancelled):
        source.input_url()


@pytest.fixture
def rig(monkeypatch):
    import growing_http
    sources, sessions, local_probes = {}, [], []
    state = {"fail": False, "stop_fail": False, "connect_fail": False}
    monkeypatch.setattr(growing_http, "publish", lambda s: "http://127.0.0.1:12345/token")
    monkeypatch.setattr(growing_http, "unpublish", lambda u: None)

    class Session:
        def start_transcode(self, info, start, **kwargs):
            self.info = info
            self.state = SimpleNamespace(file=str(info.path), offset=start, speed=1.0,
                                         duration=120.0)
            if state["fail"]:
                raise RuntimeError("encoder failed")

        def stop(self, device, *, send_stop=True):
            self.stopped = send_stop
            if state["stop_fail"]:
                raise RuntimeError("cleanup failed")
            return True

    def create():
        s = Session()
        sessions.append(s)
        return s

    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1", session_factory=create)

    def connect():
        if state["connect_fail"]:
            raise RuntimeError("connection failed")
        return "Fake TV"

    def probe(source, name, **kwargs):
        source.input_url()
        return streamer.MediaInfo(path=Path(name), duration=120, browser_source=source)

    def local(path, **kwargs):
        local_probes.append(path)
        return streamer.MediaInfo(path=path, duration=120)

    monkeypatch.setattr(port, "_connect", connect)
    monkeypatch.setattr(streamer, "ffprobe_mesh", probe)
    monkeypatch.setattr(streamer, "ffprobe", local)
    monkeypatch.setattr(port.pace, "start", lambda *a: None)
    monkeypatch.setattr(port.pace, "stop", lambda *a: None)
    monkeypatch.setattr(cast_receiver_port.reliability_metrics, "append", lambda *a: None)
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
    port.bind_mesh_source(lambda media: sources.pop(media, None))
    yield SimpleNamespace(port=port, sources=sources, sessions=sessions, state=state,
                          local_probes=local_probes)
    port.retire()


def test_mesh_load_preserves_exact_queue_identity_and_retires_on_stop(rig):
    item = make_source()
    media = "/logical/library/film.mp4"
    rig.sources[media] = item
    assert rig.port.load(media)
    assert rig.sessions[-1].info.browser_source is item
    assert rig.sessions[-1].info.path == Path(media)
    assert rig.port.duration_for(media) == 120
    assert rig.port.preview_media(media) is None
    assert not rig.local_probes
    assert rig.port.stop()
    closed(item)


def test_replacement_retires_only_previous_source(rig):
    a, b = make_source(), make_source()
    rig.sources.update({"a.mp4": a, "b.mp4": b})
    assert rig.port.load("a.mp4")
    assert rig.port.load("b.mp4")
    assert rig.sessions[0].stopped is False
    closed(a)
    assert b.input_url()
    rig.port.retire()
    closed(b)


def test_connect_failure_preserves_previous_stream_and_revokes_candidate(rig):
    a, b = make_source(), make_source()
    rig.sources.update({"a.mp4": a, "b.mp4": b})
    assert rig.port.load("a.mp4")
    rig.state["connect_fail"] = True
    assert not rig.port.load("b.mp4")
    assert a.input_url()
    assert not hasattr(rig.sessions[0], "stopped")
    closed(b)


def test_encoder_and_cleanup_failure_release_candidate(rig):
    item = make_source()
    rig.sources["film.mp4"] = item
    rig.state.update(fail=True, stop_fail=True)
    assert not rig.port.load("film.mp4")
    closed(item)
    assert rig.port.wait_loaded(0)


def test_local_load_and_disabled_resolver_preserve_original_contract(rig):
    assert rig.port.load("local.mp4")
    rig.port.bind_mesh_source(None)
    assert rig.port.load("next.mp4")
    assert rig.local_probes == [Path("local.mp4"), Path("next.mp4")]


def test_cancelled_admission_does_not_touch_receiver_or_open_source(rig):
    rig.port.bind_mesh_source(lambda media: pytest.fail("cancelled request resolved"))
    rig.port.begin_load()
    rig.port.cancel_load()
    assert not rig.port.load("film.mp4")
    assert not rig.sessions


def test_reused_active_source_refused_without_revoking_it(rig):
    item = make_source()
    rig.sources["a.mp4"] = item
    assert rig.port.load("a.mp4")
    rig.sources["b.mp4"] = item
    assert not rig.port.load("b.mp4")
    assert item.input_url()
    assert len(rig.sessions) == 1


def test_cancel_during_peer_resolution_releases_source_without_loading(rig):
    item = make_source()

    def resolve(media):
        rig.port.cancel_load()
        return item

    rig.port.bind_mesh_source(resolve)
    rig.port.begin_load()
    assert not rig.port.load("film.mp4")
    closed(item)
    assert not rig.sessions


def fail_mesh_probe(source, name, **kwargs):
    source.input_url()
    raise streamer.StreamError("fixture: peer lost during probe")


def test_failed_mesh_probe_can_use_verified_cache_in_same_load(rig, monkeypatch):
    item = make_source()
    rig.sources["film.mp4"] = item
    checked = []
    rig.port.bind_mesh_cache(lambda media: checked.append(media) or True)
    monkeypatch.setattr(streamer, "ffprobe_mesh", fail_mesh_probe)
    assert rig.port.load("film.mp4", 17.0)
    assert checked == ["film.mp4"]
    assert rig.local_probes == [Path("film.mp4")]
    assert len(rig.sessions) == 1
    assert rig.sessions[0].info.browser_source is None
    assert rig.sessions[0].state.offset == 17.0
    closed(item)


@pytest.mark.parametrize("cancelled", [False, True])
def test_failed_mesh_probe_does_not_use_unverified_or_cancelled_cache(rig, monkeypatch, cancelled):
    item = make_source()
    rig.sources["film.mp4"] = item

    def probe(source, name, **kwargs):
        if cancelled:
            rig.port.cancel_load()
        fail_mesh_probe(source, name, **kwargs)

    rig.port.bind_mesh_cache(lambda media: cancelled)
    monkeypatch.setattr(streamer, "ffprobe_mesh", probe)
    rig.port.begin_load()
    assert not rig.port.load("film.mp4")
    assert not rig.local_probes and not rig.sessions
    closed(item)


def test_receiver_failure_never_replays_load_using_cache(rig):
    item = make_source()
    rig.sources["film.mp4"] = item
    rig.state["fail"] = True
    checked = []
    rig.port.bind_mesh_cache(lambda media: checked.append(media) or True)
    assert not rig.port.load("film.mp4")
    assert not checked and not rig.local_probes
    assert len(rig.sessions) == 1
    closed(item)


def test_cancellation_during_cache_verification_prevents_local_probe(rig, monkeypatch):
    item = make_source()
    rig.sources["film.mp4"] = item

    def verify(media):
        rig.port.cancel_load()
        return True

    rig.port.bind_mesh_cache(verify)
    monkeypatch.setattr(streamer, "ffprobe_mesh", fail_mesh_probe)
    rig.port.begin_load()
    assert not rig.port.load("film.mp4")
    assert not rig.local_probes and not rig.sessions
    closed(item)


@pytest.mark.parametrize("failure", [False, True])
def test_guarded_load_does_not_leak_into_following_normal_load(rig, failure):
    import json
    from test_headless_cast_helper_connect import recovery_fixture

    guard = recovery_fixture().guard
    rig.state["fail"] = failure
    assert rig.port.load_recovery("film.mp4", 17.0, guard) is (not failure)
    assert len(rig.sessions) == 1
    command = rig.sessions[0]._receiver_load_command(
        ["-d", "Fake TV", "cast", "http://host/new.m3u8"])
    assert command[2:4] == [rig.port.name, "--sc-recovery-guard"]
    assert json.loads(command[4]) == guard
    rig.state["fail"] = False
    assert rig.port.load("next.mp4")
    assert len(rig.sessions) == 2
    assert getattr(rig.sessions[1], "_receiver_load_command", None) is None


@pytest.mark.parametrize("guard", [None, {}, {"media_session_id": True}])
def test_invalid_recovery_guard_refuses_before_probe(rig, guard):
    assert not rig.port.load_recovery("film.mp4", 0, guard)
    assert not rig.local_probes and not rig.sessions
    assert rig.port.wait_loaded(0)


def test_cancelled_guarded_load_never_prepares_or_dispatches(rig):
    from test_headless_cast_helper_connect import recovery_fixture

    rig.port.begin_load()
    rig.port.cancel_load()
    assert not rig.port.load_recovery("film.mp4", 0, recovery_fixture().guard)
    assert not rig.local_probes and not rig.sessions


def test_guarded_youtube_never_launches_native_app(rig):
    from test_headless_cast_helper_connect import recovery_fixture

    import native_youtube

    assert not rig.port.load_recovery(
        native_youtube.item("dQw4w9WgXcQ"), 0, recovery_fixture().guard)
    assert not rig.local_probes and not rig.sessions


def test_a_peer_films_own_subtitles_are_offered_once_its_copy_is_complete(rig, monkeypatch, tmp_path):
    """Drawing them needs the whole film, so until then nothing is offered and nothing is refused late (#10756)."""
    from cast_receiver_subtitles import OFF

    media = tmp_path / "film.mkv"
    track = SimpleNamespace(index=0, codec="subrip", label="EN", forced=False, default=True, language="en",
                            is_supported=True, is_bitmap=False, is_text=True)
    real_probe, loads = streamer.ffprobe_mesh, []

    def probe(source, name, **kwargs):
        info = real_probe(source, name, **kwargs)
        info.subtitle_tracks = [track]
        return info

    def local(path, **kwargs):
        return streamer.MediaInfo(path=path, duration=120, subtitle_tracks=[track])

    session_start = rig.port._session_factory

    def create():
        session = session_start()
        start = session.start_transcode
        session.start_transcode = lambda info, at, **kw: (loads.append(kw), start(info, at, **kw))[1]
        return session

    monkeypatch.setattr(rig.port, "_session_factory", create)
    monkeypatch.setattr(streamer, "ffprobe_mesh", probe)
    monkeypatch.setattr(streamer, "ffprobe", local)
    rig.sources[str(media)] = make_source()
    assert rig.port.load(str(media))
    caption = tmp_path / "words.srt"
    caption.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    assert rig.port.subtitle_view(str(media)) is None and rig.port.subtitle_summary(str(media)) is None
    assert not rig.port.choose_subtitle(str(media), index=0)
    assert not rig.port.offer_generated(str(media), None)
    assert not rig.port.offer_opened(str(media), caption, "words.srt")

    media.write_bytes(b"whole film")
    view = rig.port.subtitle_view(str(media))
    assert [row["index"] for row in view["rows"]] == [OFF, 0] and view["selected"] == OFF
    assert rig.port.subtitle_view(str(tmp_path / "another.mkv")) is None
    assert rig.port.choose_subtitle(str(media), index=0)
    assert rig.port.load(str(media), 30.0)          # the resolver finds the copy: no peer source this time
    assert loads[0]["burn_subs"] is False
    assert loads[1]["burn_subs"] is True and loads[1]["embedded_subtitle_index"] == 0
    assert rig.port.stop()
    assert rig.port.subtitle_view(str(media)) is None


def test_a_peer_film_whose_pictures_cannot_be_drawn_plays_without_them_from_the_same_source(rig, monkeypatch):
    """One more try, on the same admitted source and at the same place (#10756)."""
    media, item, tries = "/house/film.mkv", make_source(), []
    track = streamer.SubtitleTrack(0, "dvd_subtitle", "eng")

    def probe(source, name, **kwargs):
        source.input_url()
        return streamer.MediaInfo(path=Path(name), duration=120, browser_source=source, subtitle_tracks=[track])

    create = rig.port._session_factory

    def failing():
        session = create()
        start = session.start_transcode

        def begin(info, at, **kw):
            tries.append((info.browser_source, at, kw["burn_subs"]))
            if kw["burn_subs"]:
                raise streamer.errors.coded(streamer.StreamError("no segments"), "ffmpeg.encoder_stalled")
            start(info, at, **kw)
        session.start_transcode = begin
        return session

    monkeypatch.setattr(rig.port, "_session_factory", failing)
    monkeypatch.setattr(streamer, "ffprobe_mesh", probe)
    rig.port._cfg = {**rig.port._cfg, "subs": "embedded"}
    rig.sources[media] = item
    assert rig.port.load(media, 30.0)
    assert tries == [(item, 30.0, True), (item, 30.0, False)]
    assert item.input_url() and rig.port._mesh_source is item
    assert rig.port.stop()
    closed(item)


@pytest.mark.parametrize("how", ["lost", "silent"])
def test_a_holder_that_goes_away_during_the_start_is_not_blamed_on_the_picture_subtitles(rig, monkeypatch, how):
    """It may be back a moment later: the film must not then start with its subtitles switched off (#10756)."""
    from cast_receiver_subtitles import OFF

    media, tries, said, here = "/house/film.mkv", [], [], [True]

    def silent(*_args, **_kwargs):
        raise TimeoutError("fixture: no answer")

    files = SimpleNamespace(peer_url=lambda origin: "http://127.0.0.1:666/" if here[0] or how == "silent" else None,
                            peers_with=lambda key: [], _open=silent)
    item = MeshPlaybackSource(files, "qh:" + "a" * 32, "peer", "http://127.0.0.1:666/", 1024, "generation")
    track = streamer.SubtitleTrack(0, "dvd_subtitle", "eng")
    create = rig.port._session_factory

    def leaving():
        session = create()
        start = session.start_transcode

        def begin(info, at, **kw):
            tries.append(kw["burn_subs"])
            if len(tries) > 1:
                return start(info, at, **kw)            # it is back: this start would work
            here[0] = False
            for _ in range(3):
                with pytest.raises((mesh_playback_source.Stalled, mesh_playback_source.Superseded)):
                    item.read(0, 16)
            here[0] = True
            raise streamer.errors.coded(streamer.StreamError("no segments"), "ffmpeg.encoder_stalled")
        session.start_transcode = begin
        return session

    monkeypatch.setattr(rig.port, "_session_factory", leaving)
    monkeypatch.setattr(streamer, "ffprobe_mesh", lambda source, name, **kw: streamer.MediaInfo(
        path=Path(name), duration=120, browser_source=source, subtitle_tracks=[track]))
    rig.port.on_source_lost = lambda item_, why: said.append((item_, why))
    rig.port._cfg = {**rig.port._cfg, "subs": "embedded"}
    rig.sources[media] = item
    assert not rig.port.load(media, 30.0)
    assert tries == [True]
    assert len(said) == 1 and "stopped answering" in said[0][1]
    assert rig.port._subtitle_choice[1] != OFF and not rig.port._captions_blamed
    closed(item)
