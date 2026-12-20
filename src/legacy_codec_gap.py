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
    Format("codec", "vc1", "asf"), Format("codec", "wmv3", "asf"),
    Format("codec", "indeo3", "legacy_video", ("indeo5",)),
    Format("codec", "cinepak", "legacy_video"), Format("codec", "svq1", "legacy_video"),
    Format("codec", "svq3", "legacy_video"), Format("codec", "flv1", "legacy_video"),
    Format("codec", "vp6", "legacy_video"), Format("codec", "theora", "legacy_video"),
    Format("codec", "musepack8", "lossless", ("musepack7",)),
    Format("codec", "alac", "lossless"), Format("codec", "amr_nb", "speech"),
    Format("codec", "amr_wb", "speech"), Format("codec", "qcelp", "speech"),
    Format("codec", "truespeech", "speech"),
    Format("codec", "dsd_lsbf", "lossless", ("dsd_msbf",)),
    Format("container", "voc", "legacy_audio"), Format("container", "au", "legacy_audio"),
    Format("container", "aiff", "legacy_audio"), Format("container", "caf", "legacy_audio"),
    Format("container", "w64", "legacy_audio"), Format("container", "amr", "speech"),
    Format("container", "mpc8", "lossless", ("mpc",)), Format("container", "flv", "legacy_video"),
    Format("container", "ivf", "specialist"), Format("container", "yuv4mpegpipe", "raw"),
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


def parse_demuxers(listing: str) -> set[str] | None:
    """Demuxer names from ``ffmpeg -demuxers``; a row may list several (``mov,mp4``)."""
    found: set[str] = set()
    valid = False
    for line in listing.splitlines():
        parts = line.split(maxsplit=2)
        if len(parts) < 2 or len(parts[0]) not in (1, 2, 3) or parts[0] in ("---", "=") or parts[1] == "=":
            continue
        flags = parts[0]
        if not flags or any(c not in "D.Ed" for c in flags) or "D" not in flags:
            continue
        valid = True
        found.update(n for n in parts[1].split(",") if n)
    return found if valid else None


def report(codecs_listing: str, demuxers_listing: str) -> dict | None:
    """Gap summary from real FFmpeg listings; None when either is unreadable."""
    from doctor_codecs import parse_input_codecs
    codecs = parse_input_codecs(codecs_listing)
    demuxers = parse_demuxers(demuxers_listing)
    if codecs is None or demuxers is None:
        return None
    rows = classify(codecs, demuxers)
    return {"total": len(rows), "missing": [f"{r.kind}:{r.name}" for r in gaps(rows)],
            "alias": [f"{r.kind}:{r.name}" for r in rows if r.status == ALIAS],
            "out_of_scope": list(OUT_OF_SCOPE_FFMPEG)}


def check(which, run=None):
    """Doctor result: advertised legacy/specialist coverage, never a playback claim."""
    import subprocess
    from doctor_contract import PASS, WARN, Result
    run = run or subprocess.run
    name, unavailable = "legacy_formats", "FFmpeg legacy format inventory unavailable"
    exe = which("ffmpeg")
    if not exe:
        return Result(name, WARN, unavailable)
    try:
        out = [run([exe, "-hide_banner", flag], capture_output=True, text=True,
                   errors="replace", timeout=5) for flag in ("-codecs", "-demuxers")]
    except (OSError, subprocess.SubprocessError):
        return Result(name, WARN, unavailable)
    if any(o.returncode != 0 for o in out):
        return Result(name, WARN, unavailable)
    rep = report(out[0].stdout, out[1].stdout)
    if rep is None:
        return Result(name, WARN, unavailable)
    if rep["missing"]:
        return Result(name, WARN, "Legacy formats not advertised: " + ", ".join(rep["missing"]),
                      "Use a full FFmpeg build; VLC opens these. Playback is not verified.")
    return Result(name, PASS, f"{rep['total']} legacy/specialist formats advertised; "
                  "playback not verified")
