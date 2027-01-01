"""Where a jump into a broadcast or disc lands: such a film has no list of its pictures, and a clock of its own."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

_NO_INDEX = frozenset({".ts", ".m2ts", ".mts", ".m2t", ".trp", ".mpg", ".mpeg", ".vob"})
_LONGEST_GROUP = 12.0
MAX_START_SECONDS = 24 * 60 * 60
# FFmpeg counts a broadcast's or disc's zero from the streams in use, so every soundtrack takes part, as when
# subtitles are taken out of the film: one may begin before the others.
WHOLE_SOUND = ["-map", "0:a?", "-c", "copy", "-f", "null", "-"]


def no_index(path: str | os.PathLike[str]) -> bool:
    return Path(os.fspath(path)).suffix.lower() in _NO_INDEX


def clock(path: str) -> float | None:
    """What a broadcast's or disc's own clock says at the beginning of the film; None for any other file."""
    if not no_index(path):
        return None
    import tv_apps_media  # first use: only these films need it
    return tv_apps_media.clock(Path(path))


def run_in(ffmpeg: str, path: str, start: float, source: list[str] | None = None) -> float:
    """How many seconds before *start* FFmpeg must begin, to have the picture ready at *start*.

    Discs and broadcasts have no list of their whole pictures. FFmpeg lands between two of them, and the
    screen stood still on a frame from later on, for up to a whole group of frames. Copying the last
    seconds, which takes about a tenth of a second, tells where the whole picture before *start* is.
    """
    start = min(max(0.0, float(start)), MAX_START_SECONDS)
    if not start or not no_index(path):
        return 0.0
    back = min(start, _LONGEST_GROUP)
    try:
        listing = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-copyts", "-start_at_zero",
             *(["-ss", f"{start - back:.3f}"] if start > back else []), "-t", f"{back:.3f}", *(source or ["-i", "file:" + os.path.abspath(str(path))]),
             "-map", "0:v:0", "-c", "copy", "-f", "framecrc", "-",
             *WHOLE_SOUND],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=False).stdout.decode("ascii", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return min(back, 3.0)
    base = re.search(r"^#tb 0: (\d+)/(\d+)", listing, re.MULTILINE)
    tick = int(base[1]) / int(base[2]) if base else 0.0
    whole = [int(row[1]) * tick for row in (line.split(",") for line in listing.splitlines() if "F=0x0" not in line)
             if len(row) > 5 and row[0] == "0" and int(row[2]) * tick <= start]
    return min(start, start - whole[-1] + 0.3) if whole else back
