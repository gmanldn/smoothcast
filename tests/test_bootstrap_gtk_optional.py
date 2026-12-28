"""Packaging prep (#2007): macOS and Windows installs carry no GTK, including with stale opt-in."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import bootstrap  # noqa: E402

GTK_WORDS = ("gobject", "gtk", "adwaita", "gstreamer", "gst-")


class GtkOptionalPackages(unittest.TestCase):
    def test_windows_default_set_has_no_gtk(self):
        names = bootstrap.windows_packages({})
        self.assertIn("mingw-w64-ucrt-x86_64-ffmpeg", names)
        self.assertIn("mingw-w64-ucrt-x86_64-python", names)
        self.assertFalse([n for n in names if any(w in n for w in GTK_WORDS)])

    def test_windows_stale_opt_in_is_ignored(self):
        self.assertEqual(bootstrap.windows_packages({"SMOOTHCAST_REQUIRE_GTK": "1"}),
                         bootstrap.windows_packages({}))

    def test_macos_default_set_has_no_gtk(self):
        names = bootstrap.macos_packages({})
        self.assertIn("ffmpeg", names)
        self.assertFalse([n for n in names if any(w in n for w in GTK_WORDS)])
        self.assertEqual(bootstrap.macos_packages({"SMOOTHCAST_REQUIRE_GTK": "1"}), names)


if __name__ == "__main__":
    unittest.main()
