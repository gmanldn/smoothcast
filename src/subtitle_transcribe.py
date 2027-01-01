"""Child process: local speech-to-text of one film's audio (#8530).

A separate process keeps the model's memory out of the daemon and makes
cancelling a kill. ``--download DIR`` fetches the models (the small ``tiny`` one
in ``DIR``, then, if it can, the more accurate ``base`` one in ``DIR/base`` and
the one that tells speakers apart) and ``--check DIR``
proves it can transcribe (only ever run by the host's install control); ``--run DIR SOURCE START FFMPEG [SOUND]`` prints one JSON
object per cue: from ``START`` (or
where playback has got to) to the end of the film, then whatever that left out,
so a finished transcript covers the whole film. It reads ``pos N`` lines on stdin, stays at most ``AHEAD``
seconds in front of playback and exits when the lines stop; an ``all`` line lifts
that limit so the rest of the film is read (``limit``
puts it back), until
the lines have stopped for ``WHOLE_IDLE_EXIT``.
"""
from __future__ import annotations

import functools
import json
import math
import os
import pathlib
import queue
import subprocess
import sys
import tempfile
import time
import traceback
import wave

import model_files
import speaker_voices
import speech_models
import spoken_language
import subtitle_asr
import subtitle_lines
import task_runtime

MODEL = "tiny"  # in the install folder itself, where older installs have it
MODEL_REVISION = "d90ca5fe260221311c53c58e660288d3deb8d356"
# The default once fetched. Both are Systran's CTranslate2 Whisper conversions, MIT licensed.
BETTER = "base"
BETTER_REVISION = "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"
BETTER_SHA256 = "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"  # model.bin
BETTER_FREE_BYTES = 900 * 1024 * 1024  # below this the smaller model leaves playback more room
SLOWEST = 1.2  # seconds of film per second of work; under it twice running, use the smaller model
CHUNK = 20.0
RATE = 16000
CUT_WINDOW = 6.0  # a full chunk ends at its quietest tenth of a second in this tail
SHORT_CHUNK = 10.0  # used until the transcript is this far ahead, so lines arrive while still spoken
SHORT_CUT_WINDOW = 4.0
AHEAD = 90.0
SLIVER = 0.2  # an unread part shorter than this holds no words
SILENT = 0.001  # -60 dB: a soundtrack that never gets louder holds nothing to hear
IDLE_EXIT = 30.0
WHOLE_IDLE_EXIT = 600.0  # whole-film reading ends this long after the page last asked


def emit(**row) -> None:
    print(json.dumps(row), flush=True)


def extract(ffmpeg: str, source: str, start: float, target: str, seconds: float, sound: int = 0) -> bool:
    """One chunk of the soundtrack numbered ``sound`` as 16 kHz mono; False at the end of the film.

    Raises ``subprocess.CalledProcessError`` when ffmpeg fails, which includes a
    file with no audio stream: neither is a completed transcript.
    """
    done = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{seconds:g}",
         "-i", source, "-map", f"0:a:{sound}", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
         "-f", "wav", target],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        timeout=120, check=False)
    done.check_returncode()
    return os.path.getsize(target) > 3200  # over 0.1 s of samples


def load(path: str):
    """The samples of a 16 kHz mono 16-bit WAV as float32.

    Passing an array keeps faster-whisper from decoding through PyAV, whose
    newer releases reject the arguments it passes.
    """
    import numpy
    with wave.open(path, "rb") as audio:
        frames = audio.readframes(audio.getnframes())
    return numpy.frombuffer(frames, dtype="<i2").astype(numpy.float32) / 32768.0


def download(folder: str) -> None:
    """The host's install. Only the first model has to arrive."""
    from faster_whisper import download_model
    download_model(MODEL, output_dir=folder, revision=MODEL_REVISION)
    better = pathlib.Path(folder) / BETTER
    for optional in (lambda: _download_better(download_model, better),
                     lambda: speaker_voices.download(folder)):
        try:
            optional()
        except Exception:  # noqa: BLE001 - offline or full disk: the transcript still works
            traceback.print_exc()


def _download_better(download_model, target: pathlib.Path) -> None:
    download_model(BETTER, output_dir=str(target), revision=BETTER_REVISION)
    if model_files.digest(target / "model.bin") != BETTER_SHA256:
        (target / "model.bin").unlink()
        raise ValueError("speech model does not match its pinned SHA-256")
    (target / "ready").write_text(BETTER_REVISION, encoding="utf-8")


