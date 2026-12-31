"""The shipped Dialogue and Night defaults tame spikes and keep the stereo image (#10598)."""
from __future__ import annotations

import shutil
import subprocess
from types import SimpleNamespace
from unittest import mock

import pytest

import config_defaults
import dialogue_compressor as dc
import settings
import settings_catalog
import streamer

np = pytest.importorskip("numpy")
RATE = 48000
NEEDS_FFMPEG = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _shipped(profile):
    cfg = config_defaults.DEFAULTS
    audio = settings.AudioSettings.from_config(cfg)
    return streamer.audio_filters(profile, audio.gain, audio.loudness, streamer.dialogue_preset(audio))


def _run(stereo, chain):
    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(RATE), "-ac", "2", "-i", "-",
         "-af", ",".join(chain), "-f", "f32le", "-"],
        input=stereo.astype("<f4").tobytes(), capture_output=True, check=True, timeout=30)
    return np.frombuffer(done.stdout, dtype="<f4").reshape(-1, 2)


def _db(samples):
    return 20 * np.log10(np.sqrt(np.mean(samples ** 2)))


def test_every_source_of_the_default_agrees():
    values = dc.settings_for(dc.DEFAULT_PRESET)
    assert values == dc.clamp(dict(threshold_db=-28, ratio=5, attack_ms=5, release_ms=300, knee_db=6, makeup_db=7))
    assert config_defaults.DEFAULTS["compressor_preset"] == settings.AudioSettings().compressor_preset == dc.DEFAULT_PRESET
    shown = settings_catalog.host_setting_values({})
    assert shown["compressor_preset"] == dc.DEFAULT_PRESET
    for name, value in values.items():  # Custom starts from the default preset
        key = dc.config_key(name)
        assert config_defaults.DEFAULTS[key] == shown[key] == value


@NEEDS_FFMPEG
@pytest.mark.parametrize("profile", ["dialogue", "night"])
def test_a_sudden_loud_passage_stays_near_the_speech_level(profile):
    # Band-limited noise: speech level, an 18 dB jump (advert or gunfire), then speech again.
    spectrum = np.fft.rfft(np.random.default_rng(1).standard_normal(RATE * 9))
    hertz = np.fft.rfftfreq(RATE * 9, 1 / RATE)
    noise = np.fft.irfft(np.where((hertz > 150) & (hertz < 5000), spectrum, 0))
    noise /= np.sqrt(np.mean(noise ** 2))
    level = np.full(RATE * 9, 10 ** (-32 / 20))
    level[3 * RATE:6 * RATE] = 10 ** (-14 / 20)
    out = _run(np.column_stack([noise * level] * 2), _shipped(profile))
    speech, loud = _db(out[RATE:3 * RATE]), _db(out[4 * RATE:6 * RATE])
    onset, after = _db(out[3 * RATE:3 * RATE + RATE // 20]), _db(out[7 * RATE:])
    assert loud - speech < 5.0
    assert onset - loud < 2.0            # the first 50 ms is caught too
    assert abs(after - speech) < 1.0     # speech is back within a second
    assert speech > -32 + (6.0 if profile == "dialogue" else 2.0)  # lifted, not buried; Night is quieter overall
    assert np.max(np.abs(out)) <= 0.9    # the limiter ceiling holds


@NEEDS_FFMPEG
@pytest.mark.parametrize("profile", ["dialogue", "night"])
def test_a_loud_side_does_not_shift_the_stereo_image(profile):
    t = np.arange(2 * RATE) / RATE
    stereo = np.column_stack([10 ** (-10 / 20) * np.sin(2 * np.pi * 1000 * t),
                              10 ** (-30 / 20) * np.sin(2 * np.pi * 1300 * t)])
    out = _run(stereo, _shipped(profile))[RATE:]
    assert _db(out[:, 0]) - _db(out[:, 1]) == pytest.approx(20.0, abs=0.5)


@NEEDS_FFMPEG
@pytest.mark.parametrize("profile", ["dialogue", "night"])
def test_a_spike_in_one_channel_is_caught_like_one_in_both(profile):
    # Averaging the channels would under-read a one-sided spike and let it through.
    t = np.arange(4 * RATE) / RATE
    level = np.where(t < 2, 10 ** (-32 / 20), 10 ** (-14 / 20)) * np.sqrt(2)
    tone = np.sin(2 * np.pi * 1000 * t)
    quiet = 10 ** (-32 / 20) * np.sqrt(2) * np.sin(2 * np.pi * 1300 * t)

    def jump(right):
        left = _run(np.column_stack([tone * level, right]), _shipped(profile))[:, 0]
        return _db(left[3 * RATE:]) - _db(left[RATE:2 * RATE])

    assert jump(quiet) == pytest.approx(jump(tone * level), abs=0.5)


@pytest.mark.parametrize("preset", [dc.DEFAULT_PRESET, "legacy", "warm"])
def test_music_analysis_measures_the_chain_the_encoder_will_use(monkeypatch, preset):
    asked = []
    monkeypatch.setattr(streamer.loudness, "schedule_analysis",
                        lambda *_args, **kwargs: asked.append(kwargs["pre_filters"]))
    monkeypatch.setattr(streamer, "preferred_audio_track", lambda *_args: None)
    cfg = {**config_defaults.DEFAULTS, "music_autogain": True, "compressor_preset": preset}
    owner = SimpleNamespace(queue=("a.flac", "b.flac"))
    assert streamer.schedule_music_analysis("a.flac", SimpleNamespace(is_audio_only=True), None, owner, cfg)
    audio = settings.AudioSettings.from_config(cfg)
    encoder = tuple(streamer.audio_filters("dialogue", compressor=streamer.dialogue_preset(audio)))
    assert asked == [encoder, encoder]


@pytest.mark.parametrize("change,mode", [
    ({}, "direct"), ({"compressor_preset": "warm"}, "direct"), ({"audio": "dialogue"}, "transcode"),
    ({"strip_mode": "manual", "strip_bass": 4.0}, "transcode"),
])
def test_original_audio_still_plays_directly_whatever_the_preset(tmp_path, monkeypatch, change, mode):
    import cast_path
    cfg = {**config_defaults.DEFAULTS, "audio": "original", "direct": True, "subs": "off", **change}
    host = SimpleNamespace(
        cfg=cfg, busy=False, session=None, _local_video_path=None, _closing=False,
        _device=lambda: "Living Room", _device_host=lambda _device: "192.0.2.4", toast=mock.Mock(),
        _unload_local_video=mock.Mock(), local_playback=SimpleNamespace(stop=mock.Mock()),
        _preview_generation=0, _preview_pending=None, _preview_position=0.0, _finished_handled=False,
        _dlna_renderer=mock.Mock(return_value=None), _refresh_controls=mock.Mock(),
        _resolve_subs=mock.Mock(return_value=None), _media_cache={}, _portal_queue_display_names={},
        _force_transcode_once=False, _retry_in_flight=False, _preflight_ok=set())
    monkeypatch.setattr(cast_path, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cast_path.reliability_metrics, "start_attempt", mock.Mock())
    monkeypatch.setattr(cast_path.Async, "run", mock.Mock())
    cast_path.CastPathMixin._cast_path(host, tmp_path / "film.mkv")
    assert host._attempt_mode == mode
