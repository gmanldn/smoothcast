"""Production portal Cast Now must reach the receiver before the mesh copy finishes."""
from pathlib import Path
from types import SimpleNamespace

import pytest

import cast_portal_queue
import cast_receiver_port
import config_defaults
import growing_http
import headless_owner
import headless_portal
import house_fetch
from mesh_playback_source import MeshPlaybackSource
from portal_errors import PortalRequestError
import streamer


KEY = "qh:" + "a" * 32
TARGET = "a" * 64


@pytest.fixture
def rig(tmp_path, monkeypatch):
    calls, loads, copies = [], [], []
    cfg = dict(config_defaults.DEFAULTS)
    state = {"suffix": ".mp4", "fail_load": False}
    monkeypatch.setattr(headless_owner, "_record", lambda *a: None)
    monkeypatch.setattr(growing_http, "publish", lambda source: "http://127.0.0.1:12345/token")
    monkeypatch.setattr(growing_http, "unpublish", lambda url: None)

    class Session:
        def start_transcode(self, info, start, **kwargs):
            assert not state["fail_load"]
            if info.browser_source is None:
                assert state.get("allow_local") is True
            else:
                assert info.browser_source.read(0, 16) == b"x" * 16
            calls.append(("LOAD", str(info.path), kwargs["audio_profile"]))
            self.state = SimpleNamespace(file=str(info.path), offset=start,
                                         speed=1.0, duration=120.0)

        def stop(self, device, *, send_stop=True):
            return True

    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1", cfg=cfg, session_factory=Session)
    monkeypatch.setattr(port, "_connect", lambda: "Fake TV")
    monkeypatch.setattr(port.pace, "start", lambda *a: None)
    monkeypatch.setattr(port.pace, "stop", lambda *a: None)
    monkeypatch.setattr(cast_receiver_port.reliability_metrics, "append", lambda *a: None)
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)

    def probe(source, name, **kwargs):
        source.input_url()
        return streamer.MediaInfo(path=Path(name), duration=120, browser_source=source)

    monkeypatch.setattr(streamer, "ffprobe_mesh", probe)
    monkeypatch.setattr(streamer, "ffprobe", lambda *a, **k: pytest.fail("unexpected local probe"))
    owner = headless_owner.HeadlessOwner(port=port, spawn=lambda work: loads.append(work) or True,
                                         settings=lambda: cfg)
    host = headless_portal.HeadlessPortalHost(owner, cfg=cfg, save=lambda cfg: None)
    monkeypatch.setattr(host, "_publish_portal_status", lambda: None)
    host._portal_upload_target = lambda: {"target_id": TARGET}
    host._portal = SimpleNamespace(server=SimpleNamespace(session_key_active=lambda key: True,
                                                         session_display_name=lambda key: "Alex"))
    host._portal_run_async = lambda work, done, failed: copies.append((work, done, failed))
    toasts = []
    host.toast = lambda message, error=False: toasts.append((message, error))

    def open_source(key):
        assert key == KEY
        calls.append(("open", key))
        source = MeshPlaybackSource(
            SimpleNamespace(peer_url=lambda origin: "http://127.0.0.1:666/"),
            key, "peer", "http://127.0.0.1:666/", 1024, "generation")
        monkeypatch.setattr(source, "read", lambda pos, n: b"x" * n)
        return source

    def fetch(key, source, *, destination_suffix=None, **kwargs):
        calls.append(("replicate", key, destination_suffix))
        return house_fetch.cache_path(tmp_path, key, destination_suffix or source["suffix"])

    mesh = SimpleNamespace(
        cache_dir=tmp_path,
        remote_source=lambda key: {"title": "Film", "name": "Peer",
                                   "suffix": state["suffix"], "duration": 120},
        files=SimpleNamespace(open_playback_source=open_source),
        fetch_remote=fetch)
    host._mesh_library = mesh
    payload = {"key": KEY, "cast_target": TARGET, "_portal_auth_key": "guest"}
    yield SimpleNamespace(host=host, owner=owner, port=port, calls=calls, loads=loads,
                          copies=copies, toasts=toasts, payload=payload, state=state, cfg=cfg, mesh=mesh,
                          path=str(house_fetch.cache_path(tmp_path, KEY, ".mp4")))
    port.retire()


