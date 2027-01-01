"""Child process that prepares one song for singing (#10196).

A process of its own keeps the models' memory out of SmoothCast and makes cancelling a kill.
``--download DIR`` fetches the models and tries them, only ever for the host's install button.
``--run`` reads one JSON order from stdin and prints a JSON object per step. It ends when stdin
closes, so nothing keeps working after SmoothCast itself has gone. Each finished step stays in the
order's own work folder: a song that was interrupted goes on from there.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import traceback

import karaoke_align
import karaoke_audio
import karaoke_document
import karaoke_melody
import model_files
from model_files import Pinned
import store
import subtitle_transcribe
import task_runtime

SEPARATOR = "csukuangfj/sherpa-onnx-spleeter-2stems"  # Deezer's Spleeter, code and weights MIT
SEPARATOR_REVISION = "7001ba316a615cacddb3f9ef3ec416661a277e26"
LISTENER = "csukuangfj/sherpa-onnx-omnilingual-asr-1600-languages-300M-ctc-int8-2025-11-12"  # Meta, Apache-2.0
LISTENER_REVISION = "6abf1ece20cd2308bdb7d13cd78ec1c44fa4c094"
WORDS = "Zoont/faster-whisper-large-v3-turbo-int8-ct2"  # OpenAI's Whisper large-v3-turbo, MIT
WORDS_REVISION = "846f74797293e5f605d509a6ab5395a1f2f2874e"
PITCH = "Scicom-intl/rmvpe-onnx"  # RMVPE for singing voices; the RVC project's weights, MIT
PITCH_REVISION = "df25b8a1296f183d0bd8ddabeb616f0dcbf26d54"
SPEECH = "speech"  # the word model's own folder: its files have common names
FILES = (
    Pinned(SEPARATOR, SEPARATOR_REVISION, "vocals.onnx",
     "bdc16ab6bf6117ddd4842c19e80e40e2be188fc555295064d424616b0224ac97"),
    Pinned(SEPARATOR, SEPARATOR_REVISION, "accompaniment.onnx",
     "671ace17acd3720674a2bc14de32ac6292453dec20d9eb0ba4255d4ad8e3d8c0"),
    Pinned(PITCH, PITCH_REVISION, "rmvpe.onnx",
     "648e1a7bf3795f39498841d35c2a100ab4997c045e7d5ed555b02aef0f3dfa32"),
    Pinned(LISTENER, LISTENER_REVISION, "model.int8.onnx",
     "e7c4e54ee4c4c47829cc6667d5d00ed8ea7bef1dcfeef0fce766f77752a2726c"),
    Pinned(LISTENER, LISTENER_REVISION, "tokens.txt",
     "a7a044c52cb29cbe8b0dc1953e92cefd4ca16b0ed968177b6beab21f9a7d0b31"),
    Pinned(WORDS, WORDS_REVISION, "model.bin",
     "7482f978f9493b93b3d0bf68a148a1a62ca02547e8ee981358ff8ef2de8a9418", SPEECH),
    Pinned(WORDS, WORDS_REVISION, "config.json",
     "27ec8ecb8ba05f3ac81522a7a035bd5ab19a5b567640bf68ccec90ded4fc1726", SPEECH),
    Pinned(WORDS, WORDS_REVISION, "tokenizer.json",
     "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd", SPEECH),
    Pinned(WORDS, WORDS_REVISION, "vocabulary.json",
     "697ee5a65726e46b4d294d1a243d98e1878f5d81caba17891b1c5ebab7a912a9", SPEECH),
    Pinned(WORDS, WORDS_REVISION, "preprocessor_config.json",
     "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711", SPEECH),
)
MUSIC = "music.m4a"  # the song without its voice
TEMPERATURES = (0.0, 0.5)  # one second try: the usual six can take longer than the song
MAX_SECONDS = 20 * 60.0  # longer is a concert or a film, not a song


class TooLong(Exception):
    pass


def emit(**row) -> None:
    print(json.dumps(row), flush=True)


def download(folder: Path) -> None:
    model_files.fetch(folder, FILES)
    check(folder)


def check(folder: Path) -> None:
    """A second of a plain tone through every model; raises when one cannot run here."""
    import numpy as np
    tone = np.sin(np.arange(karaoke_audio.VOICE_RATE, dtype=np.float32) / 12) * 0.1
    karaoke_align.hear(karaoke_audio.session(folder / "model.int8.onnx"), tone, [0], lambda _seconds: None)
    for name in ("vocals.onnx", "accompaniment.onnx"):
        model = karaoke_audio.session(folder / name)
        model.run(None, {model.get_inputs()[0].name:
                         np.zeros((2, 1, karaoke_audio.BLOCK, karaoke_audio.BINS), np.float32)})
    karaoke_melody.notes(karaoke_audio.session(folder / "rmvpe.onnx"), tone)
    listen(tone, folder / SPEECH, lambda _seconds: None)


def prepare(order: dict) -> dict:
    """The voice, its melody, the words and when each is sung."""
    work, models, length = Path(order["work"]), Path(order["models"]), float(order["length"] or 0)
    voice, steps = work / "voice.wav", store.Store(work / "steps.json", None)
    kept = steps.read()  # what an interrupted run had finished

    def heard(step: str):
        def tell(seconds: float) -> None:
            if seconds > MAX_SECONDS:
                raise TooLong
            emit(step=step, seconds=round(seconds, 1), length=length)
        return tell

    if not kept.get("voice"):
        emit(step="voice", seconds=0, length=length)
        karaoke_audio.separate(order["ffmpeg"], order["source"], models, voice,
                               work / MUSIC, heard("voice"))
        steps.update(lambda now: now.update(voice=True))
    samples = karaoke_audio.load(voice)
    length = len(samples) / karaoke_audio.VOICE_RATE

    melody = kept.get("melody")
    if melody is None or melody.get("by") != karaoke_document.MELODY:
        emit(step="melody", seconds=0, length=length)
        melody = karaoke_melody.melody(karaoke_audio.session(models / "rmvpe.onnx"), samples)
        steps.update(lambda now: now.update(melody=melody))

    rows = order["rows"]
    if not rows:
        rows = kept.get("words")
        if rows is None:
            emit(step="words", seconds=0, length=length)
            rows = listen(samples, models / SPEECH, heard("words"))
            steps.update(lambda now: now.update(words=rows))
    if not rows:
        return {"melody": melody, "placed": []}
    emit(step="timing", seconds=0, length=length)
    letters = karaoke_align.vocabulary(models / "tokens.txt")
    placed = karaoke_align.align(karaoke_audio.session(models / "model.int8.onnx"), samples, rows, letters,
                                 heard("timing"))
    return {"melody": melody, "placed": placed}


def listen(samples, folder: Path, report) -> list[str]:
    """What a speech model hears the voice sing, one row per phrase. It may be wrong or invented:
    only rows that the aligner then finds in the sound are ever shown."""
    from faster_whisper import WhisperModel
    model = WhisperModel(str(folder), device="cpu", compute_type="int8",
                         cpu_threads=karaoke_audio.THREADS, local_files_only=True)
    segments, _info = model.transcribe(samples, vad_filter=True, beam_size=1, temperature=TEMPERATURES,
                                       condition_on_previous_text=False, word_timestamps=True)
    rows = []
    for segment in segments:
        rows += [" ".join("".join(word["text"] for word in group).split())
                 for group in subtitle_transcribe.timed_groups(
                     [{"text": w.word, "start": w.start, "end": w.end} for w in segment.words or ()])]
        report(segment.end)
    return [row for row in rows if row]


def _die_with_parent() -> None:
    while sys.stdin.read(1):
        pass
    os._exit(1)


def main(argv: list[str]) -> int:
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    try:
        runtime = task_runtime.shared()
        if argv[:1] == ["--download"]:
            runtime.spawn_daemon("karaoke-parent", runtime.scope(), lambda _scope: _die_with_parent())
            subtitle_transcribe.keep_cache_beside(argv[1])
            download(Path(argv[1]))
            return 0
        order = json.loads(sys.stdin.readline())  # written by SmoothCast itself
        runtime.spawn_daemon("karaoke-parent", runtime.scope(), lambda _scope: _die_with_parent())
        if hasattr(os, "nice"):
            os.nice(10)  # playback and its encoder come first
        result = prepare(order)
        return 0 if store.Store(Path(order["work"]) / "result.json", None).write(result) else 1
    except TooLong:
        emit(failed="too_long")
        return 0
    except Exception:  # noqa: BLE001 - the parent reads an exit status and logs stderr
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
