"""P0 #18: direct receiver acceptance and HLS fallback, GTK-free."""
from __future__ import annotations

from pathlib import Path
import threading
import sys
import textwrap
from types import SimpleNamespace
from unittest import mock

import pytest
from gui_source import handler_globals, main_window_methods, requires_gui_modules, unsupplied_cast_path_names

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import audio_delay
import castctl
import direct_probe
import idle_slate
import playback_state
import picture_probe
import queue_metadata
import reliability_metrics
import streamer
import subtitle_delay
import subtitle_style
import watch_history

# Reads only surviving engine modules: verified under SMOOTHCAST_GUI_ABSENT=doomed.
pytestmark = requires_gui_modules()


def test_direct_status_classifier_is_conservative():
    assert direct_probe.classify(
        {"player_state": "PLAYING", "title": "Film"}, "film",
    ) == "accepted"
    assert direct_probe.classify(
        {"player_state": "PAUSED", "title": "Film"}, "Film",
    ) == "accepted"
    assert direct_probe.classify(
        {"player_state": "PLAYING", "title": "Other"}, "Film",
    ) == "foreign"
    assert direct_probe.classify(
        {"player_state": "PLAYING", "title": ""}, "Film",
    ) == "uncertain"
    assert direct_probe.classify(None, "Film") == "uncertain"
    assert direct_probe.classify(
        {"player_state": "BUFFERING", "title": "Film"}, "Film",
    ) == "uncertain"
    assert direct_probe.classify(
        {"player_state": "IDLE", "title": ""}, "Film",
    ) == "idle"


@pytest.mark.parametrize(
    "states, expected",
    [
        (["IDLE", "IDLE", "IDLE"], "rejected"),
        (["IDLE", "PLAYING"], "accepted"),
        ([None, "IDLE", "IDLE"], "uncertain"),
        (["IDLE", "BUFFERING", "IDLE"], "uncertain"),
        ([None, None, None], "uncertain"),
    ],
)
def test_bounded_direct_probe_only_falls_back_after_consecutive_idle(states, expected):
    observed = iter(states)
    calls = []
    sleep = []
    def get_info(device):
        calls.append(device)
        state = next(observed)
        if state is None:
            return None
        return {"player_state": state, "title": "Film" if state == "PLAYING" else ""}

    result = direct_probe.verify_direct_start(
        "TV A", "Film", get_info=get_info, pause=sleep.append,
    )
    assert result == expected
    assert 1 <= len(calls) <= 3
    assert all(device == "TV A" for device in calls)
    assert len(sleep) == len(calls) - 1
    assert all(seconds == 0.6 for seconds in sleep)


def test_direct_probe_never_replaces_known_foreign_video():
    calls = []
    with pytest.raises(direct_probe.ForeignPlayback, match="different media"):
        direct_probe.verify_direct_start(
            "TV A", "Film",
            get_info=lambda device: {"player_state": "PLAYING", "title": "Other"},
            pause=calls.append,
        )
    assert not calls


def test_network_errors_leave_direct_cast_uncertain_instead_of_overwriting():
    def offline(device):
        raise OSError("timeout")

    assert direct_probe.verify_direct_start(
        "TV A", "Film", get_info=offline, pause=lambda _: None,
    ) == "uncertain"
    for kwargs in ({"attempts": 0}, {"attempts": 20}, {"interval": 10}):
        with pytest.raises(ValueError):
            direct_probe.verify_direct_start(
                "TV A", "Film", get_info=offline, pause=lambda _: None, **kwargs
            )