def test_cast_now_loads_eligible_peer_before_copy_worker_runs(rig):
    reply = rig.host._portal_queue_action("play_key", rig.payload)
    assert "Mesh playback requested" in reply
    assert rig.host.queue == [rig.path]
    assert rig.owner.loading()
    assert len(rig.loads) == len(rig.copies) == 1
    assert rig.calls == []
    assert not Path(rig.path).exists()
    rig.loads.pop()()
    assert rig.calls == [("open", KEY), ("LOAD", rig.path, "dialogue")]
    assert not rig.owner.loading()
    assert rig.host.now_playing == rig.path
    # Still no completed copy or local file. The receiver's actual LOAD path ran.
    assert not Path(rig.path).exists()
    work, done, _ = rig.copies.pop()
    done(work())
    assert rig.calls[-1] == ("replicate", KEY, ".mp4")
    assert rig.host.queue == [rig.path]
    assert len([call for call in rig.calls if call[0] == "LOAD"]) == 1
    assert rig.host._portal_copy_status()[0]["stage"] == "ready"


def test_removed_early_queue_row_is_not_resurrected_by_replication(rig):
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.loads.pop()()
    import pending_copies

    assert pending_copies.load(rig.mesh.cache_dir)
    assert rig.host.clear_queue()
    assert not pending_copies.load(rig.mesh.cache_dir)
    work, done, _ = rig.copies.pop()
    done(work())
    assert rig.host.queue == []
    assert rig.host._portal_copy_status()[0]["stage"] == "cancelled"
    assert len([call for call in rig.calls if call[0] == "LOAD"]) == 1


def test_failed_replication_does_not_replace_or_stop_playback(rig):
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.loads.pop()()
    _, _, failed = rig.copies.pop()
    failed(RuntimeError("copy failure"))
    assert rig.host.now_playing == rig.path
    assert rig.host._portal_copy_status()[0]["stage"] == "failed"
    assert rig.toasts and rig.toasts[-1][1] is True  # the failure is reported, not swallowed
    assert len([call for call in rig.calls if call[0] == "LOAD"]) == 1


def test_replication_raising_mid_play_leaves_the_playing_peer_source_open(rig):
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.loads.pop()()
    source = rig.port._mesh_source
    assert source is not None and not source._closed

    def broken_fetch(*args, **kwargs):
        raise OSError("peer dropped mid-copy")

    rig.mesh.fetch_remote = broken_fetch
    work, _done, failed = rig.copies.pop()
    with pytest.raises(OSError):
        work()
    failed(OSError("peer dropped mid-copy"))
    assert rig.port._mesh_source is source and not source._closed
    assert rig.host.now_playing == rig.path
    assert source.read(0, 4) == b"xxxx"


@pytest.mark.parametrize("suffix,setting", [
    (".avi", None), (".mp4", "music_autogain"), (".mov", "auto_crop"),
    (".mp4", "auto_deinterlace"),
])
def test_ineligible_media_retains_complete_copy_path(rig, suffix, setting):
    rig.state["suffix"] = suffix
    if setting:
        rig.cfg[setting] = True
    reply = rig.host._portal_queue_action("play_key", rig.payload)
    assert "Copying" in reply
    assert not rig.loads and not rig.calls
    assert len(rig.copies) == 1
    assert not rig.host.queue


def test_verified_cache_copy_wins_on_later_resolution(rig, monkeypatch):
    rig.host._portal_queue_action("play_key", rig.payload)
    monkeypatch.setattr(house_fetch, "cached", lambda *args: Path(rig.path))
    assert rig.host._resolve_mesh_source(rig.path) is None
    assert rig.calls == []


def test_wrong_target_refuses_before_queue_or_network_admission(rig):
    with pytest.raises(PortalRequestError) as exc:
        rig.host._portal_queue_action("play_key", {**rig.payload, "cast_target": "b" * 64})
    assert exc.value.status == 409
    assert not rig.host.queue and not rig.loads and not rig.copies and not rig.calls


def test_owner_expected_port_fence_rejects_a_replacement_receiver(rig):
    reply = rig.owner.handle("play", {"media": rig.path}, expected_port=object())
    assert not reply["accepted"] and reply["reason"] == "receiver_changed"
    assert not rig.loads and not rig.calls


