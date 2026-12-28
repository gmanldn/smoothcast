#!/usr/bin/env python3
"""The planner outcome matrix: what the product decides for real files (#9202).

Each cell drives the product's own cast path over one file of the real-media
corpus: ``streamer.ffprobe`` probes it, ``cast_path`` picks direct play or the
encoder, and ``Session.start_transcode`` builds the FFmpeg command. Both stop
just before anything is launched or sent, so no receiver is involved.
"""
from __future__ import annotations

import argparse
import contextlib
import os
from pathlib import Path
import re
from runpy import run_path
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "src", ROOT / "scripts" / "ci"):
    sys.path.insert(0, str(_path))

PROFILES = run_path(str(ROOT / "fakecast" / "profiles.py"))["PROFILES"]
REPORT = ROOT / "docs" / "PLAYBACK_MATRIX.md"
# The fake profiles advertise no model string; these are the ones the product is asked about.
MODELS = {
    "generic": "",
    "chromecast-gen1": "Chromecast",
    "chromecast-gen2": "Chromecast",
    "chromecast-gen3": "Chromecast",
    "chromecast-ultra": "Chromecast Ultra",
    "chromecast-with-google-tv": "Chromecast with Google TV",
    "nest-hub": "Google Nest Hub",
    "nest-hub-max": "Google Nest Hub Max",
    "google-tv-streamer": "Google TV Streamer",
}
# column title: (config overrides, environment)
SETTINGS = {
    "Default settings": ({}, {}),
    "Sound: original": ({"audio": "original"}, {}),
    "Original + video copy opt-in": ({"audio": "original"}, {"SMOOTHCAST_HLS_COPY": "1"}),
}


class _Planned(Exception):
    """The product reached the point of launching; carries what it would launch."""

    def __init__(self, direct: bool, args: list[str] = ()):
        super().__init__("planned")
        self.direct, self.args = direct, list(args)


def _planned_direct(_session, *_args, **_kwargs):
    raise _Planned(direct=True)


def _planned_encoder(_session, args, _software):
    raise _Planned(direct=False, args=args)


def _decide(path: Path, model: str, config: dict, checked: set) -> tuple[_Planned | str, object]:
    """Run one cast of *path*; return the plan (or the product's refusal) and the probed media."""
    import cast_path
    import streamer
    from async_jobs import UserFacingError

    jobs, probed = [], []
    real_ffprobe = streamer.ffprobe

    def probe(source, **kwargs):
        probed.append(real_ffprobe(source, **kwargs))
        return probed[-1]

    class Host(cast_path.CastPathMixin):
        cfg = config
        busy = external = _closing = _finished_handled = False
        session = now_playing = _preview_path = _local_video_path = None
        _preview_generation = 0
        _preview_pending = None
        _preview_position = 0.0
        _preflight_ok = checked
        _media_cache: dict = {}
        devices = [SimpleNamespace(name="TV", model=model)]
        local_playback = SimpleNamespace(stop=lambda: None)

        def _nothing(self, *_args, **_kwargs):
            return None

        _cancel_queue_prewarm = _unload_local_video = _refresh_controls = toast = _nothing
        _sync_encoder_supervision = _console = _local_stream = _resolve_subs = _nothing
        _dlna_renderer = _cast_preflight_failed = _cast_failed = _nothing

        def _device(self):
            return "TV"

        def _device_host(self, _device):
            return "127.0.0.1"

    with mock.patch.object(cast_path.Async, "run", lambda work, **_kwargs: jobs.append(work)), \
            mock.patch.object(streamer, "ffprobe", probe):
        reason = Host()._cast_path(path, 0.0)
        if reason:
            return str(reason), None
        try:
            jobs[0]()
        except _Planned as plan:
            return plan, probed[-1]
        except (streamer.StreamError, UserFacingError) as exc:
            return str(exc), probed[-1] if probed else None
    raise RuntimeError(f"{path.name}: the cast path finished without choosing a route")


def _describe(plan: _Planned | str, media) -> str:
    """``outcome: codec height depth / audio channels`` for one plan."""
    if isinstance(plan, str):
        return "refuse: " + " ".join(plan.split()).replace("|", "/")
    depth = "10" if "10" in media.pix_fmt else "8"
    if plan.direct:
        return f"direct: {media.vcodec} {media.height}p {depth}-bit / {media.acodec} {media.channels}ch"
    args = plan.args

    def option(name: str) -> str:
        return args[args.index(name) + 1]

    audio = f"{option('-c:a')} {option('-ac')}ch"
    if "-vn" in args:
        return f"transcode: no video / {audio}"
    codec = option("-c:v")
    if codec == "copy":
        return f"copy-video: {media.vcodec} {media.height}p {depth}-bit / {audio}"
    if codec != "libx264" or option("-pix_fmt") != "yuv420p":
        raise RuntimeError(f"unrecognised encoder arguments for {media.path.name}: {args}")
    cap = re.search(r"scale=w=\d+:h=(\d+):force_original", " ".join(args))
    # H.264 4:2:0 needs even dimensions; the encoder trims an odd one.
    height = f"≤{cap[1]}p" if cap else f"{media.height // 2 * 2}p"
    return f"transcode: h264 {height} 8-bit / {audio}"


