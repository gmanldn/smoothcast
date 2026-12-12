"""#5603: a headless cast starts at the tier the machine's own measurement supports.

The desktop path asks ``low_end_policy.effective_quality``; the daemon passed the
configured quality straight to the encoder. A measurement may only lower the start;
a missing one must never pin every install to the lightest tier, and a manual
choice always wins.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402
import config_defaults  # noqa: E402
import low_end_policy  # noqa: E402


class Session:
    mode = "transcode"
    used_software_fallback = False

    def __init__(self, log):
        self.log = log

    def start_transcode(self, *args, **kwargs):
        self.log.append(kwargs["quality"])

    def stop(self, device, *, send_stop=True):
        return True


def start_quality(monkeypatch, tmp_path, *, speed, audio_only=False, **cfg):
    monkeypatch.setattr(low_end_policy, "state_path", lambda: tmp_path / "probe.json")
    monkeypatch.setattr(low_end_policy, "machine_key", lambda: "this-machine")
    if speed is not None:
        assert low_end_policy.persist(speed)
    log = []
    port = cast_receiver_port.CastReceiverPort(
        "127.0.0.1:1", cfg={**config_defaults.DEFAULTS, **cfg}, session_factory=lambda: Session(log))
    monkeypatch.setattr(port, "_connect", lambda: "dev")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe",
                        lambda path: SimpleNamespace(fps=30.0, is_audio_only=audio_only))
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
    assert port.load("a.mp4")
    return log[0]


def test_a_slow_measurement_starts_the_lighter_tier(monkeypatch, tmp_path):
    assert start_quality(monkeypatch, tmp_path, speed=20.0, quality_auto=True, quality="high") == "saver"


def test_a_fast_measurement_starts_balanced(monkeypatch, tmp_path):
    assert start_quality(monkeypatch, tmp_path, speed=200.0, quality_auto=True, quality="high") == "balanced"


def test_no_measurement_keeps_the_configured_tier(monkeypatch, tmp_path):
    assert start_quality(monkeypatch, tmp_path, speed=None, quality_auto=True, quality="high") == "high"
    assert start_quality(monkeypatch, tmp_path, speed=None, quality_auto=True, quality="balanced") == "balanced"


@pytest.mark.parametrize("manual", ["high", "balanced", "saver"])
def test_a_manual_choice_wins_over_any_measurement(monkeypatch, tmp_path, manual):
    assert start_quality(monkeypatch, tmp_path, speed=20.0, quality_auto=False, quality=manual) == manual


def test_audio_only_media_keeps_the_configured_tier(monkeypatch, tmp_path):
    assert start_quality(monkeypatch, tmp_path, speed=20.0, audio_only=True,
                         quality_auto=True, quality="high") == "high"
