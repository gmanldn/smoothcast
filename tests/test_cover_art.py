"""Embedded cover art for audio tracks (#130)."""
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

import screenshot


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class CoverArtTests(unittest.TestCase):
    def _run(self, *args):
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
                       check=True)

    def test_extracts_embedded_art_and_rejects_plain_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            art, plain, tagged = root / "a.jpg", root / "p.mp3", root / "t.mp3"
            self._run("-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", str(art))
            self._run("-f", "lavfi", "-i", "sine=d=1", str(plain))
            self._run("-i", str(plain), "-i", str(art), "-map", "0", "-map", "1",
                      "-c", "copy", "-disposition:v", "attached_pic", str(tagged))
            self.assertTrue(screenshot.cover_art(tagged).startswith(b"\xff\xd8"))
            with self.assertRaises(screenshot.CaptureError):
                screenshot.cover_art(plain)

    def _rgb(self, jpeg):
        return subprocess.run([
            "ffmpeg", "-v", "error", "-f", "image2pipe", "-i", "pipe:0",
            "-vf", "scale=1:1", "-frames:v", "1", "-pix_fmt", "rgb24",
            "-f", "rawvideo", "pipe:1",
        ], input=jpeg, check=True, capture_output=True, timeout=10).stdout

    def test_motion_video_is_never_returned_as_embedded_art(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            art, plain, tagged = root / "cover.jpg", root / "plain.mp4", root / "tagged.mp4"
            self._run("-f", "lavfi", "-i", "color=red:s=64x64",
                      "-frames:v", "1", "-threads", "1", str(art))
            self._run("-f", "lavfi", "-i", "color=blue:s=160x90:r=10:d=1",
                      "-f", "lavfi", "-i", "sine=d=1",
                      "-c:v", "libx264", "-c:a", "aac", str(plain))
            with self.assertRaises(screenshot.CaptureError):
                screenshot.cover_art(plain)
            self._run("-i", str(plain), "-i", str(art), "-map", "0", "-map", "1:v",
                      "-c", "copy", "-disposition:v:1", "attached_pic", str(tagged))
            rgb = self._rgb(screenshot.cover_art(tagged))
            self.assertEqual(len(rgb), 3)
            self.assertGreater(rgb[0], 200)
            self.assertLess(max(rgb[1:]), 25)

    def test_matroska_audio_attachment_is_real_cover(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            art, tagged = root / "cover.jpg", root / "track.mka"
            self._run("-f", "lavfi", "-i", "color=red:s=64x64",
                      "-frames:v", "1", "-threads", "1", str(art))
            self._run("-f", "lavfi", "-i", "sine=d=1", "-c:a", "flac",
                      "-attach", str(art), "-metadata:s:t", "mimetype=image/jpeg",
                      "-metadata:s:t", "filename=cover.jpg", str(tagged))
            rgb = self._rgb(screenshot.cover_art(tagged))
            self.assertEqual(len(rgb), 3)
            self.assertGreater(rgb[0], 200)
            self.assertLess(max(rgb[1:]), 25)

    def test_invalid_probe_never_launches_image_decoder(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "audio.mka"
            path.touch()
            for payload in (
                b"{", b'{"streams":[]}',
                b'{"streams":[{"index":true,"codec_type":"video","disposition":{"attached_pic":1}}]}',
                b'{"streams":[{"index":-1,"codec_type":"video","disposition":{"attached_pic":1}}]}',
            ):
                with self.subTest(payload=payload), mock.patch.object(
                    screenshot.media_probe_runner, "_ffprobe_cancellable",
                    return_value=subprocess.CompletedProcess([], 0, stdout=payload),
                ) as probed, mock.patch.object(screenshot.subprocess, "run") as run:
                    with self.assertRaises(screenshot.CaptureError):
                        screenshot.cover_art(path)
                    self.assertEqual(probed.call_count, 1)
                    run.assert_not_called()

    def test_cover_probe_and_decode_share_one_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "audio.mka"
            path.touch()
            probe = subprocess.CompletedProcess([], 0, stdout=(
                b'{"streams":[{"index":2,"codec_type":"video","disposition":{"attached_pic":1}}]}'
            ))
            image = subprocess.CompletedProcess([], 0, stdout=b"\xff\xd8x\xff\xd9")
            probed = mock.patch.object(
                screenshot.media_probe_runner, "_ffprobe_cancellable", return_value=probe)
            with mock.patch.object(screenshot.time, "monotonic", side_effect=[10, 16]), \
                    probed, mock.patch.object(screenshot.subprocess, "run", side_effect=[image]) as run:
                self.assertEqual(screenshot.cover_art(path, timeout=8), image.stdout)
                self.assertEqual(run.call_args.kwargs["timeout"], 2)
                command = run.call_args.args[0]
                self.assertEqual(command[command.index("-map") + 1], "0:2")
            with mock.patch.object(screenshot.time, "monotonic", side_effect=[10, 19]), \
                    probed, mock.patch.object(screenshot.subprocess, "run") as run:
                with self.assertRaises(screenshot.CaptureError):
                    screenshot.cover_art(path, timeout=8)
                run.assert_not_called()

    def test_missing_source_is_a_capture_error(self):
        with self.assertRaises(screenshot.CaptureError):
            screenshot.cover_art(pathlib.Path("/nonexistent/x.mp3"))


if __name__ == "__main__":
    unittest.main()