def choose(folder: str) -> str:
    """The better model if it arrived whole and memory allows, else the folder's own."""
    better = pathlib.Path(folder) / BETTER
    if not (better / "ready").is_file():
        return folder
    try:
        import psutil
        if psutil.virtual_memory().available < BETTER_FREE_BYTES:
            return folder
    except ImportError:
        pass
    return str(better)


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


def voice_of(voices, samples, segment) -> "int | None":
    """Who is speaking in one recognised segment of this chunk; None when unsure."""
    if (voices is None or getattr(segment, "no_speech_prob", 0.0) > 0.5
            or math.exp(min(0.0, float(segment.avg_logprob))) < subtitle_asr.MIN_CONFIDENCE):
        return None  # a dropped or doubtful line must not take up a voice number
    words = getattr(segment, "words", None)
    start, end = ((words[0].start, words[-1].end) if words else (segment.start, segment.end))
    return voices.label(samples[max(0, int(start * RATE)):int(end * RATE)])


def word_spans(segment):
    """Union of recognised word intervals, or None when timing is unavailable."""
    words = getattr(segment, "words", None)
    if not words:
        return None
    try:
        spans = [(float(word.start), float(word.end)) for word in words]
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None
    if any(not math.isfinite(a) or not math.isfinite(b) or b <= a for a, b in spans):
        return None
    merged = []
    for first, last in sorted(spans):
        if merged and first <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(last, merged[-1][1]))
        else:
            merged.append((first, last))
    return merged


def recognised_words(segment, offset: float, confidence: float):
    """Keep real model timestamps only where word and segment evidence agree."""
    if (not math.isfinite(confidence) or confidence < subtitle_asr.MIN_WORD_SEGMENT_CONFIDENCE
            or not 0 <= getattr(segment, "no_speech_prob", 1.0) <= subtitle_asr.MAX_WORD_NO_SPEECH):
        return None
    words = getattr(segment, "words", None)
    if not words or len(words) > subtitle_asr.MAX_TIMED_WORDS:
        return None
    try:
        timing = [{"text": w.word, "start": offset + float(w.start),
                   "end": offset + float(w.end), "probability": float(w.probability)} for w in words]
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None
    if any(w["end"] - w["start"] > subtitle_lines.SECONDS for w in timing):
        return None
    return subtitle_asr.validated_words(timing, segment.text, offset + float(segment.start),
                                       offset + float(segment.end))


def timed_groups(words):
    """Split at actual word edges and long pauses, not equal-duration slices."""
    group = []
    for word in words:
        if group and (word["end"] - group[0]["start"] > subtitle_lines.SECONDS
                      or word["start"] - group[-1]["end"] > 1.5
                      or len(text := "".join(w["text"] for w in [*group, word])) > subtitle_lines.longest(text)):
            yield group
            group = []
        group.append(word)
    if group:
        yield group


def cues(segments, offset: float, language: str, label=None):
    """Recognised segments in film time, long ones split at words so none is cut off."""
    for segment in segments:
        speaker = label(segment) if label else None
        logprob = float(segment.avg_logprob)
        confidence = math.exp(min(0.0, logprob)) if math.isfinite(logprob) else 0.0
        timing = recognised_words(segment, offset, confidence)
        if timing:
            for group in timed_groups(timing):
                cue = {"start": group[0]["start"], "end": group[-1]["end"],
                       "text": " ".join("".join(w["text"] for w in group).split()),
                       "language": language, "confidence": confidence,
                       "speech_seconds": sum(w["end"] - w["start"] for w in group),
                       "word_timing": group}
                if speaker is not None:
                    cue["speaker"] = speaker
                yield cue
            continue
        spans = word_spans(segment)
        start, end = offset + float(segment.start), offset + float(segment.end)
        texts = subtitle_lines.parts(segment.text, end - start)
        step = (end - start) / len(texts)
        for part, text in enumerate(texts):
            at = start + part * step
            cue = {"start": at, "end": min(at + step, at + 14.9),
                   "text": text,
                   "language": language,
                   "confidence": confidence}
            if spans is not None:
                cue["speech_seconds"] = sum(max(0.0, min(b + offset, cue["end"]) - max(a + offset, at))
                                            for a, b in spans)
            if speaker is not None:
                cue["speaker"] = speaker
            yield cue


