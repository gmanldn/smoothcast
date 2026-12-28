"""Policy core for opt-in local speech-recognition subtitles (#8530).

Pure and GTK-free. It decides *whether* a transcription job may start, which
language it runs in, and which recognised cues may be accepted for the media
that is playing now. It never captures audio or talks to a receiver.

* Off by default; any remote service needs separate explicit consent.
* Only the authorised current media audio is a valid source.
* Transcription (same language) is never labelled translation.
* Language choices come from the installed model's capability only.
* Work is bounded; late results for a superseded generation are dropped.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import Iterable

MAX_QUEUED_SEGMENTS = 8
MAX_CUE_SECONDS = 15.0
MIN_CONFIDENCE = 0.35
VALID_SOURCES = frozenset({"media_audio"})
AUTO = "auto"


class AsrRefused(ValueError):
    """Raised when a job must not start."""


@dataclass(frozen=True)
class AsrRequest:
    enabled: bool = False
    source: str = "media_audio"
    language: str = AUTO
    task: str = "transcribe"  # or "translate"
    remote: bool = False
    remote_consent: bool = False
    has_usable_track: bool = False


def available_languages(model_languages: Iterable[str]) -> tuple[str, ...]:
    """Explicit choices: auto plus exactly what the installed model supports."""
    seen = sorted({str(x).strip().lower() for x in model_languages if str(x).strip()})
    return (AUTO, *[x for x in seen if x != AUTO])


def validate(req: AsrRequest, model_languages: Iterable[str]) -> AsrRequest:
    if not req.enabled:
        raise AsrRefused("speech subtitles are off")
    if req.has_usable_track:
        raise AsrRefused("a usable subtitle track already exists")
    if req.source not in VALID_SOURCES:
        raise AsrRefused("only current media audio may be transcribed")
    if req.task not in ("transcribe", "translate"):
        raise AsrRefused("unknown task")
    if req.remote and not req.remote_consent:
        raise AsrRefused("remote recognition needs explicit consent")
    lang = (req.language or AUTO).strip().lower()
    if lang not in available_languages(model_languages):
        raise AsrRefused(f"language {lang!r} is unsupported by the installed model")
    if lang == AUTO and req.task == "translate":
        pass  # translation target is fixed by the model; source may be detected
    return AsrRequest(True, req.source, lang, req.task, req.remote,
                      req.remote_consent, False)


# Analysis coverage is not lexical accuracy or karaoke readiness.
MAX_ANALYSIS_INTERVALS = 4096
MAX_ANALYSIS_SECONDS = 7 * 86400


class AnalysisProgress:
    """Bounded union of decoded, processed audio intervals; owned by one job."""

    def __init__(self, duration: float | None = None) -> None:
        self.duration = (float(duration) if self._number(duration)
                         and 0 < duration <= MAX_ANALYSIS_SECONDS else None)
        self.intervals: list[tuple[float, float]] = []
        self.rates: list[float] = []
        self.last_at: float | None = None
        self.last_elapsed = 0.0
        self.warm = False
        self.valid = True

    def begin_full_stage(self) -> None:
        """Keep coverage, but wait for fresh throughput after lifting look-ahead."""
        self.rates.clear()
        self.warm = False  # The first result may already have been in flight.

    @staticmethod
    def _number(value: object) -> bool:
        return type(value) in (int, float) and -MAX_ANALYSIS_SECONDS <= value <= MAX_ANALYSIS_SECONDS

    def record(self, event: object, now: float) -> bool:
        if not self.valid or not isinstance(event, dict):
            return False
        first, last, elapsed = (event.get(key) for key in ("start", "end", "elapsed"))
        if not all(self._number(v) for v in (first, last, elapsed)):
            return False
        if not 0 <= first < last or not 0 < elapsed or last - first > 20.001:
            return False
        if self.duration is not None:
            last = min(last, self.duration)
        if last <= first:
            return False
        before = sum(b - a for a, b in self.intervals)
        merged: list[tuple[float, float]] = []
        for a, b in sorted([*self.intervals, (first, last)]):
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            else:
                merged.append((a, b))
        if len(merged) > MAX_ANALYSIS_INTERVALS:
            self.valid = False  # do not silently discard gaps
            self.intervals.clear()
            self.rates.clear()
            return False
        added = sum(b - a for a, b in merged) - before
        if added <= 1e-9:
            return False
        self.intervals = merged
        # First chunk may include model warm-up. Count only newly covered audio.
        if self.warm:
            self.rates = [*self.rates, added / max(elapsed, 0.001)][-6:]
        self.warm = True
        self.last_at, self.last_elapsed = now, elapsed
        return True

    def snapshot(self, *, now: float, running: bool, full: bool) -> dict:
        covered = sum(b - a for a, b in self.intervals) if self.valid else None
        total = self.duration
        fraction = covered / total if covered is not None and total else None
        eta = None
        if (running and full and fraction is not None and fraction < 1
                and len(self.rates) >= 3 and self.last_at is not None
                and 0 <= now - self.last_at <= max(30.0, min(120.0, 2 * self.last_elapsed))):
            remaining = max(0.0, total - covered)
            # A recent observed-rate envelope, not a statistical confidence interval.
            eta = [math.floor(remaining / max(self.rates)), math.ceil(remaining / min(self.rates))]
        return {"processed_seconds": covered, "duration_seconds": total, "fraction": fraction,
                "eta_seconds": eta}


# Provisional conservative recognition gates, not calibrated vocal probabilities.
MIN_WORD_CONFIDENCE = 0.70
MIN_WORD_SEGMENT_CONFIDENCE = 0.60
MAX_WORD_NO_SPEECH = 0.20
MAX_TIMED_WORDS = 128


def validated_words(words, text: str, start: float, end: float) -> tuple[dict, ...] | None:
    """Copy trustworthy-shaped word evidence without inventing missing timings.

    A lexical match and monotonic intervals are necessary, not sufficient to
    prove singing or distinguish vocals from accompaniment.
    """
    if not isinstance(words, (list, tuple)) or not 0 < len(words) <= MAX_TIMED_WORDS:
        return None
    clean = []
    previous = start
    for word in words:
        if not isinstance(word, dict):
            return None
        token, first, last, probability = (word.get(key) for key in ("text", "start", "end", "probability"))
        if not isinstance(token, str) or not token.strip() or len(token) > 256:
            return None
        if any(type(value) not in (int, float) for value in (first, last, probability)):
            return None
        if not previous <= first < last <= end or not MIN_WORD_CONFIDENCE <= probability <= 1:
            return None
        clean.append({"text": token, "start": first, "end": last, "probability": probability})
        previous = last
    if " ".join("".join(word["text"] for word in clean).split()) != " ".join(text.split()):
        return None
    return tuple(clean)


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str
    confidence: float = 1.0
    language: str = ""
    translated: bool = False
    speaker: int | None = None  # voice number in order first heard; None when unsure
    speech_seconds: float | None = None  # union of recognised word spans, if available
    word_timing: tuple[dict, ...] | None = None  # validated recogniser evidence, not vocal isolation


class CueSession:
    """Accepts recognised cues for one (source, generation); fenced on change."""

    def __init__(self, source_id: str, duration: float | None = None) -> None:
        self.source_id = source_id
        self.generation = 0
        self.duration = duration
        self.cues: list[Cue] = []  # in film order
        self.log: list[Cue] | None = None  # in arrival order, once that differs
        self.pending = 0

    def fence(self) -> int:
        """Seek or rolling update: invalidate in-flight work, keep nothing stale."""
        self.generation += 1
        self.pending = 0
        self.cues, self.log = [], None
        return self.generation

    def try_enqueue(self) -> bool:
        if self.pending >= MAX_QUEUED_SEGMENTS:
            return False
        self.pending += 1
        return True

    def accept(self, source_id: str, generation: int, cue: Cue) -> bool:
        if self.pending:
            self.pending -= 1
        if source_id != self.source_id or generation != self.generation:
            return False
        text = " ".join(cue.text.split())
        if not text or cue.confidence < MIN_CONFIDENCE:
            return False
        start, end = max(0.0, cue.start), cue.end
        if self.duration is not None:
            end = min(end, self.duration)
        if end <= start or end - start > MAX_CUE_SECONDS:
            return False
        at = bisect.bisect_right(self.cues, start, key=lambda c: c.start)
        if at and start < self.cues[at - 1].end:
            start = self.cues[at - 1].end  # no overlap from rolling updates
        if at < len(self.cues):
            end = min(end, self.cues[at].start)  # an earlier part, read afterwards
        if end <= start:
            return False
        speaker = cue.speaker if type(cue.speaker) is int and cue.speaker >= 0 else None
        measured = cue.speech_seconds
        if (type(measured) not in (int, float) or not math.isfinite(measured)
                or not 0 <= measured <= end - start + 1e-6
                or start != cue.start or end != cue.end):
            measured = None  # trimmed or untimed: do not invent a word-level measure
        else:
            measured = min(measured, end - start)
        words = None
        if (start == cue.start and end == cue.end and not cue.translated
                and cue.confidence >= MIN_WORD_SEGMENT_CONFIDENCE):
            words = validated_words(cue.word_timing, text, start, end)
        kept = Cue(start, end, text, cue.confidence, cue.language, cue.translated, speaker, measured, words)
        if at < len(self.cues) and self.log is None:
            self.log = list(self.cues)
        self.cues.insert(at, kept)
        if self.log is not None:
            self.log.append(kept)
        return True
