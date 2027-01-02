"""The default compressor must not refuse audio sampled at 40 kHz or lower (#8898)."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import streamer


@pytest.mark.parametrize("profile", ["dialogue", "night"])
@pytest.mark.parametrize("rate", [8000, 16000, 22050, 32000, 40000])
def test_ffmpeg_runs_the_compressor_on_low_rate_audio(profile, rate):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    chain = streamer._rate_safe(streamer.audio_filters(profile, 3.0), rate)
    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"anoisesrc=r={rate}:d=0.5",
         "-af", ",".join(chain), "-f", "null", "-"], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


def test_only_known_low_rates_are_resampled():
    night = streamer.audio_filters("night", 3.0)  # one band has no crossover to protect
    assert streamer._rate_safe(night, 8000) == night
    chain = streamer.audio_filters("dialogue", 3.0)
    assert streamer._rate_safe(chain, 44100) == chain
    assert streamer._rate_safe(chain, 48000) == chain
    assert streamer._rate_safe(chain, 0) == chain
    assert streamer._rate_safe(chain, 40000) == [chain[0], "aresample=48000", *chain[1:]]
    assert streamer._rate_safe(["alimiter"], 8000) == ["alimiter"]


def _cast_chain(tmp_path, monkeypatch, measured=None, **cast):
    """The -af chain a real cast of a 16 kHz file hands to FFmpeg."""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("ffmpeg not installed")
    source = tmp_path / "speech.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "sine=sample_rate=16000:duration=1", str(source)], check=True, timeout=30)
    media = streamer.ffprobe(source)
    assert media.audio_streams[0].sample_rate == 16000
    if measured is not None:
        key = streamer._volume_cache_key(str(media.path), 60, 0)
        monkeypatch.setitem(streamer._VOLUME_CACHE, key, measured)
    for name, value in (("ROOT", tmp_path), ("SESSION_FILE", tmp_path / "session.json"),
                        ("PROGRESS_FILE", tmp_path / "progress.log"),
                        ("FFMPEG_LOG", tmp_path / "ffmpeg.log"),
                        ("require_compatible_ffmpeg", lambda: None)):
        monkeypatch.setattr(streamer, name, value)
    monkeypatch.setattr(streamer.cache_privacy, "ensure_private_directory", lambda _path: None)
    monkeypatch.setattr(streamer.process_priority, "launch_kwargs", lambda _low: {})
    monkeypatch.setattr(streamer.process_priority, "lower", lambda *_args: None)
    monkeypatch.setattr(streamer.process_identity, "start_time", lambda _pid: 1.0)

    class FakeProcess:
        pid = 123
        returncode = None

        def poll(self):
            return None

    captured = []
    monkeypatch.setattr(streamer.subprocess, "Popen",
                        lambda args, **_kwargs: captured.append(args) or FakeProcess())
    session = streamer.Session(port=48123)
    for name in ("_start_server", "_start_sampler", "_await_receiver"):
        monkeypatch.setattr(session, name, lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session, "_wait_for_segments", lambda _timeout: True)
    session.start_transcode(media, 0, device="fixture", quality="balanced",
                            audio_profile=cast.pop("audio_profile", "dialogue"),
                            subs_file=None, burn_subs=False, title="Speech", **cast)
    return captured[0][captured[0].index("-af") + 1]


def test_cast_of_a_16khz_file_resamples_ahead_of_the_compressor(tmp_path, monkeypatch):
    assert _cast_chain(tmp_path, monkeypatch).startswith("aresample=48000,mcompand=")


@pytest.mark.parametrize("profile", ["dialogue", "night"])
def test_cast_gets_no_boost_even_with_a_cached_quiet_measurement(tmp_path, monkeypatch, profile):
    chain = _cast_chain(tmp_path, monkeypatch, measured=-40.0, audio_profile=profile)
    assert "volume=" not in chain


def test_cast_applies_exactly_the_manual_gain(tmp_path, monkeypatch):
    chain = _cast_chain(tmp_path, monkeypatch, measured=-40.0, audio_gain_db=4.0)
    assert [part for part in chain.split(",") if part.startswith("volume=")] == ["volume=4dB"]
