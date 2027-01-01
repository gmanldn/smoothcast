"""Character-set detection for legacy (non-Unicode) subtitle text.

Many subtitle files in the wild are still saved in a regional code page.
Reading them as Windows-1252 "works" but shows nonsense (Russian becomes
``Ïðèâåò``). ``detect`` picks the code page whose decoded text best fits a
language written with it; Windows-1252 stays the answer unless another
candidate is clearly better, so Western files behave as before.

Standard library only: no GTK, network or third-party detector. Work is linear
in a capped sample. Unicode (UTF-8/UTF-16) is decided by the caller first.
"""
from __future__ import annotations

import codecs
import re

SAMPLE_BYTES = 64 * 1024
DEFAULT = "cp1252"
_MARGIN = 0.15      # a rival must beat Windows-1252 by this much
_MINIMUM = 0.5      # and be at least this plausible in its own right
_EVIDENCE = 4       # non-ASCII letters needed before leaving the default
_HINT_BONUS = 0.25

# Typographic marks that say nothing about the language.
_NEUTRAL = frozenset("\u00a0\u00ad«»“”„‘’‚–—…·•°©®™€£")
_SIGNS = frozenset("µªº")  # letters to Unicode, signs to a reader

_FINAL = re.compile(r"[ךםןףץ](?![א-ת])")       # five Hebrew letters have a form used only at the end of a word
_NOT_HEBREW = re.compile(r"[ךםןףץ][א-ת]|[א-ת][A-Za-z]|[A-Za-z][א-ת]")


def _letters(text: str) -> dict[str, float]:
    return dict.fromkeys(text, 1.0)


def _ranked(text: str, rare: str = "") -> dict[str, float]:
    """Weights for letters listed most frequent first: 1.0 falling to 0.1.

    Bytes read in the right script land on its common letters; read in the
    wrong one they scatter, so the mean weight separates look-alike scripts.
    """
    weights = dict.fromkeys(rare, 0.1)
    weights.update((ch, 1.0 - 0.9 * rank / (len(text) - 1)) for rank, ch in enumerate(text))
    return weights


_CYRILLIC = _ranked("оеаинтсрвлкмдпуяыьгзбчйхжшюцщэфъё", "іїєґўђјљњћџѓќѕ")
_GREEK = _ranked("αοιετσνηυρπκμλςίόάέωδήγύχθώφβξζψ", "ϊϋΐΰ")
_HEBREW = _ranked("יוהלארתמשבנםדכעחקפןסגטזצךףץ")
_ARABIC = _ranked("اليمونرتبةعدسفهكقأحجشطصىخإزثضغذءئظؤآ", "پچژگکی" "ًٌٍَُِّْ")
_THAI = _ranked("านร่อ้กเัีงมยวิสทดลคบุตหูไป็ืะ์แึจชขพใโผถซศฟำภธๆณฉษญฐ",
                "".join(chr(code) for code in (*range(0x0E01, 0x0E3B), *range(0x0E40, 0x0E5C))))

_WESTERN = (
    "àâæçéèêëîïôœùûüÿ", "äöüß", "áéíñóúü¿¡", "áâãàçéêíóôõú", "àèéìíîòóùú",
    "åäöæøé", "éèëïöüáó", "áðéíóúýþæö", "õäöüšž", "àçèéíïòóúü",
)
_CENTRAL = (
    "ąćęłńóśźż", "áčďéěíňóřšťúůýž", "áäčďéíĺľňóôŕšťúýž", "áéíóöőúüű",
    "ăâîşţșț", "čćđšž",
)
_TURKISH = ("çğıöşüâîûİ",)
_BALTIC = ("āčēģīķļņšūž", "ąčęėįšųūž", "õäöüšž")

