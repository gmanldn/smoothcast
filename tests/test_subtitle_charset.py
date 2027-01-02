"""Legacy subtitle code pages decode to the real text, not Windows-1252 mojibake."""
from __future__ import annotations

from pathlib import Path
import random
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import subtitle_charset
import subtitle_cues
import subtitle_encoding


def srt(text: str) -> str:
    """One cue per sentence, as a real file would be laid out."""
    cues = [part.strip() for part in text.split("|") if part.strip()]
    return "\n".join(f"{n}\n00:00:{n:02d},000 --> 00:00:{n:02d},900\n{cue}\n"
                     for n, cue in enumerate(cues, 1))


# language -> (dialogue, code pages that language is saved in)
REGIONAL = {
    "Russian": ("Привет, как дела?|Я не знаю, что тебе сказать.|Мы должны уходить прямо сейчас.|"
                "- Ты куда?|- Домой. <i>Уже поздно</i>, John ждёт в 5 часов.",
                ("cp1251", "koi8_r", "cp866", "iso8859_5")),
    "Russian capitals": ("ВНИМАНИЕ! ВСЕМ ОСТАВАТЬСЯ НА СВОИХ МЕСТАХ.|ЭТО НЕ УЧЕБНАЯ ТРЕВОГА.",
                         ("cp1251", "koi8_r")),
    "Ukrainian": ("Доброго ранку! Як ви себе почуваєте сьогодні?|Їжак із ґудзиком пішов до лісу.|"
                  "Дякую, усе гаразд.", ("cp1251",)),
    "Bulgarian": ("Здравейте, как сте днес?|Не знам какво да ви кажа.|Трябва да тръгваме веднага.",
                  ("cp1251",)),
    "Serbian": ("Добар дан, како сте?|Не знам шта да вам кажем.|Хвала вам пуно, довиђења.", ("cp1251",)),
    "Polish": ("Dzień dobry, jak się masz?|Nie wiem, co mam ci powiedzieć.|Zażółć gęślą jaźń.|"
               "Dziękuję bardzo, już późno.", ("cp1250", "iso8859_2")),
    "Czech": ("Dobrý den, jak se máte?|Nevím, co vám mám říct.|Příliš žluťoučký kůň úpěl ďábelské ódy.",
              ("cp1250", "iso8859_2")),
    "Slovak": ("Dobrý deň, ako sa máte?|Neviem, čo vám mám povedať.|Ďakujem veľmi pekne, dovidenia.",
               ("cp1250", "iso8859_2")),
    "Hungarian": ("Jó napot, hogy van?|Nem tudom, mit mondjak önnek.|Árvíztűrő tükörfúrógép.|"
                  "Köszönöm szépen, őszintén örülök.", ("cp1250", "iso8859_2")),
    "Romanian": ("Bună ziua, ce mai faceţi?|Nu ştiu ce să vă spun.|Vă mulţumesc, în sfârşit sunt acasă.",
                 ("cp1250", "iso8859_2")),
    "Croatian": ("Dobar dan, kako ste?|Ne znam što da vam kažem.|Čovjek je išao kući sa ženom, doviđenja.",
                 ("cp1250", "iso8859_2")),
    "Greek": ("Καλημέρα, τι κάνεις;|Δεν ξέρω τι να σου πω.|Πρέπει να φύγουμε από εδώ αμέσως.",
              ("cp1253", "iso8859_7")),
    "Turkish": ("Merhaba, nasılsın?|Sana ne söyleyeceğimi bilmiyorum.|Çok teşekkür ederim, görüşürüz.|"
                "İyi günler, şimdi gidiyoruz.", ("cp1254",)),
    "Hebrew": ("שלום, מה שלומך?|אני לא יודע מה להגיד לך.|אנחנו חייבים לצאת מכאן מיד.", ("cp1255",)),
    "Arabic": ("مرحبا، كيف حالك؟|لا أعرف ماذا أقول لك.|يجب أن نخرج من هنا فورا.", ("cp1256",)),
    "Latvian": ("Labdien, kā jums klājas?|Es nezinu, ko jums teikt.|Ļoti žēl, ģimene gaida šeit.",
                ("cp1257",)),
    "Lithuanian": ("Laba diena, kaip sekasi?|Nežinau, ką jums pasakyti.|Labai ačiū, įėjimas čia.",
                   ("cp1257",)),
    "Thai": ("สวัสดีครับ คุณสบายดีไหม|ผมไม่รู้จะพูดอะไรกับคุณ|เราต้องออกไปจากที่นี่เดี๋ยวนี้", ("cp874",)),
    "Chinese (simplified)": ("你好，你怎么样？|我不知道该对你说什么。|我们必须马上离开这里。", ("gbk",)),
    "Chinese (traditional)": ("你好，你怎麼樣？|我不知道該對你說什麼。|我們必須馬上離開這裡。", ("big5",)),
    "Japanese": ("こんにちは、お元気ですか？|何を言えばいいのか分かりません。|ジョン、コーヒーを飲みますか？",
                 ("cp932", "euc_jp")),
    "Korean": ("안녕하세요, 어떻게 지내세요?|무슨 말을 해야 할지 모르겠어요.|정말 감사합니다.", ("cp949",)),
}