@contextlib.contextmanager
def _private_runtime(launch: bool = False):
    """Keep the product's files, settings and hardware choice out of the result.

    ``launch`` lets the encoder really start (#9203).
    """
    with tempfile.TemporaryDirectory(prefix="sc-matrix-") as folder:
        scratch = Path(folder)
        env = {name: str(scratch / name) for name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME")}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("SMOOTHCAST_HLS_COPY", None)
            import cast_path
            import hw_port
            import streamer

            with mock.patch.object(streamer, "ROOT", scratch / "hls"), \
                    mock.patch.object(streamer, "PROGRESS_FILE", scratch / "hls" / "progress.log"), \
                    mock.patch.object(streamer, "FFMPEG_LOG", scratch / "hls" / "ffmpeg.log"), \
                    mock.patch.object(cast_path, "CONFIG_DIR", scratch), \
                    mock.patch.object(streamer.Session, "_select_hardware", lambda _self: hw_port.select([])), \
                    mock.patch.object(streamer.Session, "start_direct", _planned_direct), \
                    (contextlib.nullcontext() if launch else
                     mock.patch.object(streamer.Session, "_begin_attempt", _planned_encoder)):
                yield


def outcomes(corpus: dict) -> dict[str, dict[str, tuple[str, ...]]]:
    """``{file: {receiver: (cell per SETTINGS column)}}`` for every generated corpus file."""
    result = {}
    with _private_runtime():
        import config_defaults

        # A pinned tier: the automatic one depends on the host's speed benchmark.
        base = {**config_defaults.DEFAULTS, "quality_auto": False}
        for entry in corpus["files"]:
            if not entry["generated"]:
                result[entry["name"]] = None
                continue
            path = corpus["directory"] / entry["name"]
            checked: set = set()
            rows = result[entry["name"]] = {}
            for receiver in PROFILES:
                cells = []
                for overrides, env in SETTINGS.values():
                    with mock.patch.dict(os.environ, env):
                        cells.append(_describe(*_decide(
                            path, MODELS[receiver], {**base, **overrides}, checked)))
                rows[receiver] = tuple(cells)
    return result


def render(corpus: dict) -> str:
    lines = [
        "# SmoothCast planner outcome matrix (#9202)",
        "",
        "What the product decides today for each file of the real-media corpus",
        "(`scripts/ci/make_media_corpus.py`): `direct`, `copy-video` (HLS with",
        "`-c:v copy`), `transcode` (HLS, software H.264) or `refuse` with the",
        "product's reason. Each cell reads `outcome: video height depth / audio`.",
        "`≤1080p` is the encoder's scale ceiling; otherwise the height is the",
        "source's coded height, made even when encoding. A rotation tag is not",
        "counted: FFmpeg turns such a picture upright, which swaps its sides.",
        "",
        "These are decisions, not proof of playback: output conformance and real",
        "receivers are checked elsewhere. Conditions: fresh settings, quality",
        "`balanced` (the automatic tier may pick 720p on a slow host), no hardware",
        "encoder, no sidecar subtitles, no learned receiver history, DLNA not",
        "included. Video copy is off unless `SMOOTHCAST_HLS_COPY=1`.",
        "",
        "| File | Receivers | " + " | ".join(SETTINGS) + " |",
        "| --- | --- | " + " | ".join("---" for _ in SETTINGS) + " |",
    ]
    for name, rows in outcomes(corpus).items():
        if rows is None:
            raise RuntimeError(f"{name} was not generated; this FFmpeg cannot write the full page")
        grouped: dict[tuple, list[str]] = {}
        for receiver, cells in rows.items():
            grouped.setdefault(cells, []).append(receiver)
        for cells, receivers in grouped.items():
            who = "all" if len(receivers) == len(PROFILES) else ", ".join(receivers)
            lines.append(f"| {name} | {who} | " + " | ".join(cells) + " |")
    lines.extend([
        "",
        "Receiver columns are the `fakecast/profiles.py` profiles, asked about as:",
        "",
        "| Profile | Model string |",
        "| --- | --- |",
        *(f"| {receiver} | {MODELS[receiver] or '(none)'} |" for receiver in PROFILES),
        "",
        "Regenerate: `python3 scripts/ci/render_playback_matrix.py --write`.",
        "Verify: `python3 scripts/ci/render_playback_matrix.py --check`.",
    ])
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Planner outcome matrix")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    import make_media_corpus

    with tempfile.TemporaryDirectory(prefix="sc-corpus-") as folder, \
            mock.patch.dict(os.environ, {"XDG_CACHE_HOME": folder, "XDG_CONFIG_HOME": folder}):
        directory = Path(folder) / "media"
        page = render({**make_media_corpus.generate(directory), "directory": directory})
    if args.write:
        REPORT.write_text(page, encoding="utf-8")
        return 0
    if not REPORT.is_file() or REPORT.read_text(encoding="utf-8") != page:
        print("Playback matrix stale: run --write", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
