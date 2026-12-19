"""Read-only input codec inventory for the actual app-resolved FFmpeg (#8178)."""
from __future__ import annotations

import subprocess
from typing import Callable

from decoder_fallback import next_step
from doctor_contract import PASS, WARN, Result

REQUIRED_INPUT_CODECS = frozenset({
    "h264", "hevc", "av1", "vp8", "vp9", "mpeg1video", "mpeg2video", "mpeg4",
    "vc1", "wmv3", "aac", "ac3", "eac3", "dts", "truehd", "flac", "alac",
    "opus", "vorbis", "mp3", "pcm_s16le", "ass", "subrip", "hdmv_pgs_subtitle",
})


def parse_input_codecs(listing: str) -> set[str] | None:
    """Read codec-level D flags, not decoder implementation names or encoder flags."""
    found = set()
    valid_rows = 0
    for line in listing.splitlines():
        parts = line.split(maxsplit=2)
        if len(parts) != 3:
            continue
        flags, name, _ = parts
        if (len(flags) != 6 or flags[0] not in "D." or flags[1] not in "E."
                or flags[2] not in "VAS" or flags[3] not in "I."
                or flags[4] not in "L." or flags[5] not in "S." or name == "="):
            continue
        valid_rows += 1
        if flags[0] == "D":
            found.add(name)
    return found if valid_rows else None


def check(which: Callable[[str], str | None], run: Callable = subprocess.run) -> Result:
    """Capability advertisement only; actual decode and playback require fixtures."""
    exe = which("ffmpeg")
    if not exe:
        return Result("input_codecs", WARN, "FFmpeg input codec inventory unavailable")
    try:
        out = run([exe, "-hide_banner", "-codecs"], capture_output=True, text=True,
                  errors="replace", timeout=5)
    except (OSError, subprocess.SubprocessError):
        return Result("input_codecs", WARN, "FFmpeg input codec inventory unavailable")
    have = parse_input_codecs(out.stdout) if out.returncode == 0 else None
    if have is None:
        return Result("input_codecs", WARN, "FFmpeg input codec inventory unavailable")
    missing = sorted(REQUIRED_INPUT_CODECS - have)
    if missing:
        step = next_step(["direct"])  # direct decode is not guaranteed for these inputs
        return Result("input_codecs", WARN, "Missing input decoders: " + ", ".join(missing),
                      "Use a qualified full FFmpeg build; affected files fall back to "
                      f"{step.rung} ({step.fidelity}); other playback may still work.")
    return Result("input_codecs", PASS,
                  f"{len(REQUIRED_INPUT_CODECS)} reference codecs advertised; playback not verified")
