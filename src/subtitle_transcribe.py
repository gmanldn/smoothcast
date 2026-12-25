"""Child process: local speech-to-text of one film's audio (#8530).

A separate process keeps the model's memory out of the daemon and makes
cancelling a kill. ``--download DIR`` fetches the model and ``--check DIR``
proves it can transcribe (only ever run by the host's install control); ``--run DIR SOURCE START FFMPEG`` prints one JSON
object per cue. It reads ``pos N`` lines on stdin, stays at most ``AHEAD``
seconds in front of playback and exits when the lines stop.
"""
from __future__ import annotations

import json
import math
import os
import pathlib
import queue
import subprocess
import sys
import tempfile
import traceback
import wave

import task_runtime

MODEL = "tiny"
CHUNK = 20.0
AHEAD = 90.0
IDLE_EXIT = 30.0


def emit(**row) -> None:
    print(json.dumps(row), flush=True)


def extract(ffmpeg: str, source: str, start: float, target: str) -> bool:
    """One chunk of the first audio stream as 16 kHz mono; False at the end of the film."""
    done = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{CHUNK:g}",
         "-i", source, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
         "-f", "wav", target],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=120, check=False)
    return done.returncode == 0 and os.path.getsize(target) > 3200  # over 0.1 s of samples


def load(path: str):
    """The samples of a 16 kHz mono 16-bit WAV as float32.

    Passing an array keeps faster-whisper from decoding through PyAV, whose
    newer releases reject the arguments it passes.
    """
    import numpy
    with wave.open(path, "rb") as audio:
        frames = audio.readframes(audio.getnframes())
    return numpy.frombuffer(frames, dtype="<i2").astype(numpy.float32) / 32768.0


def check(model) -> None:
    """One second of silence through the same path as a film; raises if it cannot."""
    with tempfile.TemporaryDirectory(prefix="sc-asr-") as folder:
        path = str(pathlib.Path(folder) / "check.wav")
        with wave.open(path, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(bytes(32000))
        segments, _info = model.transcribe(load(path), language="en", vad_filter=False, beam_size=1,
                                           condition_on_previous_text=False)
        list(segments)  # recognition is lazy


def cues(segments, offset: float, language: str):
    for segment in segments:
        start = offset + float(segment.start)
        yield {"start": start, "end": min(offset + float(segment.end), start + 14.9),
               "text": segment.text.strip(), "language": language,
               "confidence": math.exp(min(0.0, float(segment.avg_logprob)))}


def run(model, source: str, start: float, ffmpeg: str, positions: "queue.Queue[float | None]") -> None:
    position, language = start, None
    with tempfile.TemporaryDirectory(prefix="sc-asr-") as folder:
        wav = str(pathlib.Path(folder) / "chunk.wav")
        at = start
        while True:
            while at - position > AHEAD or not positions.empty():
                try:
                    latest = positions.get(timeout=IDLE_EXIT)
                except queue.Empty:
                    return  # nobody is watching any more
                if latest is None:
                    return
                position = latest
            at = max(at, position)  # a seek forward skips what nobody will hear
            if not extract(ffmpeg, source, at, wav):
                emit(finished=True)
                return
            segments, info = model.transcribe(load(wav), language=language, vad_filter=True, beam_size=1,
                                              condition_on_previous_text=False)
            if language is None and info.language_probability >= 0.5:
                language = info.language
            for cue in cues(segments, at, info.language):
                emit(cue=cue)
            at += CHUNK
            emit(done=at)


def _read_positions(positions: "queue.Queue[float | None]") -> None:
    for line in sys.stdin:
        parts = line.split()
        if len(parts) == 2 and parts[0] == "pos":
            try:
                positions.put(float(parts[1]))
            except ValueError:
                pass
    positions.put(None)


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["--download"]:
            from faster_whisper import download_model
            download_model(MODEL, output_dir=argv[1])
            return 0
        checking = argv[:1] == ["--check"]
        folder = argv[1]
        if hasattr(os, "nice"):
            os.nice(10)  # playback and its encoder come first
        from faster_whisper import WhisperModel
        model = WhisperModel(folder, device="cpu", compute_type="int8", cpu_threads=2,
                             local_files_only=True)
        if checking:
            check(model)
            return 0
        source, start, ffmpeg = argv[2:5]
        positions: "queue.Queue[float | None]" = queue.Queue()
        runtime = task_runtime.shared()
        runtime.spawn_daemon("speech-positions", runtime.scope(), lambda _scope: _read_positions(positions))
        run(model, source, float(start), ffmpeg, positions)
        return 0
    except Exception as exc:  # noqa: BLE001 - the parent reads an exit status and logs stderr
        traceback.print_exc()
        print(f"transcription failed: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