# (codec, alphabets, sparse). ``sparse`` marks Latin-script languages, where
# accented letters sit among ASCII ones; other scripts fill whole words.
_SINGLE_BYTE: tuple[tuple[str, tuple[dict[str, float], ...], bool], ...] = (
    ("cp1252", tuple(_letters(text) for text in _WESTERN), True),
    ("cp1250", tuple(_letters(text) for text in _CENTRAL), True),
    ("cp1251", (_CYRILLIC,), False),
    ("cp1253", (_GREEK,), False),
    ("cp1254", tuple(_letters(text) for text in _TURKISH), True),
    ("cp1255", (_HEBREW,), False),
    ("cp1256", (_ARABIC,), False),
    ("cp1257", tuple(_letters(text) for text in _BALTIC), True),
    ("iso8859_2", tuple(_letters(text) for text in _CENTRAL), True),
    ("koi8_r", (_CYRILLIC,), False),
    ("cp866", (_CYRILLIC,), False),
    ("iso8859_5", (_CYRILLIC,), False),
    ("cp874", (_THAI,), False),
)

_COMMON_HAN = frozenset(
    "的一是不了人我在有他这为之大来以个中上们到说国和地也子时道出而要于就下得可你年生自会那后能对着事其里所去行过家"
    "十用发天如然作方成者多日都三小军二无同么经法当起与好看学进种将还分此心前面又定见只主没公从"
    "這為來個們說國時會後對著裡過發無麼經當與學進種將還見沒從"
    "吗吧呢啊哦嗯什怎样谢请问题东西现点开关听话让给想知很真快走吃喝爱她它您谁哪"
    "嗎樣謝請問題東現點開關聽話讓給愛誰")
_MULTI_BYTE = ("gb18030", "big5", "cp932", "euc_jp", "cp949")  # the superset of GBK: one rare character must not rule it out

# ISO 639-2/T language of a sidecar name -> code pages worth a small bonus.
_HINTS = {
    **dict.fromkeys(("rus", "ukr", "bul", "srp", "bel", "mkd"), ("cp1251", "koi8_r", "cp866", "iso8859_5")),
    **dict.fromkeys(("pol", "ces", "slk", "hun", "ron", "hrv", "slv"), ("cp1250", "iso8859_2")),
    "ell": ("cp1253",), "tur": ("cp1254",), "heb": ("cp1255",),
    "ara": ("cp1256",), "fas": ("cp1256",), "tha": ("cp874",),
    "lav": ("cp1257",), "lit": ("cp1257",), "est": ("cp1257",),
    "zho": ("gb18030", "big5"), "jpn": ("cp932", "euc_jp"), "kor": ("cp949",),
}
LANGUAGES = frozenset(_HINTS)
CODECS = frozenset({name for name, _alphabets, _sparse in _SINGLE_BYTE}
                   | set(_MULTI_BYTE))


def _decode(sample: bytes, codec: str) -> str | None:
    """Strictly decode a sample that may end inside a multi-byte character."""
    try:
        return codecs.getincrementaldecoder(codec)("strict").decode(sample, False)
    except (UnicodeDecodeError, LookupError):
        return None


def _apart(ch: str) -> bool:
    """A neighbour that leaves a sign free-standing: a gap, digit or plain punctuation."""
    return ch in _NEUTRAL or (ch < "\x80" and not ch.isalpha())


def _alphabet_score(text: str, weights: dict[str, float], sparse: bool) -> tuple[float, int]:
    """Mean fit of the non-ASCII characters to one alphabet, and how many counted."""
    total = 0.0
    counted = 0
    run = 0
    previous = ""
    for index, ch in enumerate(text):
        if ch < "\x80":
            run = 0
            previous = ch
            continue
        following = text[index + 1:index + 2]
        weight = weights.get(ch)
        if weight is None:
            weight = weights.get(ch.lower())
        if weight is not None:
            counted += 1
            run += 1
            total += weight
            if ch.isupper() and previous.islower():
                total -= 1.0  # "оПХБЕР": case flipped by the wrong code page
            if sparse and run > 2:
                total -= 1.5  # whole words of accents are another script
        elif ch in _NEUTRAL or (ch in _SIGNS or not ch.isalpha()) and ch.isprintable() \
                and _apart(previous) and _apart(following):
            run = 0  # typography, or a free-standing sign such as "¥500" or "5 × 3"
        else:  # a foreign letter, a sign inside a word ("Za¿ó³æ") or a control code
            counted += 1
            run = run + 1 if ch.isalpha() else 0
            total -= 1.0 if ch.isprintable() else 2.0
        previous = ch
    return (total / counted if counted else 0.0), counted