def cast_worker(status="rejected", *, path="/film.mp4", cfg_extra=None, offset=0, model="", fps=24,
                include_completion=False):
    source = main_window_methods()["_cast_path"]
    code = "class Handlers:\n" + textwrap.indent(textwrap.dedent(source), "    ")
    jobs = []
    first, second = mock.Mock(), mock.Mock()
    first.state = None
    second.state = None
    fake_streamer = SimpleNamespace(
        StreamError=streamer.StreamError,
        StreamPreparationError=streamer.StreamPreparationError,
        audio_cast_options=lambda _media, _mode, path, burn, **_kwargs: (path, burn),
        Session=mock.Mock(side_effect=[first, second]),
        CAST_SUBTITLE_EXTS=streamer.CAST_SUBTITLE_EXTS,
        require_compatible_ffmpeg=mock.Mock(return_value=(7, 0)),
        normalize_rotation=streamer.normalize_rotation,
        eq_filters=streamer.eq_filters,
        master_strip_filters=streamer.master_strip_filters,
        # The real streamer function: cast_path reads it (#7033) when routing a direct cast.
        master_audio_active=streamer.master_audio_active,
        media_tools=SimpleNamespace(resolve_media_tool=lambda _name: "ffmpeg"),
        schedule_music_analysis=lambda *_args: False,
        music_hint_not_applied=lambda hint, *_args: hint,
        ffprobe=mock.Mock(
            return_value=SimpleNamespace(path=Path("/film.mp4"), direct_ok=True,
                                         width=1920, height=1080, fps=fps)
        ),
    )
    probe = mock.Mock(return_value=status)
    namespace = {
        "castctl": castctl,
        "playback_state": playback_state,
        "idle_slate": idle_slate,
        "watch_history": watch_history,
        "queue_metadata": queue_metadata,
        "reliability_metrics": reliability_metrics,
        "audio_delay": audio_delay,
        "subtitle_delay": subtitle_delay,
        "subtitle_style": subtitle_style,
        "streamer": fake_streamer,
        "direct_probe": SimpleNamespace(
            verify_direct_start=probe,
            ForeignPlayback=direct_probe.ForeignPlayback,
        ),
        "dlna": SimpleNamespace(),
        "hdr_tonemap": __import__("hdr_tonemap"),
        "fingerprint": __import__("fingerprint"),
        "threading": threading,
        "pathlib": __import__("pathlib"),
        "pretty_title": lambda path: path.stem,
        "DEFAULTS": {"audio_gain": 0.0},
        "Async": SimpleNamespace(
            run=lambda work, done=None, failed=None, **_kwargs: jobs.append((work, done, failed))
        ),
    }
    namespace.update(handler_globals())
    namespace["picture_probe"] = picture_probe
    exec(compile(code, "<direct-handoff>", "exec"), namespace)

    class Window(namespace["Handlers"]):
        def __init__(self):
            self.cfg = {
                "positions": {}, "subs": "pick", "burn_subs": False,
                "quality": "balanced", "audio": "original", "audio_gain": 0.0,
                "direct": True, "playback_speed": 1.0, "rotation": 0,
                "audio_track_by_file": {}, "subtitle_track_by_file": {},
                **(cfg_extra or {}),
            }
            self.busy = False
            self.session = None
            self._closing = False
            self.external = False
            self.now_playing = None
            self._preview_path = None
            self._local_video_path = None
            self._preview_generation = 0
            self._preview_pending = None
            self._preview_position = 0.0
            self._preflight_ok = set()
            self._media_cache = {}
            self._cancel_queue_prewarm = mock.Mock()
            self._finished_handled = False
            self.local_playback = SimpleNamespace(stop=lambda: None)
            self._unload_local_video = lambda: None
            self._refresh_controls = lambda: None
            self._sync_encoder_supervision = lambda *_args: None   # encoder supervision has its own tests
            self.devices = [SimpleNamespace(name="TV A", model=model)]
            self._device = lambda: "TV A"
            self._dlna_renderer = lambda device: None
            self._device_host = lambda device: "192.168.1.10"
            self._resolve_subs = mock.Mock(return_value=Path("/captions.srt"))
            self.toast = mock.Mock()
    w = Window()
    w._test_probe = probe
    w._test_sessions = (first, second)
    w._test_streamer = fake_streamer
    w._cast_path(Path(path), offset)
    assert len(jobs) == 1
    if include_completion:
        return w, jobs[0][0], jobs[0][1]
    return jobs[0][0], first, second, probe, fake_streamer


