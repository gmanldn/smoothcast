"""The whole film as one fixed-length HLS playlist, while only a short window exists (#10670).

FFmpeg keeps the newest 48 s of segments and deletes the rest, and its own playlist lists
just those: a TV given that list has no way to know the film's length, and draws its bar
over the moving window. Segments are cut on a fixed grid (a key frame is forced at each
cut), so the full list can be written before they exist. The server hands the TV that list
and keeps a request for a segment that is not there yet waiting; FFmpeg's list stays local.

A TV given only that list reads its first segment to learn the codecs, wherever it is told to
start, and after a skip that segment never comes. So the TV is first handed a master playlist
that names them, and has nothing left to learn.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import re

SEGMENT_SECONDS = 2
SLIVER = 0.25        # a last segment shorter than this may never be written: leave it out
MAX_SECONDS = 48 * 3600
# What ``streamer._codec_args`` asks every encoder for: H.264 High at level 4.1. Copied video has no timeline.
VIDEO_CODEC = "avc1.640029"
SOUND_CODEC = "mp4a.40.2"    # AAC-LC, the only sound this stream is given
BANDWIDTH = 8_000_000        # the tag is required; with one entry nothing is chosen by it
_NAME = re.compile(r"segment-([0-9a-f]{32})-([0-9]{5,6})\.ts\Z")


@dataclass(frozen=True)
class Timeline:
    """``total`` stream seconds from the film's start; the encoder began at segment ``first``.

    ``sound`` says whether the stream has sound, from its first segment on. A TV promised
    sound that is not there stops, so None (not known) promises nothing: it gets the plain list.
    """
    total: float
    first: int = 0
    sound: bool | None = None

    @property
    def count(self) -> int:
        whole, rest = divmod(self.total, SEGMENT_SECONDS)
        return max(1, int(whole) + (rest >= SLIVER))

    @property
    def start(self) -> float:
        """Stream second of the encoder's first frame."""
        return float(self.first * SEGMENT_SECONDS)

    def master(self, token: str) -> bytes | None:
        """The playlist that names the codecs and points at the film's list, if they are known."""
        if self.sound is None:
            return None
        codecs = f"{VIDEO_CODEC},{SOUND_CODEC}" if self.sound else VIDEO_CODEC
        return ("#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-INDEPENDENT-SEGMENTS\n"
                f'#EXT-X-STREAM-INF:BANDWIDTH={BANDWIDTH},CODECS="{codecs}",CLOSED-CAPTIONS=NONE\n'
                f"{list_name(token)}\n").encode("ascii")

    def record(self) -> list:
        """The form ``parse`` reads back from the access policy."""
        return [self.total, self.first, self.sound]

    def playlist(self, token: str) -> bytes:
        rows = ["#EXTM3U", "#EXT-X-VERSION:6", f"#EXT-X-TARGETDURATION:{SEGMENT_SECONDS}",
                "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS"]
        last = self.count - 1
        for index in range(self.count):
            length = (min(float(SEGMENT_SECONDS), self.total - last * SEGMENT_SECONDS)
                      if index == last else float(SEGMENT_SECONDS))
            rows += [f"#EXTINF:{max(length, 0.001):.6f},", f"segment-{token}-{index:05d}.ts"]
        return ("\n".join([*rows, "#EXT-X-ENDLIST", ""])).encode("ascii")

    def local_name(self, name: str) -> str | None:
        """FFmpeg's file for the TV's segment ``name``; None when this stream cannot have it."""
        match = _NAME.fullmatch(name)
        index = int(match.group(2)) if match else -1
        if match is None or not self.first <= index < self.count:
            return None
        return f"segment-{match.group(1)}-{index - self.first:05d}.ts"


def list_name(token: str) -> str:
    """The film's full list, when a master playlist has taken the cast URL."""
    return f"film-{token}.m3u8"


def plan(duration: object, offset: float, speed: float, sound: bool | None = None) -> Timeline | None:
    """The timeline of a film of ``duration`` source seconds joined at ``offset``."""
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        return None
    total = duration / speed
    if not math.isfinite(total) or not SEGMENT_SECONDS < total <= MAX_SECONDS:
        return None
    timeline = Timeline(total, int(max(0.0, offset) / speed // SEGMENT_SECONDS), sound)
    return timeline if timeline.first < timeline.count else None


def parse(value: object) -> Timeline | None:
    """A timeline read back from the access policy, or None. Without a clear yes or no
    about sound (an older record has neither) it is not known."""
    if (not isinstance(value, list) or len(value) not in (2, 3) or type(value[0]) not in (int, float)
            or type(value[1]) is not int or not math.isfinite(value[0])):
        return None
    sound = value[2] if len(value) == 3 and type(value[2]) is bool else None
    timeline = Timeline(float(value[0]), value[1], sound)
    return timeline if 0 < timeline.total <= MAX_SECONDS and 0 <= timeline.first < timeline.count else None


def ready(root: Path, playlist: str, name: str) -> bool:
    """FFmpeg has finished ``name``: its own list, replaced whole, names it or a later one."""
    try:
        lines = (root / playlist).read_text("ascii", "replace").splitlines()
    except OSError:
        return False
    listed = [match for match in map(_NAME.fullmatch, lines) if match]
    wanted = _NAME.fullmatch(name)
    return bool(wanted and listed and int(listed[-1].group(2)) >= int(wanted.group(2))
                and (root / name).is_file())
