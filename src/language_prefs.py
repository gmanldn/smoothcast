"""Persistent audio and subtitle language preferences (issue #38 / SC-029).

GTK-free, standard library only. A user states ordered language preferences in
``config.json``; ``streamer`` consults them when a film has no explicit per-file
track choice. With no preferences set nothing changes: the callers fall back to
the previous behaviour (default audio track; forced, then default, then English
subtitles).

Config keys (all optional)::

    "preferred_audio_languages":    ["ja", "en"]
    "preferred_subtitle_languages": ["en"]
    "language_overrides": {"some show": {"audio": ["fr"], "subtitles": ["en"]}}

Language names are ISO 639-1/2 codes or English names, with optional regions
(``en``, ``eng``, ``English``, ``pt-BR`` all work). Overrides are keyed by the
series name derived from a file name such as ``Some.Show.S01E02.mkv``; a file
without an episode marker is a film and never matches an override.

Policy
* Audio: the first preference with a matching track wins; commentary and audio
  description tracks are only used when nothing else matches; ties go to the
  file's default track, then the lowest index.
* Subtitles distinguish *forced* tracks (foreign-language dialogue only) from
  *full* ones. If the chosen audio is already in a preferred subtitle language
  the viewer understands it: use that language's forced track if there is one,
  otherwise no subtitles. If the audio is in another language, use the first
  preferred language's full track (a forced one only if no full track exists).
* If no preference matches, the decision is left to the caller's old behaviour.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Protocol, Sequence, TypeVar

MAX_LANGUAGES = 8
MAX_LANGUAGE_LEN = 40
MAX_OVERRIDES = 64
MAX_SERIES_LEN = 120

# Canonical code is ISO 639-2/T. Each row lists every alias we accept: the
# 639-1 code, the 639-2/B code where it differs, legacy tags still written by
# muxers, the English name and the common native name.
_LANGUAGES = {
    "eng": "en english", "fra": "fr fre french français francais", "deu": "de ger german deutsch",
    "spa": "es spanish castilian español espanol castellano", "ita": "it italian italiano",
    "por": "pt portuguese português portugues",
    "jpn": "ja japanese 日本語", "kor": "ko korean 한국어",
    "zho": "zh chi chinese mandarin cmn yue cantonese 中文",
    "rus": "ru russian русский", "ara": "ar arabic العربية", "hin": "hi hindi हिन्दी",
    "nld": "nl dut dutch flemish nederlands",
    "swe": "sv swedish svenska", "nor": "no norwegian nob nno nb nn norsk bokmål bokmal nynorsk",
    "dan": "da danish dansk", "fin": "fi finnish suomi", "pol": "pl polish polski",
    "tur": "tr turkish türkçe turkce", "ces": "cs cze czech čeština cestina",
    "ell": "el gre greek ελληνικά", "heb": "he iw hebrew עברית", "hun": "hu hungarian magyar",
    "ron": "ro rum romanian română romana moldavian mo mol", "tha": "th thai ไทย",
    "vie": "vi vietnamese", "ind": "id indonesian", "ukr": "uk ukrainian українська",
    "cat": "ca catalan català valencian", "bul": "bg bulgarian български",
    "hrv": "hr croatian hrvatski scr", "srp": "sr serbian scc српски srpski",
    "slk": "sk slo slovak slovenčina", "slv": "sl slovenian slovene", "fas": "fa per persian farsi فارسی",
    "isl": "is ice icelandic íslenska", "lav": "lv latvian latviešu", "lit": "lt lithuanian lietuvių",
    "est": "et estonian eesti", "msa": "ms may malay", "tam": "ta tamil", "tel": "te telugu",
    # South Asia
    "ben": "bn bengali bangla বাংলা", "urd": "ur urdu اردو", "pan": "pa punjabi panjabi",
    "mar": "mr marathi", "guj": "gu gujarati", "kan": "kn kannada", "mal": "ml malayalam",
    "ori": "or ory odia oriya", "asm": "as assamese", "nep": "ne nepali", "sin": "si sinhala sinhalese",
    "snd": "sd sindhi", "pus": "ps pashto pushto",
    # Europe and the Caucasus
    "sqi": "sq alb albanian shqip", "hye": "hy arm armenian", "aze": "az azerbaijani azeri",
    "eus": "eu baq basque euskara", "bel": "be belarusian", "bos": "bs bosnian", "bre": "br breton",
    "cos": "co corsican", "cym": "cy wel welsh", "epo": "eo esperanto", "fao": "fo faroese",
    "fry": "fy frisian", "gla": "gd gaelic", "gle": "ga irish", "glg": "gl galician",
    "kat": "ka geo georgian", "lat": "la latin", "ltz": "lb luxembourgish", "mkd": "mk mac macedonian",
    "mlt": "mt maltese", "oci": "oc occitan", "sme": "sami", "yid": "yi ji yiddish",
    # Central, East and South-East Asia, Pacific
    "kaz": "kk kazakh", "kir": "ky kyrgyz", "mon": "mn mongolian", "tat": "tt tatar",
    "tgk": "tg tajik", "tuk": "tk turkmen", "uig": "ug uyghur", "uzb": "uz uzbek",
    "bod": "bo tib tibetan", "mya": "my bur burmese", "khm": "km khmer cambodian",
    "lao": "lo laotian", "jav": "jv javanese", "tgl": "tl tagalog fil filipino",
    "mri": "mi mao maori", "kur": "ku kurdish",
    # Africa and the Americas
    "afr": "af afrikaans", "amh": "am amharic", "hau": "ha hausa", "ibo": "ig igbo",
    "kin": "rw kinyarwanda", "mlg": "mg malagasy", "sna": "sn shona", "som": "so somali",
    "swa": "sw swahili kiswahili", "xho": "xh xhosa", "yor": "yo yoruba", "zul": "zu zulu",
    "hat": "ht haitian", "kal": "kl greenlandic",
}
_ALIASES = {alias: code for code, row in _LANGUAGES.items() for alias in (code, *row.split())}
# Names of more than one word, after any bracketed region has been dropped.
_PHRASES = {
    "brazilian portuguese": "por", "european portuguese": "por", "latin american spanish": "spa",
    "castilian spanish": "spa", "norwegian bokmål": "nor", "norwegian bokmal": "nor",
    "norwegian nynorsk": "nor", "simplified chinese": "zho", "traditional chinese": "zho",
    "mandarin chinese": "zho", "modern greek": "ell", "scottish gaelic": "gla",
    "haitian creole": "hat", "tiếng việt": "vie", "bahasa indonesia": "ind", "bahasa melayu": "msa",
}
_UNDETERMINED = frozenset({"", "und", "mis", "mul", "zxx", "qaa", "unknown", "undetermined"})
_COMMENTARY = re.compile(r"commentary|audio description|descriptive|\bAD\b|visually impaired", re.I)
_EPISODE = re.compile(r"^(?P<name>.+?)[\s\-]+(?:s\d{1,2}\s?e\d{1,3}|\d{1,2}x\d{2,3})(?![0-9a-z])", re.I)


def normalize(language: object) -> str:
    """Canonical lower-case code for a language tag or name; '' if undetermined."""
    if not isinstance(language, str):
        return ""
    text = _tag(language)
    if text in _UNDETERMINED:
        return ""
    return _ALIASES.get(text, text if len(text) <= MAX_LANGUAGE_LEN else "")


def _tag(language: str) -> str:
    """Lower-case language part of a tag or name: ``pt-BR`` and ``Portuguese (Brazil)`` are ``por``."""
    whole = re.sub(r"\s*[(\[].*$", "", language.strip().lower())
    if whole in _PHRASES:
        return _PHRASES[whole]
    return re.split(r"[-_]", whole, maxsplit=1)[0]


def known(language: object) -> bool:
    """Whether *language* is a code or English name this module recognises."""
    return isinstance(language, str) and _tag(language) in _ALIASES


def series_key(path: object) -> str | None:
    """Lower-case series name from ``Show.Name.S01E02...`` / ``Show 1x02``; None for films."""
    stem = Path(str(path)).stem if path else ""
    match = _EPISODE.match(re.sub(r"[._]+", " ", stem))
    if not match:
        return None
    name = re.sub(r"\s+", " ", match.group("name")).strip(" -").lower()
    return name[:MAX_SERIES_LEN] or None


def clean_languages(value: object) -> list[str]:
    """A bounded list of distinct canonical codes; junk entries are dropped."""
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value[:MAX_LANGUAGES * 4]:
        code = normalize(item)
        if code and code not in result:
            result.append(code)
        if len(result) == MAX_LANGUAGES:
            break
    return result


def clean_overrides(value: object) -> dict[str, dict[str, list[str]]]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, dict[str, list[str]]] = {}
    for key, entry in list(value.items())[:MAX_OVERRIDES * 2]:
        if not isinstance(key, str) or not key.strip() or not isinstance(entry, dict):
            continue
        cleaned = {name: clean_languages(entry.get(name)) for name in ("audio", "subtitles")
                   if name in entry}
        if any(cleaned.values()):
            result[key.strip().lower()[:MAX_SERIES_LEN]] = cleaned
        if len(result) == MAX_OVERRIDES:
            break
    return result


@dataclass(frozen=True)
class LanguagePrefs:
    audio: tuple[str, ...] = ()
    subtitles: tuple[str, ...] = ()

    @property
    def enabled(self) -> bool:
        return bool(self.audio or self.subtitles)


def prefs_from_config(config: object, series: str | None = None) -> LanguagePrefs:
    """Global preferences, with a series override replacing whichever lists it sets."""
    raw: dict[str, Any] = config if isinstance(config, dict) else {}
    audio = clean_languages(raw.get("preferred_audio_languages"))
    subtitles = clean_languages(raw.get("preferred_subtitle_languages"))
    override = clean_overrides(raw.get("language_overrides")).get(series or "")
    if override:
        audio = override.get("audio") or audio
        subtitles = override.get("subtitles") or subtitles
    return LanguagePrefs(tuple(audio), tuple(subtitles))


def config_path() -> Path:
    import paths  # one place decides where config lives (#701)
    return paths.config_dir() / "config.json"


def load(media_path: object = None, path: Path | None = None) -> LanguagePrefs:
    """Preferences for *media_path* from config.json; never raises, no side effects."""
    import config_read
    return prefs_from_config(config_read.read_config(path or config_path()), series_key(media_path))


# --- track selection (duck-typed so streamer's dataclasses need no import) ----

class _Track(Protocol):
    @property
    def index(self) -> int: ...
    @property
    def language(self) -> str: ...
    @property
    def default(self) -> bool: ...


class _AudioTrack(_Track, Protocol):
    @property
    def title(self) -> str: ...


class _SubtitleTrack(_Track, Protocol):
    @property
    def forced(self) -> bool: ...


A = TypeVar("A", bound=_AudioTrack)
S = TypeVar("S", bound=_SubtitleTrack)


def choose_audio(tracks: Sequence[A], prefs: LanguagePrefs) -> A | None:
    """The preferred audio track, or None when no preference applies."""
    for wanted in prefs.audio:
        matches = [t for t in tracks if normalize(t.language) == wanted]
        if matches:
            return min(matches, key=lambda t: (bool(_COMMENTARY.search(t.title or "")),
                                               not t.default, t.index))
    return None


class Decision:
    """Outcome of ``choose_subtitle``: ``decided`` False means 'use the old default'."""

    __slots__ = ("track", "decided")

    def __init__(self, track: Any = None, decided: bool = False) -> None:
        self.track, self.decided = track, decided

    def __repr__(self) -> str:
        return f"Decision(track={self.track!r}, decided={self.decided})"


UNDECIDED = Decision()


def choose_subtitle(tracks: Sequence[S], prefs: LanguagePrefs,
                    audio: _Track | None) -> Decision:
    """Pick among supported text or bitmap tracks using the forced/full policy."""
    if not prefs.subtitles:
        return UNDECIDED
    audio_language = normalize(audio.language) if audio is not None else ""
    if audio_language and audio_language in prefs.subtitles:
        forced = [t for t in tracks if t.forced and normalize(t.language) == audio_language]
        return Decision(min(forced, key=lambda t: (not t.default, t.index)) if forced else None, True)
    for wanted in prefs.subtitles:
        full = [t for t in tracks if not t.forced and normalize(t.language) == wanted]
        if full:
            return Decision(min(full, key=lambda t: (not t.default, t.index)), True)
        forced = [t for t in tracks if t.forced and normalize(t.language) == wanted]
        if forced:
            return Decision(min(forced, key=lambda t: (not t.default, t.index)), True)
    return UNDECIDED