def test_the_lifted_handoff_is_given_every_cast_path_name_it_reads():
    """A helper added to cast_path must reach this harness, or its tests stop on a NameError (#10296)."""
    window, _work, _done = cast_worker(include_completion=True)
    lifted = window._cast_path.__func__
    assert unsupplied_cast_path_names(lifted) == []
    del lifted.__globals__["delivered_step"]
    assert unsupplied_cast_path_names(lifted) == ["delivered_step"]


def test_direct_rejection_starts_one_hls_fallback():
    work, first, second, probe, fake = cast_worker(status="rejected")
    selected, _media = work()
    assert selected is second
    first.start_direct.assert_called_once()
    first.stop.assert_called_once_with("TV A", send_stop=False)
    first.start_transcode.assert_not_called()
    second.start_transcode.assert_called_once()
    probe.assert_called_once_with("TV A", "film", content_id="")
    assert fake.Session.call_count == 2


@pytest.mark.parametrize("code", ["cast.command_failed", "cast.playback_unconfirmed"])
def test_direct_command_failure_falls_back_only_after_explicit_idle_rejection(code):
    work, first, second, probe, _fake = cast_worker(status="rejected")
    first.start_direct.side_effect = streamer.StreamPreparationError(
        "direct load did not start", code=code,
    )

    selected, _media = work()

    assert selected is second
    first.start_direct.assert_called_once()
    first.stop.assert_called_once_with("TV A", send_stop=False)
    second.start_transcode.assert_called_once()
    probe.assert_called_once_with("TV A", "film", content_id=None)


@pytest.mark.parametrize("code", ["cast.command_failed", "cast.playback_unconfirmed"])
def test_direct_command_failure_does_not_train_codec_workaround(code):
    import receiver_memory
    learned = mock.Mock()
    learned.advice.return_value = None
    with mock.patch.object(receiver_memory, "ReceiverMemory", return_value=learned):
        work, first, second, _, _ = cast_worker(status="rejected")
        first.start_direct.side_effect = streamer.StreamPreparationError(
            "direct load did not start", code=code,
        )
        selected, _media = work()
    assert selected is second
    assert [call.args[2:] for call in learned.record.call_args_list] == [("hls", True)]


def test_confirmed_idle_after_load_can_train_codec_workaround():
    import receiver_memory
    learned = mock.Mock()
    learned.advice.return_value = None
    with mock.patch.object(receiver_memory, "ReceiverMemory", return_value=learned):
        work, first, second, _, _ = cast_worker(status="rejected")
        first.state = SimpleNamespace(direct_content_id="http://host/ours.mp4")
        selected, _media = work()
    assert selected is second
    assert [call.args[2:] for call in learned.record.call_args_list] == [
        ("direct", False), ("hls", True),
    ]


def test_direct_command_failure_with_ambiguous_status_does_not_fallback():
    work, first, second, probe, _fake = cast_worker(status="uncertain")
    first.start_direct.side_effect = streamer.StreamPreparationError(
        "catt rejected direct load", code="cast.command_failed",
    )

    with pytest.raises(streamer.StreamPreparationError, match="catt rejected"):
        work()

    first.stop.assert_called_once_with("TV A", send_stop=False)
    second.start_transcode.assert_not_called()
    probe.assert_called_once_with("TV A", "film", content_id=None)


def test_cancel_after_direct_rejection_starts_zero_hls_encoders():
    window, work, _done = cast_worker(status="rejected", include_completion=True)
    first, second = window._test_sessions
    window._test_probe.side_effect = lambda *_args, **_kwargs: (
        window._dlna_cancel.set(), "rejected",
    )[1]

    with pytest.raises(streamer.StreamError, match="cancelled before the HLS fallback"):
        work()

    first.stop.assert_called_once_with("TV A", send_stop=False)
    first.start_transcode.assert_not_called()
    second.start_transcode.assert_not_called()
    assert window._test_streamer.Session.call_count == 1