def test_removed_peer_source_fails_preparation_without_arbitrary_url(rig):
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.mesh.files.open_playback_source = lambda key: None
    with pytest.raises(streamer.StreamPreparationError) as exc:
        rig.host._resolve_mesh_source(rig.path)
    assert exc.value.code == "media.probe_failed"
    assert rig.calls == []


def test_replaced_mesh_library_is_refused_as_a_stale_source(rig):
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.host._mesh_library = SimpleNamespace(cache_dir=rig.mesh.cache_dir)
    with pytest.raises(streamer.StreamPreparationError):
        rig.host._resolve_mesh_source(rig.path)
    assert rig.calls == []


def test_unknown_queue_identity_never_opens_a_peer_source(rig):
    assert rig.host._resolve_mesh_source("/not/an/admitted/row.mp4") is None
    assert rig.calls == []


def test_duplicate_cast_while_copy_is_pending_adds_no_second_load_or_row(rig):
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.loads.pop()()
    before = (list(rig.host.queue), len(rig.copies), rig.calls.count(("open", KEY)))
    reply = rig.host._portal_queue_action("play_key", rig.payload)
    assert isinstance(reply, str)
    assert rig.host.queue == before[0]
    assert len(rig.copies) == before[1]
    assert rig.calls.count(("open", KEY)) == before[2]
    assert len([call for call in rig.calls if call[0] == "LOAD"]) == 1


def test_duplicate_cast_of_the_playing_item_is_reported_not_reloaded(rig):
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.loads.pop()()
    work, done, _ = rig.copies.pop()
    done(work())
    reply = rig.host._portal_queue_action("play_key", rig.payload)
    assert "already playing" in reply
    assert len([call for call in rig.calls if call[0] == "LOAD"]) == 1
    assert not rig.loads


def test_receiver_load_failure_keeps_replication_and_never_replays_the_copy(rig):
    rig.state["fail_load"] = True
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.loads.pop()()
    assert rig.host.now_playing != rig.path
    assert not [call for call in rig.calls if call[0] == "LOAD"]
    assert len(rig.copies) == 1
    rig.state["fail_load"] = False
    work, done, _ = rig.copies.pop()
    done(work())
    assert rig.calls[-1] == ("replicate", KEY, ".mp4")
    assert not [call for call in rig.calls if call[0] == "LOAD"]
    assert not rig.loads


def test_mesh_dialogue_preserves_cold_trim_without_local_analysis(monkeypatch):
    source = MeshPlaybackSource(SimpleNamespace(peer_url=lambda origin: "http://127.0.0.1:666/"),
                                KEY, "peer", "http://127.0.0.1:666/", 1024, "generation")
    media = streamer.MediaInfo(path=Path("film.mp4"), browser_source=source)
    monkeypatch.setattr(streamer, "measure_mean_volume",
                        lambda *a, **k: pytest.fail("local analysis of incomplete file"))
    monkeypatch.setattr(streamer.video_policy, "load_flags", lambda: (False, False))
    monkeypatch.setattr(streamer, "_browser_encoder_input", lambda media: ["-i", "fixture"])

    def passed_guard():
        raise RuntimeError("past preparation guard")

    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", passed_guard)
    session = streamer.Session.__new__(streamer.Session)
    with pytest.raises(RuntimeError, match="past preparation guard"):
        session.start_transcode(media, 0, device="TV", quality="balanced",
                                audio_profile="dialogue", subs_file=None,
                                burn_subs=False, title="Film")
    source.close()


def test_duplicate_cast_of_the_playing_peer_item_does_not_reload_or_recopy(rig):
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.loads.pop()()
    assert rig.host.now_playing == rig.path
    reply = rig.host._portal_queue_action("play_key", rig.payload)
    assert "Already fetching" in reply  # the pending background copy is not started twice
    assert len(rig.copies) == 1
    assert len([call for call in rig.calls if call[0] == "LOAD"]) == 1
    assert rig.host.queue == [rig.path]


def test_peer_source_removed_before_load_never_reports_playing(rig):
    rig.mesh.files.open_playback_source = lambda key: None  # the peer dropped the file
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.loads.pop()()
    assert [call for call in rig.calls if call[0] == "LOAD"] == []
    assert rig.host.now_playing != rig.path
    assert not Path(rig.path).exists()
    assert rig.owner.last_error == ("The computer holding this film is not answering. "
                                    "Check that it is on and connected, then try again.")


