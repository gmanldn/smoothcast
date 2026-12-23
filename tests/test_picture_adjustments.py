"""Pure SC-103 picture-adjustment validation and filter contracts."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import picture_adjustments


def test_neutral_settings_never_modify_video():
    assert picture_adjustments.filters({}) == []
    assert not picture_adjustments.active({})
    assert picture_adjustments.settings(None) == picture_adjustments.DEFAULTS


def test_adjustments_compose_without_shell_interpolation():
    cfg = {"picture_brightness": 0.2, "picture_contrast": 1.25,
           "picture_saturation": 0.8, "picture_hue": -45}
    assert picture_adjustments.filters(cfg) == [
        "eq=brightness=0.2:contrast=1.25:saturation=0.8",
        "hue=h=-45",
    ]
    assert picture_adjustments.active(cfg)


def test_invalid_values_fail_to_neutral_not_injected_into_filters():
    bad = ("1;rm -rf /", True, None, float("nan"), float("inf"),
           -float("inf"), 10**500)
    for key in picture_adjustments.DEFAULTS:
        for value in bad:
            assert picture_adjustments.validated(key, value) == picture_adjustments.DEFAULTS[key]
            assert picture_adjustments.filters({key: value}) == []


def test_bounds_are_inclusive_and_out_of_range_settings_are_rejected():
    for key, (low, high) in picture_adjustments.BOUNDS.items():
        assert picture_adjustments.validated(key, low) == low
        assert picture_adjustments.validated(key, high) == high
        assert picture_adjustments.validated(key, low - 1) == picture_adjustments.DEFAULTS[key]
        assert picture_adjustments.validated(key, high + 1) == picture_adjustments.DEFAULTS[key]


def test_brightness_and_hue_do_not_emit_unneeded_filters():
    assert picture_adjustments.filters({"picture_hue": 12}) == ["hue=h=12"]
    assert picture_adjustments.filters({"picture_brightness": -0.1}) == [
        "eq=brightness=-0.1:contrast=1:saturation=1"
    ]


def test_config_loader_rejects_malformed_picture_settings():
    import config_control
    defaults = picture_adjustments.DEFAULTS.copy()
    corrupted = {key: "bad" for key in defaults}
    assert config_control.sanitise_config(corrupted, defaults) == defaults
    expected = defaults | {"picture_brightness": 0.3, "picture_hue": 90.0}
    assert config_control.sanitise_config(expected, defaults) == expected


def test_per_film_preset_overrides_global_without_mutating_it():
    cfg = {
        "picture_brightness": 0.2,
        "picture_by_file": {
            "/films/a.mkv": {"picture_brightness": 0.4, "picture_contrast": 1.2},
            "/films/neutral.mkv": {
                "picture_brightness": 0.0, "picture_contrast": 1.0,
                "picture_saturation": 1.0, "picture_hue": 0.0,
            },
        },
    }
    assert picture_adjustments.for_path(cfg, "/films/a.mkv") == {
        "picture_brightness": 0.4, "picture_contrast": 1.2,
        "picture_saturation": 1.0, "picture_hue": 0.0,
    }
    assert picture_adjustments.for_path(cfg, "/films/b.mkv")["picture_brightness"] == 0.2
    assert not picture_adjustments.active(
        picture_adjustments.for_path(cfg, "/films/neutral.mkv"))
    assert picture_adjustments.for_path(cfg, None)["picture_brightness"] == 0.2


def test_per_film_preset_rejects_hostile_values_and_missing_distribution():
    cfg = {"picture_by_file": {"/films/a.mkv": {
        "picture_brightness": "bogus", "picture_hue": 999,
    }}}
    assert picture_adjustments.for_path(cfg, "/films/a.mkv") == picture_adjustments.DEFAULTS
    assert picture_adjustments.for_path("/not-a-mapping", "/films/a.mkv") == picture_adjustments.DEFAULTS


def test_config_loader_bounds_per_film_presets():
    import config_control
    defaults = {"picture_by_file": {}}
    cfg = config_control.sanitise_config({
        "picture_by_file": {
            "/films/a.mkv": {"picture_brightness": 0.25, "picture_hue": "bad"},
            "/films/empty.mkv": {},
            "x" * 5000: {"picture_contrast": 1.1},
            7: {"picture_contrast": 1.1},
        },
    }, defaults)
    assert cfg["picture_by_file"] == {
        "/films/a.mkv": {"picture_brightness": 0.25, "picture_hue": 0.0},
    }


def test_transcode_filter_precedes_subtitle_overlay_and_handles_bitmap():
    import streamer
    config = {"picture_brightness": 0.1}
    args = streamer.Session()._filter_args(
        True, Path("/tmp/subs.srt"), True, 1.0,
        picture_config=config,
    )
    assert args[0] == "-vf"
    assert args[1].startswith("eq=brightness=0.1:contrast=1:saturation=1,")
    assert args[1].index("eq=") < args[1].index("subtitles=")
    bitmap = streamer.Session()._filter_args(
        True, None, True, 1.0, embedded_subtitle_index=0,
        embedded_bitmap=True, picture_config=config,
    )
    assert bitmap[0] == "-filter_complex"
    assert bitmap[1].index("eq=") < bitmap[1].index("overlay=")


def test_cast_uses_per_film_picture_settings_and_transcodes(tmp_path):
    import cast_path
    import config_defaults

    media_path = tmp_path / "film.mkv"
    cfg = config_defaults.DEFAULTS.copy()
    cfg.update({
        "audio": "original", "direct": True, "subs": "off",
        "picture_by_file": {str(media_path): {"picture_brightness": 0.25}},
    })
    host = SimpleNamespace(
        cfg=cfg, busy=False, session=None, _local_video_path=None,
        _device=lambda: "Living Room", _device_host=lambda _device: "192.0.2.4",
        toast=mock.Mock(), _unload_local_video=mock.Mock(),
        local_playback=SimpleNamespace(stop=mock.Mock()), _preview_generation=0,
        _preview_pending=None, _preview_position=0.0, _finished_handled=False,
        _dlna_renderer=mock.Mock(return_value=None), _refresh_controls=mock.Mock(),
        _resolve_subs=mock.Mock(return_value=None), _media_cache={},
        _portal_queue_display_names={}, _force_transcode_once=False,
        _retry_in_flight=False, _preflight_ok=set(), _closing=False,
    )
    jobs = []
    session = mock.Mock()
    media = SimpleNamespace(
        path=media_path, duration=120.0, width=1920, height=1080, fps=24.0,
        vcodec="h264", pix_fmt="yuv420p", acodec="aac", audio_streams=[],
        video_stream_index=0,
    )

    with mock.patch.object(cast_path, "CONFIG_DIR", tmp_path), \
         mock.patch.object(cast_path.reliability_metrics, "start_attempt"), \
         mock.patch.object(cast_path.receiver_memory, "ReceiverMemory", return_value=mock.Mock()), \
         mock.patch.object(cast_path.Async, "run",
                           side_effect=lambda work, done=None, failed=None, **_kw:
                           jobs.append((work, done, failed))):
        cast_path.CastPathMixin._cast_path(host, media_path)
        assert host._attempt_mode == "transcode"
        work = jobs.pop()[0]
        with mock.patch.object(cast_path.queue_metadata, "media_for_cast",
                               return_value=(media, None)), \
             mock.patch.object(cast_path.streamer, "require_compatible_ffmpeg"), \
             mock.patch.object(cast_path.hdr_tonemap, "require_available"), \
             mock.patch.object(cast_path.streamer, "audio_cast_options",
                               return_value=(None, False)), \
             mock.patch.object(cast_path.streamer, "schedule_music_analysis",
                               return_value=False), \
             mock.patch.object(cast_path.preflight, "fingerprint", return_value="safe"), \
             mock.patch.object(cast_path.preflight, "check_media"), \
             mock.patch.object(cast_path.streamer, "Session", return_value=session), \
             mock.patch.object(cast_path.queue_metadata, "media_title", return_value="Film"), \
             mock.patch.object(cast_path.receiver_memory, "receiver_key", return_value=""), \
             mock.patch.object(cast_path.receiver_memory, "media_signature", return_value=""), \
             mock.patch.object(cast_path.capability_gate, "direct_allowed",
                               return_value=(True, "")), \
             mock.patch.object(cast_path.receiver_memory, "should_try_direct",
                               return_value=False):
            work()

    expected = picture_adjustments.for_path(cfg, media_path)
    assert session.start_transcode.call_args.kwargs["picture_config"] == expected


def test_restart_passes_the_selected_film_picture_settings(tmp_path):
    import cast_session
    import config_defaults

    media_path = Path("/films/film.mkv")
    cfg = config_defaults.DEFAULTS.copy()
    cfg["picture_by_file"] = {
        str(media_path): {"picture_brightness": 0.3, "picture_hue": 15},
    }
    session = mock.Mock()
    session.mode = "transcode"
    session.state = SimpleNamespace(
        file=str(media_path), title="Film", speed=1.0,
        audio_track_index=-1, aspect_mode="original",
    )
    host = cast_session.SessionMixin()
    host.cfg = cfg
    host.session = session
    host.external = False
    host.media = SimpleNamespace(path=media_path, duration=120.0)
    host.device_state = "PLAYING"
    host.tracker = SimpleNamespace(known=False, playing=True)
    host._refresh_controls = mock.Mock()
    host._device = mock.Mock(return_value="Living Room")
    host._device_host = mock.Mock(return_value="192.0.2.4")
    jobs = []
    captions = SimpleNamespace(external=None, burn=False, embedded_index=None, delay_ms=0)

    with mock.patch.object(cast_session.Async, "run",
                           side_effect=lambda work, done=None, failed=None, **_kw:
                           jobs.append((work, done, failed))), \
         mock.patch.object(cast_session.subtitle_restart, "validate_restart",
                           return_value=captions), \
         mock.patch.object(cast_session.streamer, "require_compatible_ffmpeg"), \
         mock.patch.object(cast_session.low_end_policy, "effective_quality",
                           return_value="balanced"):
        cast_session.SessionMixin._restart_at(host, session, 42.0)
        work = jobs.pop()[0]
        work()

    expected = picture_adjustments.for_path(cfg, media_path)
    assert session.start_transcode.call_args.kwargs["picture_config"] == expected