@pytest.mark.parametrize("direct", [True, False])
def test_cast_entry_passes_cancel_event_to_receiver_readiness(direct):
    window, work, _done = cast_worker(
        status="accepted", cfg_extra={"direct": direct}, include_completion=True,
    )
    first, _second = window._test_sessions
    info = {"player_state": "PLAYING", "title": "film",
            "content_id": "http://192.168.1.10:8767/movie.m3u8"}
    with mock.patch.object(castctl, "info", return_value=info):
        selected, _media = work()

    assert selected is first
    start = first.start_direct if direct else first.start_transcode
    start.assert_called_once()
    assert start.call_args.kwargs["cancel"] is window._dlna_cancel


def test_nonzero_resume_selects_hls_before_issuing_load():
    work, first, _, probe, _ = cast_worker(status="accepted", offset=41.25)
    selected, _ = work()
    assert selected is first
    first.start_direct.assert_not_called()
    first.start_transcode.assert_called_once()
    new_args = first.start_transcode.call_args
    assert new_args.args[1] == 41.25
    assert new_args.kwargs["subs_file"] == Path("/captions.srt")
    assert new_args.kwargs["audio_track_index"] == -1
    assert new_args.kwargs["device"] == "TV A"
    probe.assert_not_called()


@pytest.mark.parametrize("fps, direct", [(30, True), (60, False)])
def test_plain_chromecast_uses_legacy_1080p_frame_rate_limit(fps, direct):
    work, session, _, _, _ = cast_worker(status="accepted", model="Chromecast", fps=fps)
    work()
    assert session.start_direct.called == direct
    assert session.start_transcode.called != direct


def test_receiver_acceptance_or_unknown_status_keeps_direct_cast():
    for status in ("accepted", "uncertain"):
        work, first, second, _, fake = cast_worker(status=status)
        selected, _ = work()
        assert selected is first
        first.stop.assert_not_called()
        second.start_transcode.assert_not_called()
        assert fake.Session.call_count == 1


def test_foreign_active_stream_blocks_auto_hls_and_never_sends_stop():
    """INV-003: Foreign playback must not trigger HLS fallback or Stop."""
    work, first, second, probe, fake = cast_worker(status="unimportant")
    probe.side_effect = direct_probe.ForeignPlayback("foreign stream")
    with pytest.raises(direct_probe.ForeignPlayback):
        work()
    first.stop.assert_called_once_with("TV A", send_stop=False)
    second.start_transcode.assert_not_called()
    assert fake.Session.call_count == 1


def test_unlearnable_media_never_turns_a_working_direct_cast_into_a_failure():
    """An extensionless file has no codec signature, but the receiver UUID still
    yields a key. Recording that half-identity used to raise ValueError *after*
    the receiver had accepted the stream, which stopped the working session."""
    work, first, second, _, fake = cast_worker(
        status="accepted", path="/film", cfg_extra={"device_uuid": "abc-123"})
    selected, _ = work()
    assert selected is first
    first.stop.assert_not_called()
    second.start_transcode.assert_not_called()
    assert fake.Session.call_count == 1


def test_handoff_probe_is_after_direct_command_and_before_success():
    source = main_window_methods()["_cast_path"]
    start = source.index("session.start_direct(")
    verify = source.index("direct_probe.verify_direct_start(")
    done = source.index("return session, media", verify)
    assert start < verify < done