# Western European text has always been read as Windows-1252 and must stay so.
WESTERN = {
    "French": "Bonjour, comment ça va ?|Où êtes-vous allés ? C'était très drôle, hélas.|À bientôt, garçon.",
    "German": "Guten Tag, wie geht's?|Ich weiß nicht, was ich dir sagen soll.|Größe, Mädchen, Übung.",
    "Spanish": "Buenos días, ¿cómo estás?|No sé qué decirte.|¡Qué pequeño es el niño! Mañana será otro día.",
    "Portuguese": "Bom dia, como você está?|Não sei o que te dizer.|A situação é difícil, irmão.",
    "Italian": "Buongiorno, come stai?|Perché è così, più o meno.|Sarà già lì.",
    "Swedish": "God dag, hur mår du?|Vi måste gå härifrån genast.|Det är för sent.",
    "Danish": "Goddag, hvordan har du det?|Vi må væk herfra.|Det er på tide, sørme.",
    "Finnish": "Hyvää päivää, mitä kuuluu?|Meidän täytyy lähteä täältä heti.|Älä mene sinne yöllä.",
    "Icelandic": "Góðan daginn, hvernig hefurðu það?|Ég veit ekki hvað ég á að segja þér.|Þakka þér kærlega.",
    "English": "He said “hello” — and left…|It’s a café, naïve résumé.|20°C, £5.",
}