def silence_cut(samples, window: float = CUT_WINDOW) -> int:
    """Where to end a full chunk so that the boundary does not fall inside a word."""
    frame = RATE // 10
    first = len(samples) - int(window * RATE)
    tail = samples[first:first + (len(samples) - first) // frame * frame].reshape(-1, frame)
    energy = (tail ** 2).mean(axis=1)
    quietest = len(energy) - 1 - int(energy[::-1].argmin())  # the latest of equals
    return first + quietest * frame + frame // 2


def cut(unread: list, first: float, last: float) -> None:
    """Take ``first``..``last`` out of the unread parts of the film; slivers are dropped."""
    unread[:] = [[a, b] for start, end in unread
                 for a, b in ((start, min(end, first)), (max(start, last), end)) if b - a >= SLIVER]


def pick(unread: list, start: float, position: float) -> "tuple[float, float, bool]":
    """What to read next: (from, to, whether it is a part left out earlier).

    Ahead of playback first. Parts left out come after the end of the film, the one
    playback is in before the others."""
    for first, last in unread:
        if first >= start and last > position:
            return max(first, position), last, False
    for first, last in unread:
        if first < position < last:
            return position, last, True
    return unread[0][0], unread[0][1], True


def run(model, source: str, start: float, ffmpeg: str, positions: "queue.Queue[float | None]",
        voices: "speaker_voices.Voices | None" = None, smaller=None, sound: int = 0,
        language: "str | None" = None, joined: bool = False, surest: float = 0.0) -> None:
    """``surest``: lines the model is less sure of are left out; not those of the ``smaller`` one. ``joined``: all before ``start`` was read earlier. ``smaller()`` loads a quicker model, used once ``model`` cannot keep ahead. ``language``: when somebody said it."""
    position, ahead, silent = start, AHEAD, None  # silent: until some sound has been measured
    heard, slow, warm, ear = time.monotonic(), 0, False, spoken_language.Ear(language)
    read = functools.partial(extract, sound=sound) if sound else extract
    with tempfile.TemporaryDirectory(prefix="sc-asr-") as folder:
        wav = str(pathlib.Path(folder) / "chunk.wav")
        unread = [[a, b] for a, b in ((start if joined else 0.0, start), (start, math.inf)) if b - a >= SLIVER]
        while unread or (unread := ear.end()):
            # What has already played, loading included, is not waited for: it is read later.
            at, last, earlier = pick(unread, start, position)
            if at - position > ahead or not positions.empty():
                try:
                    latest = positions.get(timeout=IDLE_EXIT)
                except queue.Empty:
                    return  # nobody is watching any more
                if latest is None:
                    return
                if math.isinf(latest):
                    ahead = math.inf if latest > 0 else AHEAD  # "all" or "limit"
                else:
                    position = latest
                    heard = time.monotonic()
                continue
            if (ahead == math.inf or earlier) and time.monotonic() - heard > WHOLE_IDLE_EXIT:
                return  # the page has long gone
            # A full chunk takes long enough to transcribe that playback would overtake a small lead.
            wanted, window = ((SHORT_CHUNK, SHORT_CUT_WINDOW)
                              if not earlier and (at == start or at - position < SHORT_CHUNK)
                              else (CHUNK, CUT_WINDOW))
            whole = wanted <= last - at  # not cut short by a part already read
            wanted = min(wanted, last - at)
            chunk_began = time.monotonic()
            try:
                found = read(ffmpeg, source, at, wav, wanted)
            except subprocess.CalledProcessError as exc:
                detail = (exc.stderr or b"").decode("utf-8", "replace")
                emit(failed="no_audio" if "matches no streams" in detail else "extract",
                     detail=detail[-2000:])
                return
            if not found:  # nothing there: past the end of the audio
                cut(unread, at, last)
                if last == math.inf and unread:
                    emit(ended=True)
                continue
            samples, length = load(wav), wanted
            if silent is not False and hasattr(samples, "max"):
                silent = bool(abs(samples).max() < SILENT)
            if whole and len(samples) >= (wanted - 0.5) * RATE:  # not the short last chunk
                end = silence_cut(samples, window)
                samples, length = samples[:end], end / RATE
            began = time.monotonic()  # word times keep a line where it is spoken, not stretched over the pauses
            hear = functools.partial(model.transcribe, samples, vad_filter=True, beam_size=1,
                                     condition_on_previous_text=False, word_timestamps=True)
            segments, info = hear(language=ear.language)
            if (spoken := ear.piece(info, full=wanted >= CHUNK)) != info.language:
                began, (segments, info) = time.monotonic(), hear(language=spoken)  # no word of it was read yet
            for cue in cues(segments, at, info.language, functools.partial(voice_of, voices, samples)):
                if cue["confidence"] >= surest:
                    emit(cue=cue)
                    ear.line(cue)
            cut(unread, at, at + length)
            unread[:] = sorted(unread + ear.read(at, at + length))
            actual = min(length, len(samples) / RATE)  # what was decoded, never the length asked for
            if actual > 0:
                emit(analysis={"start": at, "end": at + actual,
                               "elapsed": time.monotonic() - chunk_began})
            emit(done=at + length, **({"heard": ear.speech} if ear.speech else {}))
            if whole:  # a sliver between two read parts says nothing about speed
                slow = slow + 1 if warm and length < SLOWEST * (time.monotonic() - began) else 0
            warm = True  # the first chunk also warms the model up, so it says nothing about speed
            if slow >= 2 and smaller is not None:
                print("speech model too slow here; using the smaller one", file=sys.stderr)
                model, smaller, surest = smaller(), None, 0.0
                emit(model="")
        emit(finished=True, **({"silent": True} if silent else {}))


def _read_positions(positions: "queue.Queue[float | None]") -> None:
    for line in sys.stdin:
        parts = line.split()
        if parts in (["all"], ["limit"]):
            positions.put(math.inf if parts == ["all"] else -math.inf)
        elif len(parts) == 2 and parts[0] == "pos":
            try:
                value = float(parts[1])
            except ValueError:
                continue
            if math.isfinite(value):
                positions.put(value)
    positions.put(None)


def keep_cache_beside(folder: str) -> None:
    """Hub downloads, locks and chunks stay in SmoothCast's data directory.

    Must run before ``faster_whisper`` is imported: the hub reads these then.
    """
    cache = pathlib.Path(folder).resolve().parent / "speech-hub"
    os.environ.update(HF_HOME=str(cache), HF_HUB_CACHE=str(cache / "hub"), HF_XET_CACHE=str(cache / "xet"),
                      HF_HUB_DISABLE_XET="1")  # that path writes a file only at its end: no progress to show


def main(argv: list[str]) -> int:
    # onnxruntime (pulled in by faster_whisper) otherwise writes a developer-tools
    # cache and may phone home; the UI promises audio stays on this computer.
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"  # read when the hub is first imported
    try:
        keep_cache_beside(argv[1])
        if argv[:1] == ["--download"]:
            speech_models.fetch_larger(pathlib.Path(argv[1]), argv[2]) if argv[2:] else download(argv[1])
            return 0
        checking = argv[:1] == ["--check"]
        folder, larger = argv[1], argv[0].partition("=")[2]  # "--run=small": the model the host chose, and it is here
        nobody_waits = argv[6:7] == ["19"]
        if hasattr(os, "nice"):
            os.nice(int((argv[6:] or ["10"])[0]))  # playback and its encoder come first
        from faster_whisper import WhisperModel
        positions: "queue.Queue[float | None]" = queue.Queue()
        if not checking:  # read while the model loads, so the first chunk starts at the playhead
            runtime = task_runtime.shared()
            runtime.spawn_daemon("speech-positions", runtime.scope(), lambda _scope: _read_positions(positions))
        load_model = functools.partial(WhisperModel, device="cpu", compute_type="int8",
                                       cpu_threads=2, local_files_only=True)
        chosen = folder if checking else str(pathlib.Path(folder) / larger) if larger else choose(folder)
        model = load_model(chosen)
        if checking:
            check(model)
            return 0
        source, start, ffmpeg = argv[2:5]
        sure = {"surest": speech_models.LARGER[larger].surest} if larger else {}
        if larger:
            emit(model=larger)
        sound = int(argv[5]) if len(argv) > 5 else 0
        run(model, source, float(start), ffmpeg, positions, speaker_voices.open_voices(folder),
            # Nobody waits for a film in the queue, so it is read well however long that takes.
            None if chosen == folder or nobody_waits else functools.partial(load_model, choose(folder) if larger else folder), sound, spoken_language.told(argv[7:]), **sure, **({"joined": True} if argv[8:] else {}))
        return 0
    except Exception as exc:  # noqa: BLE001 - the parent reads an exit status and logs stderr
        traceback.print_exc()
        print(f"transcription failed: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