def _single_byte_score(text: str, alphabets: tuple[dict[str, float], ...],
                       sparse: bool) -> tuple[float, int]:
    return max(_alphabet_score(text, weights, sparse) for weights in alphabets)


def _hebrew_spelling(text: str) -> float:
    """Cyrillic read as Hebrew has end-of-word letters anywhere; accented Latin has single letters in Latin words."""
    wrong, ending = len(_NOT_HEBREW.findall(text)), len(_FINAL.findall(text))
    if wrong * 10 > ending:
        return -0.5
    return 0.25 if ending else 0.0


def _multi_byte_score(text: str, codec: str) -> tuple[float, int]:
    """Fit of decoded text to Chinese, Japanese or Korean writing."""
    han = kana = hangul = common = other = 0
    for ch in text:
        if ch < "\x80":
            continue
        if "\u4e00" <= ch <= "\u9fff":
            han += 1
            common += ch in _COMMON_HAN
        elif "\u3040" <= ch <= "\u30ff":
            kana += 1
        elif "\uac00" <= ch <= "\ud7a3":
            hangul += 1
        elif not ("\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uff60" or ch in _NEUTRAL):
            other += 1  # not CJK punctuation or full-width forms either
    letters = han + kana + hangul + other
    if not letters:
        return 0.0, 0
    if codec == "cp949":  # Korean subtitles are Hangul; Hanja is the sign of another language
        return (hangul - han - 2.0 * other) / letters, letters
    score = (han + kana - 2.0 * other) / letters
    if codec in {"cp932", "euc_jp"}:  # Japanese always carries kana
        return (score if kana >= 0.15 * letters else score * 0.2), letters
    # Chinese: bytes read in the wrong code page give rare characters, not everyday ones.
    return score * min(1.0, common / (0.3 * han)) if han else 0.0, letters


def detect(data: bytes, language: str = "") -> str:
    """Best codec name for non-Unicode subtitle bytes; never raises.

    ``language`` is an optional ISO 639-2/T code (from the sidecar's name) that
    nudges close calls. The result is one of ``CODECS``; the caller still
    decodes strictly and reports damaged input itself.
    """
    sample = bytes(data[:SAMPLE_BYTES])
    hinted = _HINTS.get(language, ())
    default_text = _decode(sample, DEFAULT)
    default_score = 0.0
    best_codec = ""
    best_score = float("-inf")
    for codec, alphabets, sparse in _SINGLE_BYTE:
        text = default_text if codec == DEFAULT else _decode(sample, codec)
        if text is None:
            continue
        score, counted = _single_byte_score(text, alphabets, sparse)
        if codec == DEFAULT:
            default_score = score
            if not counted:
                return DEFAULT  # only ASCII and punctuation: nothing to decide
            continue
        if counted < (1 if codec in hinted else _EVIDENCE):
            continue
        if codec == "cp1255":
            score += _hebrew_spelling(text)
        if codec == "cp1257" and score > 0.99 > default_score:
            score += _MARGIN    # nothing out of place here, and something is as Western text (Estonian š and ž)
        if codec in hinted:
            score += _HINT_BONUS
        if score > best_score:
            best_codec, best_score = codec, score
    for codec in _MULTI_BYTE:
        text = _decode(sample, codec)
        if text is None:
            continue
        score, counted = _multi_byte_score(text, codec)
        if counted < 2:
            continue
        if codec in hinted:
            score += _HINT_BONUS
        if score > best_score:
            best_codec, best_score = codec, score
    if not best_codec or best_score < _MINIMUM:
        return DEFAULT
    if default_text is not None and best_score < default_score + _MARGIN:
        return DEFAULT
    return best_codec
