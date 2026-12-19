"""Pure legacy/specialist codec and container gap matrix (#8198, parent #8178).

Classifies what an FFmpeg inventory (decoder codec names from ``-codecs`` and
demuxer names from ``-demuxers``) advertises for formats VLC also opens.
Advertisement is not playback proof; MISSING entries stay explicit gaps and
ALIAS means a differently named implementation covers it, never a pass for the
primary name.
"""
from __future__ import annotations

from typing import Iterable, NamedTuple

AVAILABLE = "available"
ALIAS = "alias"
MISSING = "missing"


class Format(NamedTuple):
    kind: str            # "codec" or "container"
    name: str            # primary FFmpeg name
    family: str
    aliases: tuple = ()  # other names that implement the same format


FORMATS: tuple[Format, ...] = (
    Format("codec", "rv10", "realmedia"), Format("codec", "rv20", "realmedia"),
    Format("codec", "rv30", "realmedia"), Format("codec", "rv40", "realmedia"),
    Format("codec", "cook", "realmedia"), Format("codec", "ra_144", "realmedia"),
    Format("codec", "ra_288", "realmedia"), Format("codec", "sipr", "realmedia"),
    Format("codec", "atrac3", "realmedia"),
    Format("codec", "wmv1", "asf"), Format("codec", "wmv2", "asf"),
    Format("codec", "msmpeg4v3", "asf", ("msmpeg4v1", "msmpeg4v2")),
    Format("codec", "wmav1", "asf"), Format("codec", "wmav2", "asf"),
    Format("codec", "wmapro", "asf"), Format("codec", "wmalossless", "asf"),
    Format("codec", "dvvideo", "dv"), Format("codec", "mp2", "mpeg"),
    Format("codec", "wavpack", "lossless"), Format("codec", "tta", "lossless"),
    Format("codec", "ape", "lossless"), Format("codec", "tak", "lossless"),
    Format("codec", "mlp", "lossless"),
    Format("codec", "gif", "image", ("apng",)), Format("codec", "webp", "image"),
    Format("codec", "mjpeg", "image", ("jpegls",)),
    Format("container", "asf", "asf"), Format("container", "rm", "realmedia"),
    Format("container", "dv", "dv"), Format("container", "mpeg", "mpeg"),
    Format("container", "mpegts", "mpeg"), Format("container", "mpegvideo", "raw"),
    Format("container", "ac3", "raw"), Format("container", "dts", "raw"),
    Format("container", "ape", "lossless"), Format("container", "tta", "lossless"),
    Format("container", "wv", "lossless"),
    Format("container", "libopenmpt", "tracker", ("mod", "xm", "s3m", "it")),
    Format("container", "gif", "image"), Format("container", "mxf", "specialist"),
    Format("container", "nut", "specialist"), Format("container", "swf", "specialist"),
)

# Formats VLC opens that FFmpeg cannot: never reported as covered.
OUT_OF_SCOPE_FFMPEG = ("midi", "sid", "spc", "nsf", "gme")


class Row(NamedTuple):
    kind: str
    name: str
    family: str
    status: str


def classify(codecs: Iterable[str], demuxers: Iterable[str]) -> list[Row]:
    have = {"codec": set(codecs), "container": set(demuxers)}
    rows = []
    for f in FORMATS:
        names = have[f.kind]
        if f.name in names:
            status = AVAILABLE
        elif any(a in names for a in f.aliases):
            status = ALIAS
        else:
            status = MISSING
        rows.append(Row(f.kind, f.name, f.family, status))
    return rows


def gaps(rows: Iterable[Row]) -> list[Row]:
    return [r for r in rows if r.status == MISSING]


def summary(rows: Iterable[Row]) -> dict[str, int]:
    out = {AVAILABLE: 0, ALIAS: 0, MISSING: 0}
    for r in rows:
        out[r.status] += 1
    return out