@pytest.mark.parametrize("suffix", [".mkv", ".webm"])
def test_matroska_peer_media_also_casts_before_the_copy_finishes(rig, suffix):
    rig.state["suffix"] = suffix
    reply = rig.host._portal_queue_action("play_key", rig.payload)
    assert "Mesh playback requested" in reply
    assert rig.loads and not Path(rig.host.queue[0]).exists()


def test_cache_publication_during_peer_admission_recovers_same_load(rig, monkeypatch):
    rig.host._portal_queue_action("play_key", rig.payload)
    published = [False]

    def open_source(key):
        assert key == KEY
        published[0] = True
        return None

    monkeypatch.setattr(rig.mesh.files, "open_playback_source", open_source)
    monkeypatch.setattr(house_fetch, "cached",
                        lambda *a: Path(rig.path) if published[0] else None)
    assert rig.host._resolve_mesh_source(rig.path) is None
    assert published[0]


def test_cache_fallback_requires_exact_admitted_identity(rig, monkeypatch):
    rig.host._portal_queue_action("play_key", rig.payload)
    monkeypatch.setattr(house_fetch, "cached", lambda *a: Path("/another/movie.mp4"))
    assert not rig.host._verified_mesh_cache(rig.path)
    assert not rig.host._verified_mesh_cache("/unknown/movie.mp4")


def test_production_mesh_probe_recovers_with_one_local_receiver_load(rig, monkeypatch):
    rig.host._portal_queue_action("play_key", rig.payload)
    published = [False]
    sources = []
    rig.state["allow_local"] = True

    def probe(source, name, **kwargs):
        sources.append(source)
        published[0] = True
        raise streamer.StreamError("peer disappeared during probe")

    def local_probe(path, **kwargs):
        rig.calls.append(("local-probe", str(path)))
        return streamer.MediaInfo(path=path, duration=120)

    monkeypatch.setattr(house_fetch, "cached",
                        lambda *a: Path(rig.path) if published[0] else None)
    monkeypatch.setattr(streamer, "ffprobe_mesh", probe)
    monkeypatch.setattr(streamer, "ffprobe", local_probe)
    rig.loads.pop()()
    assert rig.calls == [("open", KEY), ("local-probe", rig.path),
                         ("LOAD", rig.path, "dialogue")]
    assert rig.host.now_playing == rig.path
    assert len(sources) == 1 and len(rig.copies) == 1
    from growing_file import Cancelled

    with pytest.raises(Cancelled):
        sources[0].input_url()
    work, done, _ = rig.copies.pop()
    done(work())
    assert len([call for call in rig.calls if call[0] == "LOAD"]) == 1


def play_with_a_next_item(rig):
    rig.mesh.computer_name = {"peer": "Study PC"}.get
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.host._portal_enqueue_contributed("/films/next.mp4", None, "library")
    rig.loads.pop()()
    return rig.port._mesh_source


def test_losing_the_only_holder_names_it_and_never_plays_the_next_item(rig):
    """FFmpeg exits 0 after an input error, so this used to look like the film's end (#9319)."""
    source = play_with_a_next_item(rig)
    source._report_lost()
    while rig.loads:
        rig.loads.pop(0)()
    assert rig.owner.last_error == ("Study PC stopped answering, so playback ended. "
                                    "Check that it is on and connected, then try again.")
    assert rig.host.now_playing is None
    assert rig.owner.recovery.pending.path == rig.path
    assert source._closed and rig.port._mesh_source is None
    assert len([call for call in rig.calls if call[0] == "LOAD"]) == 1


def test_a_replaced_streams_loss_never_ends_the_newer_play(rig):
    stale = play_with_a_next_item(rig)
    assert rig.owner.handle("play", {"media": rig.path})["accepted"]
    while rig.loads:
        rig.loads.pop(0)()
    stale._report_lost()
    while rig.loads:
        rig.loads.pop(0)()
    assert rig.owner.last_error == "" and rig.host.now_playing == rig.path


def finish_loads(rig):
    while rig.loads:
        rig.loads.pop(0)()