class RegionalCodePageTests(unittest.TestCase):
    def test_every_regional_code_page_decodes_to_the_original_text(self):
        for language, (dialogue, codecs) in REGIONAL.items():
            text = srt(dialogue)
            for codec in codecs:
                with self.subTest(language=language, codec=codec):
                    output, detected = subtitle_encoding.decode_srt(text.encode(codec))
                    self.assertEqual(output.decode("utf-8"), text)
                    self.assertIn(detected, subtitle_charset.CODECS)
                    self.assertNotEqual(detected, "cp1252")

    def test_the_reported_mojibake_cases_are_fixed(self):
        # Issue reproducer: these three read as "Ïðèâåò", "Za¿ó³æ" and "ÄãºÃ" before.
        for sentence, codec in (("Привет, как дела? Это проверка субтитров.", "cp1251"),
                                ("Zażółć gęślą jaźń. Dzień dobry, proszę pana.", "cp1250"),
                                ("你好，这是一个字幕测试。", "gbk")):
            with self.subTest(codec=codec):
                text = srt(sentence)
                output, _ = subtitle_encoding.decode_srt(text.encode(codec))
                self.assertEqual(output.decode("utf-8"), text)

    def test_western_european_files_still_read_as_windows_1252(self):
        for language, dialogue in WESTERN.items():
            with self.subTest(language=language):
                text = srt(dialogue)
                output, detected = subtitle_encoding.decode_srt(text.encode("cp1252"))
                self.assertEqual(detected, "cp1252")
                self.assertEqual(output.decode("utf-8"), text)

    def test_a_misleading_name_never_overrides_clear_western_text(self):
        raw = srt(WESTERN["French"]).encode("cp1252")
        for hint in ("rus", "pol", "tur", "ell", "heb", "zho", "jpn", "kor"):
            with self.subTest(hint=hint):
                self.assertEqual(subtitle_charset.detect(raw, hint), "cp1252")

    def test_too_little_evidence_keeps_the_default_unless_the_name_says_otherwise(self):
        # Two accented letters fit French as well as Polish: do not guess...
        polish = srt("Dzień dobry, jak się masz?")
        raw = polish.encode("cp1250")
        self.assertEqual(subtitle_charset.detect(raw), "cp1252")
        # ...but Film.pl.srt settles it.
        self.assertEqual(raw.decode(subtitle_charset.detect(raw, "pol")), polish)
        turkish = srt("Merhaba, nasılsın?")
        self.assertEqual(turkish.encode("cp1254").decode(
            subtitle_charset.detect(turkish.encode("cp1254"), "tur")), turkish)

    def test_single_short_lines_are_enough_for_whole_word_scripts(self):
        for line, codec in (("- Домой.", "cp1251"), ("- Домой.", "koi8_r"), ("Додому.", "cp1251"),
                            ("Љубав је њена џепна ћуд.", "cp1251"), ("הביתה.", "cp1255"),
                            ("إلى أين أنت ذاهب؟ إلى البيت.", "cp1256"), ("Πού πας; Σπίτι.", "cp1253"),
                            ("어디 가세요?", "cp949"), ("집에 가요.", "cp949"),
                            ("もう遅いし、明日は早く起きなきゃ。", "cp932"), ("你要去哪儿？回家。", "gbk")):
            with self.subTest(line=line, codec=codec):
                text = srt(line)
                output, _ = subtitle_encoding.decode_srt(text.encode(codec))
                self.assertEqual(output.decode("utf-8"), text)

    def test_english_with_curly_quotes_is_not_mistaken_for_another_script(self):
        # In cp866 the bytes of ’ “ ” — are Cyrillic capitals: "donТt" must not win,
        # even when the file also has letters no single Western language owns.
        for extra in ("", "|Þór’s Ærøskøbing façade, Ðe."):
            text = srt("“Don’t,” she said — “it’s John’s… isn’t it?”" + extra)
            output, detected = subtitle_encoding.decode_srt(text.encode("cp1252"))
            self.assertEqual((output.decode("utf-8"), detected), (text, "cp1252"))
        text = srt("“Don’t,” she said — “it’s John’s… isn’t it?”|I can’t, won’t, shouldn’t.|"
                   "They’re here; we’ve got to go, he’s right.")
        output, detected = subtitle_encoding.decode_srt(text.encode("cp1252"))
        self.assertEqual((output.decode("utf-8"), detected), (text, "cp1252"))

    def test_free_standing_signs_and_mixed_western_names_stay_windows_1252(self):
        for dialogue in ("That's ¥500 or ¢50, µ-sized. Pokémon! «Très bien»",
                         "El 1º de mayo, la 2ª vez. ¿Cómo? ½ litro, 5 × 3, ±2 §4.",
                         "Ich weiß, das Café von Señor Muñoz ist schön.|"
                         "Björn Ångström späht über die Straße, voilà, ¿qué? São Paulo, Øresund."):
            with self.subTest(dialogue=dialogue[:20]):
                text = srt(dialogue)
                output, detected = subtitle_encoding.decode_srt(text.encode("cp1252"))
                self.assertEqual((output.decode("utf-8"), detected), (text, "cp1252"))

    def test_ascii_and_punctuation_only_input_is_the_default(self):
        for raw in (b"plain", b"", b"caf\xa0 \x97 \x85", b"\x93quoted\x94"):
            self.assertEqual(subtitle_charset.detect(raw), "cp1252")


