"""Voices are told apart, numbered in order heard, and left off when unsure (#9950)."""
import hashlib
import itertools
import queue
import sys
import types
from types import SimpleNamespace

import pytest

import speaker_voices
import subtitle_asr
import subtitle_transcribe

SECOND = speaker_voices.RATE


def voices(*vectors):
    np = pytest.importorskip("numpy")
    heard = iter(vectors)
    return speaker_voices.Voices(lambda _samples: np.array(next(heard), dtype=float))


def test_voices_are_numbered_in_order_heard_and_recognised_again():
    who = voices((1, 0, 0), (0, 1, 0), (1, 0, 0), (0, 1, 0))
    assert [who.label([0.0] * 3 * SECOND) for _ in range(4)] == [0, 1, 0, 1]


def test_short_or_doubtful_cues_have_no_voice_and_open_none():
    who = voices((1, 0, 0), (0, 1, 0), (0.35, 0.9367, 0), (0, 0, 1))
    assert who.label([0.0] * SECOND) is None  # too short even to compare
    assert who.label([0.0] * 3 * SECOND) == 0
    assert who.label([0.0] * int(1.5 * SECOND)) is None  # unknown, but too short to add
    assert who.label([0.0] * 3 * SECOND) is None  # between the two voices thresholds: unsure
    assert who.label([0.0] * 3 * SECOND) == 1  # neither took a number


def test_ambiguous_speech_does_not_label_or_refine_either_voice():
    np = pytest.importorskip("numpy")
    who = voices((1, 0), (0, 1), (0.71, 0.70), (0, 1), (1, 0))
    sample = [0.0] * 3 * SECOND
    assert who.label(sample) == 0
    assert who.label(sample) == 1
    before = [v.copy() for v in who._sums]
    assert who.label(sample) is None
    assert all(np.array_equal(a, b) for a, b in zip(before, who._sums, strict=True))
    assert who.label(sample) == 1
    assert who.label(sample) == 0


def test_invalid_or_incompatible_model_output_does_not_take_a_voice_number():
    who = voices((float("nan"), 1), (0, 0), (float("inf"), 1),
                 (10, 0), (1, 0, 0), (2, 0), (0, 100))
    sample = [0.0] * 3 * SECOND
    assert [who.label(sample) for _ in range(7)] == [None, None, None, 0, None, 0, 1]


def test_a_failing_model_stops_colouring_but_not_the_transcript(capsys):
    def broken(_samples):
        raise RuntimeError("no")

    who = speaker_voices.Voices(broken)
    assert who.label([0.0] * 3 * SECOND) is None and who.label([0.0] * 3 * SECOND) is None
    assert capsys.readouterr().err.count("voice separation stopped") == 1


def test_cues_carry_the_voice_only_when_one_is_known():
    def segment(start, end, **extra):
        return SimpleNamespace(start=start, end=end, text="hello", avg_logprob=-0.1, **extra)

    who = SimpleNamespace(label=lambda _samples: 0)
    rows = list(subtitle_transcribe.cues(
        [segment(0.0, 3.0), segment(3.0, 6.0, no_speech_prob=0.9)], 10.0, "en",
        lambda s: subtitle_transcribe.voice_of(who, [0.0] * 6 * SECOND, s)))
    assert rows[0]["speaker"] == 0 and "speaker" not in rows[1]
    session = subtitle_asr.CueSession("film")
    for row in rows:
        assert session.accept("film", 0, subtitle_asr.Cue(**row))
    assert [c.speaker for c in session.cues] == [0, None]


def test_the_model_features_are_80_bins_per_10_ms_with_the_mean_removed():
    np = pytest.importorskip("numpy")
    noise = np.random.default_rng(0).standard_normal(SECOND).astype(np.float32) * 0.1
    banks = speaker_voices.features(noise)
    assert banks.shape == (98, 80) and abs(float(banks.mean(axis=0).max())) < 1e-4


def test_a_download_that_does_not_match_its_pin_is_not_kept(monkeypatch, tmp_path):
    def fetch(repo, name, *, revision, local_dir):
        assert revision == speaker_voices.REVISION and len(revision) == 40
        target = tmp_path / name
        target.write_bytes(b"not the model")
        return str(target)

    monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(hf_hub_download=fetch))
    with pytest.raises(ValueError):
        speaker_voices.download(str(tmp_path))
    assert not (tmp_path / speaker_voices.FILE).exists()
    (tmp_path / speaker_voices.FILE).write_bytes(b"tampered")
    assert speaker_voices.open_voices(str(tmp_path)) is None


def test_only_the_first_model_has_to_arrive(monkeypatch, tmp_path, capsys):
    fetched = []

    def download_model(name, output_dir, revision):
        fetched.append((name, len(revision)))
        if name != subtitle_transcribe.MODEL:
            raise OSError("offline")

    def offline(_folder):
        raise OSError("offline")

    monkeypatch.setitem(sys.modules, "faster_whisper",
                        types.SimpleNamespace(download_model=download_model))
    monkeypatch.setattr(speaker_voices, "download", offline)
    subtitle_transcribe.download(str(tmp_path))
    assert fetched == [("tiny", 40), ("base", 40)]
    assert capsys.readouterr().err.count("OSError: offline") == 2
    assert subtitle_transcribe.choose(str(tmp_path)) == str(tmp_path)  # an older install


def test_a_better_model_is_used_only_once_it_has_arrived_whole(monkeypatch, tmp_path):
    def download_model(name, output_dir, revision):
        target = tmp_path / "base"
        target.mkdir(exist_ok=True)
        (target / "model.bin").write_bytes(b"weights")

    with pytest.raises(ValueError):
        subtitle_transcribe._download_better(download_model, tmp_path / "base")
    assert subtitle_transcribe.choose(str(tmp_path)) == str(tmp_path)
    monkeypatch.setattr(subtitle_transcribe, "BETTER_SHA256", hashlib.sha256(b"weights").hexdigest())
    subtitle_transcribe._download_better(download_model, tmp_path / "base")
    monkeypatch.setattr(subtitle_transcribe, "BETTER_FREE_BYTES", 0)
    assert subtitle_transcribe.choose(str(tmp_path)) == str(tmp_path / "base")


def test_a_model_that_cannot_keep_ahead_gives_way_to_the_smaller_one(monkeypatch):
    chunks = iter([True, True, True, True, False])
    clock = itertools.count(0.0, 100.0)  # every chunk takes far longer than it lasts
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda *a: next(chunks))
    monkeypatch.setattr(subtitle_transcribe, "load", lambda _path: [0.0] * 1600)
    monkeypatch.setattr(subtitle_transcribe.time, "monotonic", lambda: next(clock))
    used = []

    def model(name):
        def transcribe(*_a, **_k):
            used.append(name)
            return [], SimpleNamespace(language="en", language_probability=1.0)

        return SimpleNamespace(transcribe=transcribe)

    subtitle_transcribe.run(model("base"), "film", 0.0, "ffmpeg", queue.Queue(),
                            smaller=lambda: model("tiny"))
    assert used == ["base", "base", "base", "tiny"]
