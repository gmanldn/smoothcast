"""P0 #16: subtitle text encoding, private staging and sender integration."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import streamer
import subtitle_encoding
import subtitle_upload


CAPTION = "1\n00:00:00,000 --> 00:00:01,000\nCafé déjà vu\n"


class SubtitleEncodingTests(unittest.TestCase):
    def test_utf8_and_utf8_bom_round_trip(self):
        for codec in ("utf-8", "utf-8-sig"):
            with self.subTest(codec=codec):
                output, detected = subtitle_encoding.decode_srt(CAPTION.encode(codec))
                self.assertEqual(detected, codec)
                self.assertEqual(output.decode("utf-8"), CAPTION)

    def test_utf16_bom_both_endiannesses_and_without_bom(self):
        for codec in ("utf-16", "utf-16-le", "utf-16-be"):
            with self.subTest(codec=codec):
                raw = CAPTION.encode(codec)
                output, detected = subtitle_encoding.decode_srt(raw)
                self.assertEqual(output.decode("utf-8"), CAPTION)
                self.assertEqual(detected, codec)

    def test_one_damaged_letter_does_not_cost_the_film_its_subtitles(self):
        text = "1\n00:00:00,000 --> 00:00:01,000\n" + "Привет, как дела сегодня?\n" * 5
        whole = text.encode("utf-8")
        cut = whole.replace("дела".encode(), "дела".encode()[:-1], 1)
        for raw in (cut, b"\xef\xbb\xbf" + cut):
            output, _codec = subtitle_encoding.decode_srt(raw)
            self.assertEqual(output.decode("utf-8"), text.replace("дела", "дел\ufffd", 1))
        for other in ("cp1251", "koi8_r", "cp866"):           # these stay what they are
            self.assertEqual(subtitle_encoding.decode_srt(text.encode(other)), (whole, other))
        with self.assertRaises(subtitle_encoding.SubtitleEncodingError):        # too much is damaged to trust any of it
            subtitle_encoding.decode_srt(whole.replace("дела".encode(), "дела".encode()[:-1]))

    def test_the_end_mark_of_dos_programs_is_not_part_of_the_words(self):
        for end in (b"\x1a", b"\0\0", b"\r\n\x1a\x1a"):
            output, _codec = subtitle_encoding.decode_srt(CAPTION.encode("utf-8") + end)
            self.assertEqual(output.decode("utf-8").rstrip(), CAPTION.rstrip())

    def test_legacy_windows_1252_preserves_accents(self):
        output, detected = subtitle_encoding.decode_srt(CAPTION.encode("cp1252"))
        self.assertEqual(detected, "cp1252")
        self.assertEqual(output.decode("utf-8"), CAPTION)

    def test_normalises_crlf_and_cr_without_touching_text(self):
        raw = CAPTION.replace("\n", "\r\n").encode("utf-16")
        output, _ = subtitle_encoding.decode_srt(raw)
        self.assertEqual(output, CAPTION.encode("utf-8"))

    def test_rejects_empty_truncated_binary_damaged_utf16_and_excess(self):
        invalid = [
            b"", b"\x00\x01\x02", b"not SRT text",
            b"\xff\xfe\x31", b"\x81\x81",
            b"1\n00:00:00,000 --> 00:00:01,000\n\x00NO\n",
            b"0" * (subtitle_encoding.MAX_SUBTITLE_BYTES + 1),
        ]
        for raw in invalid:
            with self.subTest(raw=raw[:24]), self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.decode_srt(raw)

    def test_atomic_private_staging_and_original_is_unchanged(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "movie.srt"
            private = root / "private" / "receiver_subs.srt"
            original = CAPTION.encode("utf-16-le")
            source.write_bytes(original)
            target, encoding = subtitle_encoding.stage_srt(source, private)
            self.assertEqual(encoding, "utf-16-le")
            self.assertEqual(target, private)
            self.assertEqual(target.read_bytes(), CAPTION.encode("utf-8"))
            self.assertEqual(source.read_bytes(), original)
            if os.name != "nt":
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            source.write_bytes(b"not an SRT")
            with self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.stage_srt(source, private)
            self.assertEqual(private.read_bytes(), CAPTION.encode("utf-8"))
            self.assertFalse(list(private.parent.glob(".smoothcast-srt-*")))

    def test_rejects_large_source_before_copying(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "oversize.srt"
            with source.open("wb") as handle:
                handle.truncate(subtitle_encoding.MAX_SUBTITLE_BYTES + 1)
            destination = root / "private" / "sub.srt"
            with self.assertRaisesRegex(subtitle_encoding.SubtitleEncodingError, "16 MiB"):
                subtitle_encoding.stage_srt(source, destination)
            self.assertFalse(destination.exists())


class SubtitleSenderIntegrationTests(unittest.TestCase):
    def test_direct_cast_receives_private_utf8_and_keeps_original_state_path(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "captions.srt"
            source.write_bytes(CAPTION.encode("utf-16"))
            media = streamer.MediaInfo(path=root / "video.mp4", duration=50)
            session = streamer.Session()
            proc = mock.MagicMock()
            proc.poll.return_value = 0
            proc.returncode = 0
            with mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer, "_save_session"), \
                 mock.patch.object(streamer.time, "sleep"), \
                 mock.patch.object(session, "_await_receiver"), \
                 mock.patch.object(streamer.subprocess, "Popen", return_value=proc) as popen:
                session.start_direct(
                    media, device="TV", subs_file=source,
                    subs_disabled=False, title="Film",
                )
            args = popen.call_args.args[0]
            self.assertEqual(args[args.index("-s") + 1], str(root / "receiver_subs.srt"))
            self.assertEqual((root / "receiver_subs.srt").read_bytes(), CAPTION.encode("utf-8"))
            self.assertEqual(session.state.subs, str(source))

    def test_transcode_external_receiver_and_burn_in_both_normalise_srt(self):
        original = (
            "1\n00:00:00,000 --> 00:00:01,000\nBefore seek\n\n"
            "2\n00:00:11,000 --> 00:00:13,000\nCafé déjà vu\n\n"
            "3\n00:00:14,000 --> 00:00:15,000\nAprès\n\n"
        )
        # Independent oracle: the receiver plays a stream beginning at 12 s.
        # Burn-in uses the source timeline; receiver sidecar uses stream time.
        receiver = (
            "1\n00:00:00,000 --> 00:00:01,000\nCafé déjà vu\n\n"
            "2\n00:00:02,000 --> 00:00:03,000\nAprès\n\n"
        )
        for burn in (False, True):
            with self.subTest(burn=burn), TemporaryDirectory() as folder:
                root = Path(folder)
                source = root / "captions.srt"
                source.write_bytes(original.encode("cp1252"))
                media = streamer.MediaInfo(
                    path=root / "video.mkv", duration=50.0,
                    pix_fmt="yuv420p", width=1280, height=720,
                )
                session = streamer.Session()
                proc = mock.MagicMock()
                proc.pid = 12345
                proc.poll.return_value = None
                with mock.patch.object(streamer, "ROOT", root), \
                     mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
                     mock.patch.object(streamer, "FFMPEG_LOG", root / "ffmpeg.log"), \
                     mock.patch.object(streamer, "host_ip", return_value="192.168.1.7"), \
                     mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
                     mock.patch.object(streamer, "_save_session"), \
                     mock.patch.object(session, "_start_server"), \
                     mock.patch.object(session, "_wait_for_segments", return_value=True), \
                     mock.patch.object(streamer.time, "sleep"), \
                     mock.patch.object(session, "_await_receiver"), \
                     mock.patch.object(streamer.subprocess, "Popen", return_value=proc) as popen:
                    session.start_transcode(
                        media, 12, device="TV", quality="balanced",
                        audio_profile="original", subs_file=source,
                        burn_subs=burn, title="Film",
                    )
                media_path = root / ("burned_subs.srt" if burn else "receiver_subs.srt")
                self.assertEqual(media_path.read_bytes(), (original if burn else receiver).encode("utf-8"))
                caster_args = popen.call_args_list[-1].args[0]
                if burn:
                    self.assertIn("--no-subs", caster_args)
                    self.assertIn("subtitles=filename=burned_subs.srt",
                                  " ".join(popen.call_args_list[0].args[0]))
                else:
                    self.assertEqual(caster_args[caster_args.index("-s") + 1],
                                     str(media_path))
                self.assertEqual(session.state.subs, str(source))
                self.assertEqual(source.read_bytes(), original.encode("cp1252"))

    def test_failed_srt_does_not_spawn_cast_process(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "broken.srt"
            source.write_bytes(b"garbled")
            media = streamer.MediaInfo(path=root / "video.mp4", duration=50)
            with mock.patch.object(streamer, "ROOT", root), \
                 mock.patch.object(streamer.subprocess, "Popen") as popen:
                with self.assertRaisesRegex(streamer.StreamError, "timestamp"):
                    streamer.Session().start_direct(
                        media, device="TV", subs_file=source,
                        subs_disabled=False, title="Film",
                    )
            popen.assert_not_called()

    def test_ffmpeg_can_burn_normalised_caption_if_libass_is_available(self):
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            self.skipTest("FFmpeg not installed on this test host")
        filters = subprocess.run(
            [ffmpeg, "-hide_banner", "-filters"],
            capture_output=True, text=True, timeout=10,
        )
        if " subtitles " not in filters.stdout:
            self.skipTest("This FFmpeg build does not include the subtitles/libass filter")
        with TemporaryDirectory() as folder:
            root = Path(folder)
            original = root / "source.srt"
            original.write_bytes(CAPTION.encode("utf-16"))
            staged, _ = subtitle_encoding.stage_srt(original, root / "staged.srt")
            args = [
                ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=160x90:r=5:d=0.4",
                "-vf", f"subtitles=filename={staged.name}", "-frames:v", "1",
                "-f", "null", "-",
            ]
            # Match the production staging contract: a safe relative filename
            # avoids FFmpeg's drive-colon and backslash filter escaping.
            result = subprocess.run(args, cwd=staged.parent, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr[:1000])


if __name__ == "__main__":
    unittest.main()


def test_cue_preview_survives_a_multibyte_character_split_at_the_read_limit(tmp_path):
    """A 64 KiB read that cuts a UTF-8 character must not flip the file to cp1252 (#5962)."""
    head = "1\n00:00:01,000 --> 00:00:02,000\nCafé crème\n\n".encode()
    fill = 64 * 1024 - len(head) - 1
    for name in ("a.srt", "a.vtt"):
        body = head + b"a" * fill + "é".encode() + b" tail\n"
        source = tmp_path / name
        source.write_bytes(body if name.endswith("srt") else b"WEBVTT\n\n" + body.replace(b"1\n", b"", 1))
        assert len(body) > 64 * 1024
        assert subtitle_encoding.cue_preview(source) == "Café crème", name


def test_cue_preview_still_reads_a_large_windows_1252_file(tmp_path):
    head = "1\n00:00:01,000 --> 00:00:02,000\nCafé crème\n\n".encode("cp1252")
    source = tmp_path / "w.srt"
    source.write_bytes(head + b"a" * (70 * 1024))
    assert subtitle_encoding.cue_preview(source) == "Café crème"


class UploadedSubtitleTests(unittest.TestCase):
    def test_srt_and_vtt_normalize_to_same_idempotent_utf8(self):
        expected = "1\n00:00:01,000 --> 00:00:02,500\nBonjour 世界\n\n".encode()
        for raw, suffix in (
            ("9\r\n00:00:01,000 --> 00:00:02,500\r\n<i> Bonjour 世界 </i>\r\n".encode("utf-16"), ".srt"),
            ("WEBVTT\n\nintro\n00:01.000 --> 00:02.500 line:0\n<v Speaker>Bonjour 世界\n".encode(), ".vtt"),
        ):
            with self.subTest(suffix=suffix):
                self.assertEqual(subtitle_encoding.normalize_uploaded_sidecar(raw, suffix), expected)
        self.assertEqual(subtitle_encoding.normalize_uploaded_sidecar(expected, ".srt"), expected)

    def test_accepts_common_real_world_files(self):
        cue = "1\n00:00:01,000 --> 00:00:02,500\n{}\n\n"
        for raw, suffix, text in (
            ("WEBVTT\nKind: captions\nLanguage: en\n\n00:01.000 --> 00:02.500\nHi", ".vtt", "Hi"),
            ("1\n0:00:01.000 --> 0:00:02.500\nHi", ".srt", "Hi"),
            ("1\n00:00:01,000 --> 00:00:02,500\n>> NARRATOR: x > 3", ".srt", ">> NARRATOR: x > 3"),
            ("WEBVTT\n\n00:01.000 --> 00:02.500\n&gt;&gt; Hi", ".vtt", ">> Hi"),
        ):
            with self.subTest(raw=raw[:40]):
                done = subtitle_encoding.normalize_uploaded_sidecar(raw.encode(), suffix)
                self.assertEqual(done, cue.format(text).encode())
                self.assertEqual(subtitle_encoding.normalize_uploaded_sidecar(done, ".srt"), done)

    def test_the_wider_rules_still_reject_broken_files(self):
        for raw, suffix in (
            ("WEBVTT\nKind: captions\n00:01.000 --> 00:02.000\nHi", ".vtt"),  # no blank line
            ("WEBVTT\nKind: a --> b\n\n00:01.000 --> 00:02.000\nHi", ".vtt"),
            ("WEBVTT\nKind: captions", ".vtt"),
            ("1\n:00:01,000 --> 0:00:02,000\nHi", ".srt"),
            ("1\n0:00:01;000 --> 0:00:02,000\nHi", ".srt"),
            ("1\n0:00:01.00 --> 0:00:02.000\nHi", ".srt"),
            ("1\n0:00:01,000 --> 0:00:02,000\n<i Hi", ".srt"),
            ("1\n0:00:01,000 --> 0:00:02,000\n--<b>></b>> Hi", ".srt"),
        ):
            with self.subTest(raw=raw), self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.normalize_uploaded_sidecar(raw.encode(), suffix)

    def test_rejects_malformed_cues_without_accepting_a_valid_prefix(self):
        good = b"1\n00:00:01,000 --> 00:00:02,000\nValid\n\n"
        for bad in (
            b"2\n00:60:01,000 --> 01:00:02,000\nBad",
            b"2\n00:00:03,000 --> 00:00:02,000\nBad",
            b"2\n00:00:02,000 --> 00:00:02,000\nBad",
            b"2\n00:00:03,000 --> 00:00:04,000\n",
            b"2\n00:00:03,000 --> 00:00:04,000\nBroken --> cue",
            b"2\n00:00:03,000 --> 00:00:04,000\nA&#10;&#10;B",
            b"2\n00:00:03,000 --> 00:00:04,000\n&amp;lt;tag&amp;gt;",
            b"2\n00:00:03,000 --> 00:00:04,000\nA\x00B",
            b"2\n00:00:03,000 --> 00:00:04,000\n" + b"x" * 4097,
            b"2\n00:00:03,000 --> 00:00:04,000 X1:5\nBad",
        ):
            with self.subTest(bad=bad[:80]), self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.normalize_uploaded_sidecar(good + bad, ".srt")

    def test_rejects_untrusted_vtt_metadata_and_invalid_file_types(self):
        for raw, suffix in (
            (b"not WEBVTT\n\n00:01.000 --> 00:02.000\nHi", ".vtt"),
            (b"WEBVTT\nSTYLE\n", ".vtt"),
            (b"WEBVTT\n\nSTYLE\n::cue {color:red}\n\n00:01.000 --> 00:02.000\nHi", ".vtt"),
            (b"WEBVTT\n\n00:01.000 --> 00:02.000\n\xff", ".vtt"),
            (CAPTION.encode(), ".ass"),
            (b"", ".srt"),
            (b"x" * (subtitle_encoding.MAX_UPLOAD_BYTES + 1), ".srt"),
        ):
            with self.subTest(suffix=suffix, raw=raw[:30]), self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.normalize_uploaded_sidecar(raw, suffix)

    def test_cue_count_is_bounded(self):
        with mock.patch.object(subtitle_upload, "MAX_UPLOAD_CUES", 1):
            with self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.normalize_uploaded_sidecar((CAPTION + "\n" + CAPTION).encode(), ".srt")

    def test_private_staging_unique_names_and_revalidates_content(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            one = subtitle_encoding.stage_uploaded_sidecar(CAPTION.encode(), ".srt", root)
            two = subtitle_encoding.stage_uploaded_sidecar(CAPTION.encode(), ".srt", root)
            self.assertNotEqual(one, two)
            self.assertEqual(one.parent, root)
            self.assertEqual(one.suffix, ".srt")
            if os.name != "nt":
                self.assertEqual(one.stat().st_mode & 0o777, 0o600)
            subtitle_encoding.validate_staged_upload(one)
            one.write_bytes(b"garbled")
            with self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.validate_staged_upload(one)
            with self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.stage_uploaded_sidecar(b"invalid", ".srt", root)
            self.assertEqual(set(root.iterdir()), {one, two})

    @unittest.skipIf(os.name == "nt", "POSIX permissions and symlink test")
    def test_refuses_nonprivate_storage_and_symlink(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            public = root / "public"
            public.mkdir(mode=0o755)
            with self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.stage_uploaded_sidecar(CAPTION.encode(), ".srt", public)
            alias = root / "alias"
            alias.symlink_to(root, target_is_directory=True)
            with self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                subtitle_encoding.stage_uploaded_sidecar(CAPTION.encode(), ".srt", alias)
            self.assertFalse(list(root.glob("*.srt")))


class CastSidecarLifetimeTests(unittest.TestCase):
    def test_retain_through_restart_and_delete_on_replacement_or_stop(self):
        with TemporaryDirectory() as folder:
            owner = subtitle_encoding.CastSidecars(Path(folder) / "uploads")
            first = owner.stage(CAPTION.encode(), ".srt")
            owner.retain(first)
            self.assertTrue(first.exists())
            owner.retain(first)
            self.assertTrue(first.exists())
            second = owner.stage(CAPTION.encode(), ".srt")
            owner.retain(second)
            self.assertFalse(first.exists())
            self.assertTrue(second.exists())
            owner.retain()
            self.assertFalse(second.exists())
            self.assertEqual(list((Path(folder) / "uploads").iterdir()), [])

    def test_failed_preparation_does_not_delete_active_or_foreign_file(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            owner = subtitle_encoding.CastSidecars(root / "uploads")
            first = owner.stage(CAPTION.encode(), ".srt")
            owner.retain(first)
            second = owner.stage(CAPTION.encode(), ".srt")
            with self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                owner.stage(CAPTION.encode(), ".srt")
            foreign = root / "original.srt"
            foreign.write_bytes(CAPTION.encode())
            with self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                owner.retain(foreign)
            owner.discard_pending(second)
            self.assertTrue(first.exists())
            self.assertFalse(second.exists())
            owner.discard_active(foreign)
            owner.retain()
            self.assertTrue(foreign.exists())

    def test_stop_fences_staging_that_completes_late(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading

        with TemporaryDirectory() as folder:
            root = Path(folder) / "uploads"
            owner = subtitle_encoding.CastSidecars(root)
            started, release = threading.Event(), threading.Event()
            stage = subtitle_encoding.stage_uploaded_sidecar

            def slow_stage(*args):
                started.set()
                if not release.wait(5):
                    raise RuntimeError("fixture timed out")
                return stage(*args)

            with mock.patch.object(subtitle_upload, "stage_uploaded_sidecar", slow_stage):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(owner.stage, CAPTION.encode(), ".srt")
                    try:
                        self.assertTrue(started.wait(5))
                        owner.retain()
                        with self.assertRaises(subtitle_encoding.SubtitleEncodingError):
                            owner.stage(CAPTION.encode(), ".srt")
                    finally:
                        release.set()
                    with self.assertRaisesRegex(subtitle_encoding.SubtitleEncodingError, "Playback changed"):
                        future.result(timeout=5)
            self.assertEqual(list(root.iterdir()), [])
            path = owner.stage(CAPTION.encode(), ".srt")
            self.assertTrue(path.exists())
            owner.retain()
