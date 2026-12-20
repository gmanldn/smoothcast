import unittest
from pathlib import Path

import audio_copy
import streamer


class AudioCopySafeTests(unittest.TestCase):
    def test_only_lc_and_mp3_are_copyable(self):
        self.assertTrue(audio_copy.audio_copy_safe("aac", "LC"))
        self.assertTrue(audio_copy.audio_copy_safe("AAC", ""))
        self.assertTrue(audio_copy.audio_copy_safe("aac", None))
        self.assertTrue(audio_copy.audio_copy_safe("mp3", "anything"))
        for profile in ("HE-AAC", "HE-AACv2", "xHE-AAC", "SSR"):
            self.assertFalse(audio_copy.audio_copy_safe("aac", profile), profile)
        for codec in ("eac3", "dts", "flac", "", None):
            self.assertFalse(audio_copy.audio_copy_safe(codec, "LC"), codec)

    def test_he_aac_h264_mp4_is_not_direct_playable(self):
        def media(profile):
            m = streamer.MediaInfo(
                path=Path("clip.mp4"), vcodec="h264", acodec="aac", acodec_profile=profile,
                pix_fmt="yuv420p", width=1280, height=720, fps=24, duration=5,
            )
            return streamer._direct_capable(m)
        ok, _ = media("LC")
        self.assertTrue(ok)
        ok, reason = media("HE-AAC")
        self.assertFalse(ok)
        self.assertIn("AAC-LC", reason)


if __name__ == "__main__":
    unittest.main()