@pytest.mark.parametrize("changed", [False, True])
def test_confirmed_cast_reuses_worker_subtitle_discovery(changed):
    w, work, done = cast_worker(
        status="accepted", cfg_extra={"subs": "auto"}, include_completion=True,
    )
    w._subs_cache = ("/old.mp4", "/old.srt")
    w._reset_ab_repeat = mock.Mock()
    result = work()
    w._resolve_subs.assert_called_once()
    if changed:
        w.cfg["preferred_subtitle_languages"] = ["fr"]

    # The next UI callback is a deliberate boundary: the cache must already
    # be seeded before any widget can request subtitle status.
    class StopAfterCache(Exception):
        pass

    w._update_embedded_choices = mock.Mock(side_effect=StopAfterCache)
    with mock.patch.object(reliability_metrics, "accept_attempt"):
        with pytest.raises(StopAfterCache):
            done(result)

    assert w._subs_cache == (("", None) if changed else (str(Path("/film.mp4")), str(Path("/captions.srt"))))
    w._resolve_subs.assert_called_once()


@pytest.mark.parametrize("state", ["PLAYING", "PAUSED", "BUFFERING"])
def test_handoff_rejects_same_title_replacement_with_different_identity(state):
    with pytest.raises(direct_probe.ForeignPlayback):
        direct_probe.verify_direct_start(
            "TV A", "Film", content_id="http://host/ours.mp4",
            get_info=lambda _: {"player_state": state, "title": "Film",
                                "content_id": "http://host/other.mp4"},
            pause=lambda _: pytest.fail("foreign content should abort immediately"),
        )


def test_handoff_requires_content_identity_even_if_title_matches():
    info = {"player_state": "PLAYING", "title": "Film"}
    assert direct_probe.classify(info, "Film", content_id="http://host/ours.mp4") == "uncertain"
    assert direct_probe.classify(info, "Film", content_id="") == "uncertain"
    info = {"player_state": "PLAYING", "content_id": "http://host/ours.mp4"}
    assert direct_probe.classify(info, "Film", content_id="http://host/ours.mp4") == "accepted"


def test_worker_passes_captured_identity_to_handoff_probe():
    work, first, _, probe, _ = cast_worker(status="accepted")
    first.state = SimpleNamespace(direct_content_id="http://host/ours.mp4")
    selected, _media = work()
    assert selected is first
    probe.assert_called_once_with("TV A", "film", content_id="http://host/ours.mp4")


def test_manual_master_eq_requires_encoder_instead_of_silent_direct_bypass():
    work, first, second, probe, _fake = cast_worker(cfg_extra={"strip_mode": "manual", "strip_bass": 4})
    selected, _media = work()
    assert selected is first
    first.start_direct.assert_not_called()
    probe.assert_not_called()
    first.start_transcode.assert_called_once()
    assert first.start_transcode.call_args.kwargs["master_strip"].strip_bass == 4
    second.start_transcode.assert_not_called()


def test_selected_picture_enhancement_probes_then_reaches_software_cast_encoder():
    filters = ("hqdn3d=1.5:1.0:2.0:1.5",)
    plan = picture_probe.EnhancementPlan(filters=filters)
    work, first, second, probe, _fake = cast_worker(
        cfg_extra={"picture_enhancement": "denoise"})
    with mock.patch.object(picture_probe, "enhancement_plan", return_value=plan) as check:
        selected, _media = work()
    assert selected is first
    check.assert_called_once_with("denoise", "ffmpeg")
    first.start_direct.assert_not_called()
    first.start_transcode.assert_called_once()
    assert first.start_transcode.call_args.kwargs["picture_enhancement_filters"] == filters
    probe.assert_not_called()


def test_unsupported_picture_enhancement_leaves_receiver_playback_untouched():
    work, first, second, probe, _fake = cast_worker(
        cfg_extra={"picture_enhancement": "sharpen"})
    plan = picture_probe.EnhancementPlan(reason="Enhancement graph unsupported; bypassed")
    with mock.patch.object(picture_probe, "enhancement_plan", return_value=plan):
        with pytest.raises(streamer.StreamPreparationError, match="choose Off"):
            work()
    first.start_direct.assert_not_called()
    first.start_transcode.assert_not_called()
    first.stop.assert_not_called()
    second.start_transcode.assert_not_called()
    probe.assert_not_called()
