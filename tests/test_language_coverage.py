"""Language preferences work for the world's languages, not a short list (#9274)."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import language_prefs
import subtitle_search

# What the user may type or a file may carry -> ISO 639-2/T.
EXPECTED = {
    "ben": ["Bengali", "bn", "ben", "Bangla", "বাংলা"],
    "urd": ["Urdu", "ur", "urd"], "pan": ["Punjabi", "pa", "pan"], "mar": ["Marathi", "mr", "mar"],
    "mal": ["Malayalam", "ml", "mal"], "kan": ["Kannada", "kn", "kan"], "guj": ["Gujarati", "gu", "guj"],
    "sqi": ["Albanian", "sq", "alb", "sqi"], "hye": ["Armenian", "hy", "arm", "hye"],
    "eus": ["Basque", "eu", "baq", "eus"], "kat": ["Georgian", "ka", "geo", "kat"],
    "mkd": ["Macedonian", "mk", "mac", "mkd"], "cym": ["Welsh", "cy", "wel", "cym"],
    "mya": ["Burmese", "my", "bur", "mya"], "bod": ["Tibetan", "bo", "tib", "bod"],
    "mri": ["Maori", "mi", "mao", "mri"], "tgl": ["Tagalog", "tl", "tgl", "Filipino", "fil"],
    "swa": ["Swahili", "sw", "swa"], "afr": ["Afrikaans", "af", "afr"], "amh": ["Amharic", "am", "amh"],
    "nor": ["nb", "nn", "nob", "nno", "no", "Norwegian", "Norsk", "Norwegian Bokmål", "nb-NO"],
    "heb": ["he", "iw", "heb", "Hebrew", "עברית"], "ron": ["ro", "rum", "ron", "mo", "Romanian"],
    "srp": ["sr", "srp", "scc", "sr-Latn"], "hrv": ["hr", "hrv", "scr"],
    "deu": ["Deutsch", "de", "ger", "deu", "de-AT"], "spa": ["Español", "espanol", "es-419", "Castellano"],
    "fra": ["Français", "francais", "fr-CA", "fre"], "ita": ["Italiano"], "jpn": ["日本語", "ja"],
    "zho": ["中文", "zh-Hans", "zh_TW", "Chinese (Simplified)", "Simplified Chinese", "Cantonese", "chi"],
    "rus": ["Русский", "ru"], "ara": ["العربية", "ar-EG"], "hin": ["हिन्दी", "hi"],
    "por": ["Português", "pt-BR", "Brazilian Portuguese", "Portuguese (Brazil)", "pt_PT"],
    "kor": ["한국어"], "ell": ["Ελληνικά", "Modern Greek", "gre"], "tur": ["Türkçe", "turkce"],
    "vie": ["Tiếng Việt", "vi"], "ind": ["Bahasa Indonesia", "id"], "fas": ["فارسی", "Farsi", "per"],
}


@pytest.mark.parametrize("code,spellings", EXPECTED.items())
def test_every_spelling_of_a_language_resolves_to_one_code(code, spellings):
    for spelling in spellings:
        assert language_prefs.normalize(spelling) == code, spelling
        assert language_prefs.known(spelling), spelling


def test_no_alias_names_two_languages_and_codes_are_three_letters():
    aliases = Counter(alias for code, row in language_prefs._LANGUAGES.items()
                      for alias in (code, *row.split()))
    assert [alias for alias, count in aliases.items() if count > 1] == []
    assert all(len(code) == 3 and code.isascii() and code.islower() for code in language_prefs._LANGUAGES)
    assert set(language_prefs._PHRASES.values()) <= set(language_prefs._LANGUAGES)
    assert len(language_prefs._LANGUAGES) >= 100


def test_the_original_aliases_keep_their_codes():
    original = {
        "eng": "en english", "fra": "fr fre french", "deu": "de ger german",
        "spa": "es spanish castilian", "ita": "it italian", "por": "pt portuguese",
        "jpn": "ja japanese", "kor": "ko korean", "zho": "zh chi chinese mandarin cmn yue cantonese",
        "rus": "ru russian", "ara": "ar arabic", "hin": "hi hindi", "nld": "nl dut dutch flemish",
        "swe": "sv swedish", "nor": "no norwegian nob nno", "dan": "da danish",
        "fin": "fi finnish", "pol": "pl polish", "tur": "tr turkish", "ces": "cs cze czech",
        "ell": "el gre greek", "heb": "he hebrew", "hun": "hu hungarian",
        "ron": "ro rum romanian", "tha": "th thai", "vie": "vi vietnamese",
        "ind": "id indonesian", "ukr": "uk ukrainian", "cat": "ca catalan",
        "bul": "bg bulgarian", "hrv": "hr croatian", "srp": "sr serbian",
        "slk": "sk slo slovak", "slv": "sl slovenian", "fas": "fa per persian farsi",
        "isl": "is ice icelandic", "lav": "lv latvian", "lit": "lt lithuanian",
        "est": "et estonian", "msa": "ms may malay", "tam": "ta tamil", "tel": "te telugu",
    }
    for code, row in original.items():
        for alias in (code, *row.split()):
            assert language_prefs.normalize(alias) == code, alias


def test_unknown_undetermined_and_non_text_are_unchanged():
    assert language_prefs.normalize("Klingon") == "klingon"
    assert language_prefs.normalize("xx") == "xx"
    assert not language_prefs.known("xx") and not language_prefs.known("se")  # "se" is Sweden, not a language
    for value in ("", "und", "mis", "mul", "zxx", "Unknown", None, 7):
        assert language_prefs.normalize(value) == ""
    assert language_prefs.normalize("x" * 41) == ""


def _track(index, language, *, forced=False, default=False, title=""):
    return SimpleNamespace(index=index, language=language, forced=forced, default=default, title=title)


@pytest.mark.parametrize("typed,tag", [("Bengali", "ben"), ("bn", "ben"), ("Malayalam", "mal"),
                                       ("ur", "urd"), ("sq", "alb"), ("nb", "nor"), ("iw", "heb"),
                                       ("Deutsch", "ger"), ("Brazilian Portuguese", "por")])
def test_a_preference_selects_the_matching_audio_and_subtitle_track(typed, tag):
    # Reproducer: the preference was silently ignored and the default track played.
    prefs = language_prefs.prefs_from_config({"preferred_audio_languages": [typed],
                                              "preferred_subtitle_languages": [typed]})
    audio = [_track(0, "eng", default=True), _track(1, tag)]
    assert language_prefs.choose_audio(audio, prefs).index == 1
    subs = [_track(0, "eng", default=True), _track(1, tag)]
    decision = language_prefs.choose_subtitle(subs, prefs, audio[0])
    assert decision.decided and decision.track.index == 1


def test_sidecar_tags_in_the_new_languages_follow_the_preference(tmp_path):
    (tmp_path / "Film.mkv").write_bytes(b"")
    for name in ("Film.en.srt", "Film.bn.srt", "Film.urd.srt"):
        (tmp_path / name).write_bytes(b"x")
    assert subtitle_search.find_subtitle(tmp_path / "Film.mkv", [tmp_path], ["Bengali"]).name == "Film.bn.srt"
    assert subtitle_search.find_subtitle(tmp_path / "Film.mkv", [tmp_path], ["ur"]).name == "Film.urd.srt"


@pytest.mark.parametrize("name,language", [
    ("My Film in English.srt", "english"), ("2_English.srt", "english"), ("is it so - French.srt", "french"),
    ("eng.srt", "eng"), ("3_my.srt", "my"),
])
def test_loose_names_prefer_the_spelled_out_language_over_short_codes(name, language):
    assert subtitle_search.language_of(name, "Film", loose=True) == language


def test_dotted_tags_still_take_the_first_language():
    assert subtitle_search.language_of("Film.my.srt", "Film") == "my"
    assert subtitle_search.language_of("Film.en.forced.srt", "Film") == "en"
