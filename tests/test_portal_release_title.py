"""Keep the prominent media title clean without guessing a catalogue identity."""
from __future__ import annotations

import shutil
import subprocess

import pytest

import portal_page_js


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_bracketed_release_titles_are_clean_but_meaningful_qualifiers_survive():
    source = portal_page_js.JS
    script = source[source.index("function nowPlayingTitle("):
                    source.index("// Live card view (#2076)")]
    cases = r"""[["Almost Famous (2000) [1080p]","Almost Famous (2000)"],["Darling.1965.[BluRay].x264.mp4","Darling (1965)"],["2001.A.Space.Odyssey.1968.(4K).mkv","2001 A Space Odyssey (1968)"],["Heat_1995_[WEB-DL]_x265.mkv","Heat (1995)"],["Alien (1979) (HEVC)","Alien (1979)"],["Ordinary title","Ordinary title"],["Film (2000) [The Reunion]","Film (2000) [The Reunion]"],["Film (2000) [1080p] Extended Cut","Film (2000) [1080p] Extended Cut"],["Film (2000) [1080p] [Bootleg]","Film (2000) [1080p] [Bootleg]"],["https://example.invalid/Film (2000) [1080p]","https://example.invalid/Film (2000) [1080p]"],["Deadpool.2016.RERIP.PROPER.1080p.mkv","Deadpool (2016)"],["Alien.1979.720p.mkv","Alien (1979)"],["Film (2000) [1080p-extra]","Film (2000) [1080p-extra]"],["Film (2000) (Commentary)","Film (2000) (Commentary)"]]"""
    subprocess.run(["node", "-"], input=script + r"""
const assert = require("node:assert/strict");
for (const [input, expected] of """ + cases + r""") {
    assert.equal(nowPlayingTitle(input), expected, input);
}
""", text=True, check=True, timeout=30)
