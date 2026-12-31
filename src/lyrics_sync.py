"""Synced lyrics (#378): LRC + enhanced-LRC parser, current-line lookup, per-track offsets. Pure.

Malformed lines are skipped, never fatal. Unsynced text is returned as static lines.
Sidecar choice prefers the user's language (``track.en.lrc`` > ``track.lrc``). Limits keep a hostile
file from exhausting memory: 5000 lines, 500 chars per line, 512 KB of text accepted.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, replace
import hashlib
import re
import unicodedata
from pathlib import Path

import fingerprint
import store

MAX_LINES, MAX_LINE_CHARS, MAX_BYTES, MAX_WORDS = 5000, 500, 512 * 1024, 20000
OFFSET_MAX_S = 5.0
_TS = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_WORD = re.compile(r"<(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?>")
_META = re.compile(r"^\[(ar|ti|al|by|offset|length|re|ve|au):(.*)\]$", re.I)


def _secs(m: str, s: str, f: str | None) -> float:
    frac = float(f"0.{f}") if f else 0.0
    return int(m) * 60 + int(s) + frac


def parse(text: str) -> dict:
    """Returns {synced, lines:[{t, text, words:[{t,text}]}], meta{}} sorted by time."""
    text = (text or "")[:MAX_BYTES].lstrip("﻿")
    lines, plain, meta, base_offset, budget = [], [], {}, 0.0, MAX_WORDS
    # Only CR/LF end a line: splitlines() would cut a lyric at U+2028, U+0085, VT, FF...
    for raw in re.split(r"\r\n|\r|\n", text):
        raw = raw.strip()
        if not raw:
            continue
        mm = _META.match(raw)
        if mm:
            meta[mm.group(1).lower()] = mm.group(2).strip()
            if mm.group(1).lower() == "offset":
                try:
                    base_offset = -float(mm.group(2)) / 1000.0  # LRC: + makes lyrics appear sooner
                except ValueError:
                    pass
            continue
        stamps = list(_TS.finditer(raw))
        # leading timestamps only (a line can repeat: [00:10.00][01:30.00] chorus)
        lead, pos = [], 0
        for s in stamps:
            if s.start() != pos:
                break
            lead.append(s)
            pos = s.end()
        body = raw[pos:].strip()
        if not lead:
            if not _TS.search(raw) and not raw.startswith("["):
                plain.append(raw[:MAX_LINE_CHARS])
            continue
        words = []
        parts = _WORD.split(body)
        if len(parts) > 1:                               # enhanced: text<ts>word<ts>word
            if parts[0].strip():
                words.append({"t": None, "text": parts[0]})
            for i in range(1, len(parts) - 3, 4):
                words.append({"t": _secs(parts[i], parts[i + 1], parts[i + 2]), "text": parts[i + 3]})
            plain_body = _WORD.sub("", body)
        else:
            plain_body = body
        plain_body = plain_body.strip()[:MAX_LINE_CHARS]
        first = _secs(*lead[0].groups())
        for s in lead:
            if len(words) > budget or len(lines) >= MAX_LINES:
                words = []  # a small file can repeat one long line thousands of times
            budget -= len(words)
            at = _secs(*s.groups())  # word times are written for the first stamp; a repeat moves them
            lines.append({"t": max(0.0, at + base_offset), "text": plain_body, "words": [
                {"t": max(0.0, w["t"] + at - first + base_offset), "text": w["text"]}
                for w in words if w["t"] is not None]})
        if len(lines) >= MAX_LINES:
            break
    if lines:
        lines.sort(key=lambda line: line["t"])
        return {"synced": True, "lines": lines[:MAX_LINES], "meta": meta}
    return {"synced": False, "lines": [{"t": None, "text": line, "words": []} for line in plain[:MAX_LINES]], "meta": meta}


def current(parsed: dict, position: float, offset: float = 0.0) -> dict:
    """Index of the line being sung at ``position`` (source seconds) and word index if timed."""
    if not parsed.get("synced"):
        return {"line": None, "word": None}
    pos = position + max(-OFFSET_MAX_S, min(OFFSET_MAX_S, offset))
    times = [line["t"] for line in parsed["lines"]]
    i = bisect.bisect_right(times, pos) - 1
    if i < 0:
        return {"line": None, "word": None}
    words = parsed["lines"][i]["words"]
    w = None
    if words:
        j = bisect.bisect_right([x["t"] for x in words], pos) - 1
        w = j if j >= 0 else None
    return {"line": i, "word": w}


def pick_sidecar(names: list[str], track_stem: str, lang: str = "en") -> str | None:
    pref = [f"{track_stem}.{lang}.lrc", f"{track_stem}.lrc"]
    low = {n.lower(): n for n in names}
    for p in pref:
        if p.lower() in low:
            return low[p.lower()]
    for n in sorted(names):                              # any other language as a last resort
        if n.lower().startswith(track_stem.lower() + ".") and n.lower().endswith(".lrc"):
            return n
    return None


def to_payload(parsed: dict) -> dict:
    return {"synced": parsed["synced"], "lines": [{"t": line["t"], "text": line["text"], "words": line["words"]} for line in parsed["lines"]]}


# These are conservative agreement gates, not a calibrated singing-quality test.
MAX_EVIDENCE_WORDS, MAX_EVIDENCE_DURATION = 20000, 7 * 86400
MIN_EVIDENCE_PROBABILITY, MAX_BOUNDARY_DISAGREEMENT = 0.70, 0.20
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}")


def lyric_revision(text: str) -> str | None:
    """Exact authorised lyric revision, distinct from its lexical comparison."""
    try:
        data = text.encode("utf-8") if isinstance(text, str) and text.strip() and len(text) <= MAX_BYTES else b""
    except UnicodeError:
        data = b""
    return f"sha256:{hashlib.sha256(data).hexdigest()}" if 0 < len(data) <= MAX_BYTES else None


@dataclass(frozen=True)
class TimedWord:
    text: str
    start: float
    end: float
    probability: float


@dataclass(frozen=True)
class WordPass:
    recording: str
    revision: str
    model: str
    words: tuple[TimedWord, ...]


@dataclass(frozen=True)
class WordAgreement:
    reason: str  # "agreement", or why the evidence was refused; refused evidence carries no words
    words: tuple[TimedWord, ...] = ()
    max_onset_delta: float | None = None
    max_end_delta: float | None = None
    agreed = property(lambda self: self.reason == "agreement")


def _lexical_token(token: str) -> str:
    # Preserve diacritics and internal apostrophes. No fuzzy/phonetic guessing.
    token = unicodedata.normalize("NFC", token.replace("’", "'").casefold())
    kept = [i for i, c in enumerate(token) if unicodedata.category(c)[0] not in "PS"]
    return token[kept[0]:kept[-1] + 1] if kept else ""


def _valid_token(text: object) -> bool:
    return (isinstance(text, str) and 0 < len(text) <= 256 and any(c.isalnum() for c in text)
            and not any(c.isspace() or unicodedata.category(c).startswith("C") for c in text))


# Whitespace alone cannot establish lexical word boundaries for these scripts.
# Keep this conservative until a language-aware segmentation policy is qualified.
_SEGMENTATION_SCRIPTS = (
    "CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH", "HIRAGANA", "KATAKANA",
    "HENTAIGANA", "THAI", "LAO", "KHMER", "MYANMAR", "TIBETAN",
)


def _requires_segmentation(text: str) -> bool:
    return any(unicodedata.name(c, "").startswith(_SEGMENTATION_SCRIPTS) for c in text)


def _bounded_number(value: object, upper: float) -> bool:
    return type(value) in (int, float) and 0 <= value <= upper


def _check_pass(evidence: WordPass, expected: list[str], duration: float) -> str:
    if not isinstance(evidence.words, tuple) or len(evidence.words) != len(expected):
        return "lexical_mismatch"
    previous = 0.0
    for token, word in zip(expected, evidence.words):
        if not isinstance(word, TimedWord) or not isinstance(word.text, str):
            return "invalid_word"
        if not _valid_token(word.text.strip()) or _lexical_token(word.text.strip()) != token:
            return "lexical_mismatch"
        if not all(_bounded_number(t, duration) for t in (word.start, word.end)) or not previous <= word.start < word.end:
            return "invalid_timing"
        if not _bounded_number(word.probability, 1.0) or word.probability < MIN_EVIDENCE_PROBABILITY:
            return "weak_evidence"
        previous = word.end
    return "agreement"


def verify_word_agreement(recording: str, lyrics: str, duration: float, primary: WordPass, secondary: WordPass) -> WordAgreement:
    """Strict whole-sequence agreement, never an automatic karaoke-ready decision.

    The worker must obtain both passes independently from authorised vocals; distinct
    model identifiers alone do not prove that. Unsegmented languages abstain here."""
    if not fingerprint.valid_exact_key(recording) or not all(
            isinstance(p, WordPass) and p.recording == recording for p in (primary, secondary)):
        return WordAgreement("recording_mismatch")
    revision = lyric_revision(lyrics)
    if not revision or any(p.revision != revision for p in (primary, secondary)):
        return WordAgreement("revision_mismatch")
    models = [p.model if isinstance(p.model, str) else "" for p in (primary, secondary)]
    if not all(map(_MODEL_ID.fullmatch, models)) or models[0].casefold() == models[1].casefold():
        return WordAgreement("model_identity")
    if not _bounded_number(duration, MAX_EVIDENCE_DURATION) or duration == 0:
        return WordAgreement("invalid_duration")
    authored = lyrics.split()
    if not 0 < len(authored) <= MAX_EVIDENCE_WORDS or not all(_valid_token(t) for t in authored):
        return WordAgreement("unsupported_lyrics")
    if _requires_segmentation(lyrics):
        return WordAgreement("unsupported_segmentation")
    expected = [_lexical_token(t) for t in authored]
    for reason in (_check_pass(evidence, expected, duration) for evidence in (primary, secondary)):
        if reason != "agreement":
            return WordAgreement(reason)
    pairs = list(zip(primary.words, secondary.words))
    onset, ending = (max(abs(getattr(a, edge) - getattr(b, edge)) for a, b in pairs) for edge in ("start", "end"))
    if max(onset, ending) > MAX_BOUNDARY_DISAGREEMENT + 1e-9:
        return WordAgreement("boundary_disagreement", max_onset_delta=onset, max_end_delta=ending)
    return WordAgreement("agreement", tuple(replace(w, text=t) for t, w in zip(authored, primary.words)), onset, ending)


class Offsets:
    """±5 s per-track sync nudge, stored per content_key."""

    def __init__(self, path: Path | None = None) -> None:
        self.path, self.d = (Path(path) if path else None), {}
        if self.path:
            try:
                self.d = {k: float(v) for k, v in store.Store(self.path).read().items()}
            except (OSError, ValueError, AttributeError, TypeError, OverflowError):
                pass

    def get(self, key: str) -> float:
        return self.d.get(key, 0.0)

    def set(self, key: str, seconds: float) -> float:
        v = max(-OFFSET_MAX_S, min(OFFSET_MAX_S, float(seconds)))
        if v == 0.0:
            self.d.pop(key, None)
        else:
            self.d[key] = round(v, 2)
        if len(self.d) > 5000:
            self.d.pop(next(iter(self.d)))
        self._save()
        return self.d.get(key, 0.0)

    def _save(self) -> None:
        if not self.path:
            return
        # Store.write is atomic, owner-only and never raises on a full or
        # read-only disk; a failed save must not crash the GTK handler.
        store.Store(self.path).write(self.d)


# Manual corrections are separate from automatic alignment candidates. A
# different recording, audio stream or timing revision must never inherit one.
MAX_MANUAL_TIMING_OFFSETS = 5000
MAX_MANUAL_TIMING_BYTES = 2 * 1024 * 1024
_TIMING_OFFSET_KEY = re.compile(r"sha256:[0-9a-f]{64}/(?:0|[1-9][0-9]{0,4})/sha256:[0-9a-f]{64}")


def _timing_offset_key(recording: str, stream: int, revision: str) -> str | None:
    if (not fingerprint.valid_exact_key(recording) or not fingerprint.valid_exact_key(revision)
            or type(stream) is not int or not 0 <= stream <= 65535):
        return None
    return f"{recording}/{stream}/{revision}"


def _valid_manual_offset(value: object) -> bool:
    return type(value) in (int, float) and -OFFSET_MAX_S <= value <= OFFSET_MAX_S


def _valid_manual_offsets(data: dict) -> bool:
    return len(data) <= MAX_MANUAL_TIMING_OFFSETS and all(
        isinstance(key, str) and _TIMING_OFFSET_KEY.fullmatch(key) and int(key.split("/")[1]) <= 65535
        and _valid_manual_offset(value) for key, value in data.items())


class _ManualOffsetRefused(Exception):
    pass


class ManualTimingOffsets:
    """Worker-side local corrections; positive seconds delay lyrics on the source clock.

    The caller supplies the exact authorised recording hash, absolute audio stream
    index and hash of the exact timing document (including timing/analysis revision).
    Use a dedicated owner-local store path; never call from playback/UI threads.
    Explicit zero is a saved correction; None means no usable matching record.
    Automatic analysis must not write to this store.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._storage = store.Store(self.path, schema=1)

    def _fits(self) -> bool:
        try:
            return self.path.is_file() and self.path.stat().st_size <= MAX_MANUAL_TIMING_BYTES
        except OSError:
            return False

    def _absent(self) -> bool:
        # Store may quarantine a malformed or future schema. Do not initialise
        # over that evidence or mistake an unreadable existing record for new data.
        for path in (self.path, self.path.with_name(self.path.name + ".corrupt"),
                     self.path.with_name(self.path.name + ".future")):
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            except OSError:
                return False
            return False
        return True

    def get(self, recording: str, stream: int, revision: str) -> float | None:
        key = _timing_offset_key(recording, stream, revision)
        if key is None or not self._fits():
            return None
        data = self._storage.read()
        if not _valid_manual_offsets(data) or key not in data:
            return None
        return float(data[key])

    def set_manual(self, recording: str, stream: int, revision: str, seconds: float) -> bool:
        """Persist only an explicit user edit; refuse at capacity rather than evict."""
        key = _timing_offset_key(recording, stream, revision)
        if key is None or not _valid_manual_offset(seconds) or not (self._fits() or self._absent()):
            return False
        missing = {"__missing__": True}

        def change(data: dict) -> None:
            if data == missing:
                if not self._absent():
                    raise _ManualOffsetRefused
                data.clear()
            if not _valid_manual_offsets(data) or (key not in data and len(data) >= MAX_MANUAL_TIMING_OFFSETS):
                raise _ManualOffsetRefused
            data[key] = float(seconds)

        try:
            return self._storage.update(change, default=missing)
        except _ManualOffsetRefused:
            return False