@pytest.mark.parametrize("copy_first", [False, True])
def test_stop_while_a_peer_film_is_prepared_starts_nothing_afterwards(rig, copy_first):
    """Neither the withdrawn LOAD nor the copy that finishes later may start the film (#8005)."""
    rig.host._portal_queue_action("play_key", rig.payload)
    assert rig.host._transport("stop", {})
    work, done, _ = rig.copies.pop()
    if copy_first:
        done(work())
    finish_loads(rig)
    if not copy_first:
        done(work())
    finish_loads(rig)
    assert not [call for call in rig.calls if call[0] in ("open", "LOAD")]
    assert rig.host.now_playing is None and not rig.owner.loading()
    assert rig.host.queue == [rig.path]
    assert rig.owner.last_error == ""


@pytest.mark.parametrize("playing_something_else", [False, True])
def test_cast_now_again_while_the_copy_still_runs_plays_the_film(rig, monkeypatch, playing_something_else):
    """The copy outlives a Stop. Asking for the film again must not only say that it is being copied (#8005)."""
    rig.host._portal_queue_action("play_key", rig.payload)
    finish_loads(rig)
    assert rig.host._transport("stop", {})
    finish_loads(rig)
    if playing_something_else:
        rig.state["allow_local"] = True
        other = str(Path(rig.path).with_name("other.mp4"))
        rig.port.bind_mesh_source(lambda media: None if media == other else rig.host._resolve_mesh_source(media))
        monkeypatch.setattr(streamer, "ffprobe", lambda path, **kw: streamer.MediaInfo(path=path, duration=120))
        assert rig.owner.handle("play", {"media": other})["accepted"]
        finish_loads(rig)
    before = len([call for call in rig.calls if call[0] == "LOAD"])
    rig.host._portal_queue_action("play_key", rig.payload)
    finish_loads(rig)
    assert rig.host.now_playing == rig.path
    assert len([call for call in rig.calls if call[0] == "LOAD"]) == before + 1
    assert len(rig.copies) == 1 and rig.host.queue == [rig.path]  # one copy, one row


@pytest.mark.parametrize("placement", [None, "next"])
def test_cast_now_plays_a_film_that_is_being_copied_into_up_next(rig, placement):
    """Cast now always takes over, and keeps the copy that is on its way (#10809)."""
    add = {"key": KEY, "_portal_auth_key": "guest"}
    if placement:
        add |= {"placement": placement, "queue_revision": rig.host._portal_observe_queue()}
    assert "Copying" in rig.host._portal_queue_action("queue_add_key", add)
    assert rig.host.queue == []
    assert "Mesh playback requested" in rig.host._portal_queue_action("play_key", rig.payload)
    assert rig.host.queue == [rig.path]
    rig.loads.pop()()
    assert rig.host.now_playing == rig.path
    assert len(rig.copies) == 1, "the same film was copied twice"

    work, done, _ = rig.copies.pop()
    done(work())
    assert rig.host.queue == [rig.path]
    assert rig.host.now_playing == rig.path and not rig.loads
    assert [call[0] for call in rig.calls].count("LOAD") == 1
    assert [row["stage"] for row in rig.host._portal_copy_status()] == ["ready"]


def test_a_cast_film_taken_out_of_up_next_is_not_put_back_by_the_copy_of_an_earlier_add(rig):
    rig.host._portal_queue_action("queue_add_key", {"key": KEY, "_portal_auth_key": "guest"})
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.loads.pop()()
    row = cast_portal_queue.portal_queue_id(rig.path)
    rig.host._portal_queue_action("queue_remove", {"id": row, "queue_revision": rig.host._portal_observe_queue()})
    assert rig.host.queue == []
    work, done, _ = rig.copies.pop()
    done(work())
    assert rig.host.queue == [] and not rig.loads


def test_a_film_that_needs_its_whole_copy_first_plays_when_the_copy_under_way_is_ready(rig, monkeypatch):
    rig.state["suffix"] = ".avi"
    rig.state["allow_local"] = True
    rig.host._portal_queue_action("queue_add_key", {"key": KEY, "_portal_auth_key": "guest"})
    assert "casts first as soon as it is ready" in rig.host._portal_queue_action("play_key", rig.payload)
    assert len(rig.copies) == 1 and not rig.loads
    cast = []
    monkeypatch.setattr(rig.host, "_cast_path", lambda path, start, **kw: cast.append(str(path)))
    work, done, _ = rig.copies.pop()
    done(work())
    path = str(Path(rig.path).with_suffix(".avi"))
    assert cast == [path] and rig.host.queue == [path]