class DetectorSafetyTests(unittest.TestCase):
    def test_arbitrary_bytes_never_raise_and_always_name_a_known_codec(self):
        rng = random.Random(9264)
        for _ in range(400):
            raw = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 300)))
            codec = subtitle_charset.detect(raw, rng.choice(("", "rus", "zho", "nonsense")))
            self.assertIn(codec, subtitle_charset.CODECS)

    def test_work_is_bounded_by_the_sample_not_the_file(self):
        raw = srt(REGIONAL["Russian"][0]).encode("cp1251")
        big = raw * (subtitle_encoding.MAX_SUBTITLE_BYTES // len(raw))
        self.assertGreater(len(big), 50 * subtitle_charset.SAMPLE_BYTES)
        started = time.thread_time()  # its own work: a busy host stretched 1 s of it to 38 s (#10545)
        self.assertEqual(subtitle_charset.detect(big), "cp1251")
        self.assertLess(time.thread_time() - started, 5.0)  # ~1 s; whole file would take minutes

    def test_sample_cut_inside_a_multibyte_character_is_still_recognised(self):
        raw = srt(REGIONAL["Chinese (simplified)"][0]).encode("gbk")
        big = b"x" * (subtitle_charset.SAMPLE_BYTES - 41) + raw  # an odd offset splits a pair
        for shift in (0, 1):
            self.assertEqual(subtitle_charset.detect(b"y" * shift + big), "gb18030")

    def test_regional_guess_that_fails_on_the_whole_file_falls_back_like_before(self):
        head = srt(REGIONAL["Greek"][0]).encode("cp1253")
        body = head + b"x" * subtitle_charset.SAMPLE_BYTES + b"\xff\n"  # 0xFF: not Greek
        output, detected = subtitle_encoding.decode_srt(body)
        self.assertEqual(detected, "cp1252")
        self.assertTrue(output.endswith("ÿ\n".encode("utf-8")))

    def test_damaged_and_binary_input_is_still_rejected(self):
        for raw in (b"\x81\x81", b"1\n00:00:00,000 --> 00:00:01,000\n\x00NO\n", b"\x00\x01\x02"):
            with self.subTest(raw=raw[:16]), self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.decode_srt(raw)


class StagingAndPreviewTests(unittest.TestCase):
    def test_staging_writes_utf8_and_uses_the_language_in_the_name(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            text = srt(REGIONAL["Russian"][0])
            source = root / "Film.2020.srt"
            source.write_bytes(text.encode("cp1251"))
            staged, codec = subtitle_encoding.stage_srt(source, root / "private" / "subs.srt")
            self.assertEqual((staged.read_text(encoding="utf-8"), codec), (text, "cp1251"))
            short = srt("Dzień dobry, jak się masz?")
            hinted = root / "Film.2020.pl.forced.srt"
            hinted.write_bytes(short.encode("cp1250"))
            staged, codec = subtitle_encoding.stage_srt(hinted, root / "private" / "pl.srt")
            self.assertEqual((staged.read_text(encoding="utf-8"), codec), (short, "cp1250"))

    def test_name_language_reads_only_trailing_tags(self):
        self.assertEqual(subtitle_encoding.name_language(Path("Film.ru.srt")), "rus")
        self.assertEqual(subtitle_encoding.name_language(Path("Film.2020.sdh.el.srt")), "ell")
        self.assertEqual(subtitle_encoding.name_language(Path("Film.en.srt")), "")  # nothing to hint
        self.assertEqual(subtitle_encoding.name_language(Path("ru.srt")), "")  # that is the title
        self.assertEqual(subtitle_encoding.name_language(Path("ru.a.b.c.d.srt")), "")

    def test_cue_preview_and_scrub_index_read_regional_files(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            russian = root / "film.srt"
            russian.write_bytes(srt(REGIONAL["Russian"][0]).encode("cp1251"))
            self.assertEqual(subtitle_encoding.cue_preview(russian), "Привет, как дела?")
            ass = root / "film.ass"
            ass.write_bytes(("[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, "
                             "MarginV, Effect, Text\n"
                             "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Καλημέρα, τι κάνεις;\n"
                             "Dialogue: 0,0:00:04.00,0:00:06.00,Default,,0,0,0,,Δεν ξέρω τι να σου πω.\n"
                             ).encode("cp1253"))
            self.assertEqual(subtitle_encoding.cue_preview(ass), "Καλημέρα, τι κάνεις;")
            cues = subtitle_cues.load_timed_cues(ass)
            self.assertEqual(subtitle_cues.cue_at(cues, 5.0), "Δεν ξέρω τι να σου πω.")
            utf16 = root / "wide.ass"
            utf16.write_bytes(ass.read_bytes().decode("cp1253").encode("utf-16"))
            self.assertEqual(subtitle_cues.cue_at(subtitle_cues.load_timed_cues(utf16), 2.0),
                             "Καλημέρα, τι κάνεις;")

    def test_styled_and_webvtt_captions_are_staged_as_utf8_for_burn_in(self):
        ass = ("[Script Info]\nTitle: Фильм\n\n[Events]\nFormat: Layer, Start, End, Style, Name, "
               "MarginL, MarginR, MarginV, Effect, Text\n"
               "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Привет, как дела?\n"
               "Dialogue: 0,0:00:04.00,0:00:06.00,Default,,0,0,0,,Я не знаю, что тебе сказать.\n")
        vtt = "WEBVTT\n\n00:01.000 --> 00:03.000\n你好，你怎么样？我们必须马上离开这里。\n"
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, text, codec in (("film.ass", ass, "cp1251"), ("film.ssa", ass, "utf-16"),
                                      ("film.vtt", vtt, "gbk"), ("film.ass", ass, "koi8_r")):
                with self.subTest(name=name, codec=codec):
                    source = root / name
                    source.write_bytes(text.encode(codec))
                    staged = subtitle_encoding.stage_raw(source, root / "private" / f"burned{source.suffix}")
                    self.assertEqual(staged.read_bytes().decode("utf-8").lstrip("\ufeff"), text)
                    self.assertEqual(source.read_bytes(), text.encode(codec))  # never rewritten

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not installed")
    def test_ffmpeg_reads_the_staged_copy_of_a_cyrillic_ass_file(self):
        ass = ("[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize\n"
               "Style: Default,Arial,20\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, "
               "MarginR, MarginV, Effect, Text\n"
               "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Привет, как дела?\n")

        def to_srt(path: Path) -> subprocess.CompletedProcess:
            return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-f", "srt", "-"],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)

        with TemporaryDirectory() as folder:
            source = Path(folder) / "film.ass"
            source.write_bytes(ass.encode("cp1251"))
            self.assertNotIn("Привет", to_srt(source).stdout.decode("utf-8", "replace"))  # the defect
            staged = subtitle_encoding.stage_raw(source, Path(folder) / "private" / "burned.ass")
            result = to_srt(staged)
            self.assertEqual(result.returncode, 0, result.stderr[-300:])
            self.assertIn("Привет, как дела?", result.stdout.decode("utf-8"))

    def test_windows_1252_styled_captions_become_utf8_with_line_endings_kept(self):
        # Was staged as the raw byte 0x80, which FFmpeg cannot read as UTF-8.
        with TemporaryDirectory() as folder:
            source = Path(folder) / "film.ass"
            source.write_bytes(b"caption\x80\r\n")
            staged = subtitle_encoding.stage_raw(source, Path(folder) / "private" / "burned.ass")
            self.assertEqual(staged.read_bytes(), "caption\u20ac\r\n".encode("utf-8"))

    def test_staging_leaves_utf8_binary_and_other_formats_byte_identical(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            cases = (("a.ass", "\ufeff[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,D,,0,0,0,,Café\n".encode("utf-8")),
                     ("b.vtt", b"WEBVTT\r\n\r\n00:01.000 --> 00:02.000\r\nplain\r\n"),
                     ("e.ttml", b"caption\x80\r\n"),
                     ("c.ass", b"[Events]\x00\x01\xff\xfe binary \x81"),
                     ("f.ass", b"[Events]\x01\x02 caf\xe9 d\xe9j\xe0"),  # decodable, but not text
                     ("d.ttml", "<tt><body><p>Привет</p></body></tt>".encode("cp1251")))
            for name, raw in cases:
                with self.subTest(name=name):
                    source = root / name
                    source.write_bytes(raw)
                    staged = subtitle_encoding.stage_raw(source, root / "private" / name)
                    self.assertEqual(staged.read_bytes(), raw)

    def test_long_multibyte_preview_is_not_cut_mid_character(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "long.srt"
            text = srt("|".join(["你好，你怎么样？我们必须马上离开这里。"] * 99))
            source.write_bytes((text * 40).encode("gbk"))
            self.assertGreater(source.stat().st_size, subtitle_encoding._PREVIEW_BYTES)
            self.assertEqual(subtitle_encoding.cue_preview(source), "你好，你怎么样？我们必须马上离开这里。")


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize("text, codec", [
    ("שלום עולם זה טקסט עברי", "cp1255"),                                       # short words that also pass for Cyrillic
    ("אני לא יודע מה לומר לך, אדון כהן", "cp1255"),
    ("Он там один, она к нам не придёт", "cp1251"),                              # its к, н, п, у and х are Hebrew's final letters
    ("Je préfère être là où l'été a été annoncé, là-bas, à côté", "cp1252"),
    ("Ma tõesti arvasin, et sa oled juba šokis ja õhtul žürii ees, söör", "cp1257"),  # š and ž pass for Icelandic
    ("你好，这是一个字幕测试。我们今天去哪里吃饭？𠮷野家怎么样", "gb18030"),      # one character that older GBK does not have
])
def test_look_alike_writings_are_told_apart(text, codec):
    raw = f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n".encode(codec)
    assert text in subtitle_encoding.decode_text(raw)[0]