@pytest.mark.parametrize("returns", [False, True])
def test_processor_retry_only_clears_loss_when_the_holder_answers(rig, monkeypatch, returns):
    session_type = rig.port._session_factory
    start = session_type.start_transcode

    def fallback(session, info, at, **kwargs):
        source = info.browser_source
        monkeypatch.setattr(source, "_get", lambda *a, **kw: b"x" * source.total)
        monkeypatch.delattr(source, "read")
        if not returns:
            source.read(0, 16)  # the software decoder can start from cached bytes alone
        source._report_lost()  # hardware attempt
        start(session, info, at, **kwargs)
        session.used_software_fallback = True

    monkeypatch.setattr(session_type, "start_transcode", fallback)
    source = play_with_a_next_item(rig)
    if returns:
        finish_loads(rig)
        assert rig.host.now_playing == rig.path and rig.owner.last_error == ""
        source._report_lost()
    finish_loads(rig)
    assert rig.host.now_playing is None
    assert "Study PC stopped answering" in rig.owner.last_error


def act_while_the_decoder_starts(rig, monkeypatch, act):
    session_type = rig.port._session_factory
    start = session_type.start_transcode

    def started(session, info, at, **kwargs):
        act(info.browser_source)
        start(session, info, at, **kwargs)

    monkeypatch.setattr(session_type, "start_transcode", started)


def holder_answers(monkeypatch, source):
    monkeypatch.setattr(source, "_get", lambda *a, **kw: b"x" * source.total)
    assert source._fetch(0, source.total, 5.0) == b"x" * source.total


@pytest.mark.parametrize("events,plays", [
    ("lost", False), ("lost lost", False), ("lost back", True), ("lost lost back", True), ("lost back lost", False),
])
def test_only_a_loss_that_still_stands_after_the_start_ends_the_film(rig, monkeypatch, events, plays):
    def act(source):
        for event in events.split():
            source._report_lost() if event == "lost" else holder_answers(monkeypatch, source)

    act_while_the_decoder_starts(rig, monkeypatch, act)
    source = play_with_a_next_item(rig)
    finish_loads(rig)
    if plays:
        assert rig.host.now_playing == rig.path and rig.owner.last_error == ""
        source._report_lost()  # a later loss of the same film still counts
        source._report_lost()
        finish_loads(rig)
    assert rig.host.now_playing is None
    assert "Study PC stopped answering" in rig.owner.last_error
    assert [call[0] for call in rig.calls].count("LOAD") == 1, "the next item or the film itself was started"


def test_losing_the_old_films_computer_while_a_new_film_starts_ends_only_the_old_one(rig, monkeypatch):
    old = play_with_a_next_item(rig)
    act_while_the_decoder_starts(rig, monkeypatch, lambda new: old._report_lost())
    assert rig.owner.handle("play", {"media": rig.path})["accepted"]
    finish_loads(rig)
    new = rig.port._mesh_source
    assert new is not old and not new._closed
    assert rig.host.now_playing == rig.path and rig.owner.last_error == ""
    new._report_lost()
    finish_loads(rig)
    assert rig.host.now_playing is None and "Study PC stopped answering" in rig.owner.last_error


def test_a_lost_film_that_then_looks_finished_during_its_start_is_still_lost(rig):
    import receiver_watch

    rig.mesh.computer_name = {"peer": "Study PC"}.get
    rig.host._portal_queue_action("play_key", rig.payload)
    rig.host._portal_enqueue_contributed("/films/next.mp4", None, "library")
    load = rig.owner._load_generation
    for kind, detail in ((receiver_watch.FAILED, "Study PC stopped answering."), (receiver_watch.FINISHED, "")):
        rig.owner._apply_status(receiver_watch.WatchEvent(kind, rig.path, detail, load), load)
    finish_loads(rig)
    assert rig.owner.last_error == "Study PC stopped answering."
    assert rig.host.now_playing is None
    assert [call[0] for call in rig.calls].count("LOAD") == 1, "the next item was started"
