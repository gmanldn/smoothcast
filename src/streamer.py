"""Casting session management: ffmpeg HLS transcode, direct play, device cast."""
from __future__ import annotations

import contextlib
import dataclasses
import ipaddress
import json
import logging
import math
import os
import pathlib
import platform
import re
import secrets
import socket
import stat
import signal
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import Future
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit
from fractions import Fraction
from http.client import HTTPConnection, HTTPException
from dataclasses import asdict, dataclass, field

from media_probe_runner import (
    StreamError as StreamError, StreamPreparationError as StreamPreparationError,
    _browser_demuxer_args as _browser_demuxer_args,
    _ffprobe_cancellable as _ffprobe_cancellable,
    _run_ffprobe_json as _run_ffprobe_json,
)

import audio_chain
import dialogue_compressor
import parametric_eq
import audio_copy
import audio_downmix
import cache_policy
import cache_privacy
import ffmpeg_compat
import font_attachments
import growing_http
import castctl
import error_log
import errors
import frozen_runtime
import hw_encoder_state
import hw_port
import render_nodes
import hdr_tonemap
import hls_copy_plan
import lan_interfaces
import language_prefs
import loudness
import task_runtime
import paths
import playback_state
import process_identity
import process_priority
import progress_model
import settings
import server as hls_server
import audio_delay
import subtitle_delay
import subtitle_encoding
import subtitle_search
import subtitle_style
import streamer_generation
import generation_prune
import picture_adjustments
import storage_folder
import video_policy
import aspect_override
import media_tools
import tone_knobs

ROOT = paths.hls_cache_dir()
_MEDIA_WORKER = paths.media_worker_id()
SERVER_SCRIPT = pathlib.Path(__file__).resolve().parent / "server.py"
# Plan (PLAN_FIRST): a `git pull` while a movie plays must not swap the HLS
# worker under the running parent. Launch the worker from a private snapshot of
# the launch generation (streamer_generation.freeze_worker), computed once.
_frozen_server_script: str | None = None
_frozen_server_lock = threading.Lock()


def _hls_server_script() -> str:
    """Select and retain one worker generation for this parent's lifetime."""
    global _frozen_server_script
    with _frozen_server_lock:
        if _frozen_server_script is None:
            if frozen_runtime.is_frozen():
                if _MEDIA_WORKER is not None:
                    raise StreamPreparationError("Scoped packaged worker launch is not qualified",
                                                 code="cast.stream_server_failed")
                _frozen_server_script = str(SERVER_SCRIPT)
            else:
                candidate = str(streamer_generation.freeze_worker(SERVER_SCRIPT, ROOT))
                if (_MEDIA_WORKER is not None
                        and not streamer_generation.is_frozen_worker(candidate, cache_root=str(ROOT))):
                    raise StreamPreparationError("Cannot freeze scoped media worker",
                                                 code="cast.stream_server_failed")
                # Record the selection even if the pin cannot yet be taken.
                # Retry that exact generation, never collect a newer checkout.
                _frozen_server_script = candidate
        if streamer_generation.is_frozen_worker(_frozen_server_script, cache_root=str(ROOT)):
            if not generation_prune.pin_snapshot(pathlib.Path(_frozen_server_script), ROOT):
                raise StreamPreparationError("Cannot retain frozen media worker",
                                             code="cast.stream_server_failed")
        return _frozen_server_script
SESSION_FILE = ROOT / "session.json"
PROGRESS_FILE = ROOT / "progress.log"
FFMPEG_LOG = ROOT / "ffmpeg.log"
_FFMPEG_LOG_TAIL_BYTES = 64 * 1024  # per retry and saved encode attempt
_ATTEMPT_LOG = logging.getLogger("smoothcast.attempts")
PORT = hls_server.PORT  # default; Session picks a free fallback if it is taken
FALLBACK_PORTS = 32  # PORT .. PORT+31 are scanned for a free port or our own server
SERVER_PROBE_SECONDS = 0.4
SERVER_SCAN_SECONDS = 2.0
HLS_NAME = "movie.m3u8"
SEGMENT_POLL_SECONDS = 0.05  # how often the start wait re-reads the playlist (cheap stat/read)
SEGMENT_GLOB = "segment-*.ts"
HLS_SEGMENT_SECONDS = 2
HLS_PLAYLIST_SEGMENTS = 24
# Experimental #246 opt-in. Keep MPEG-TS default until receiver qualification.
HLS_SEGMENT_TYPE = os.environ.get("SMOOTHCAST_HLS_SEGMENT_TYPE", "mpegts").lower()
if HLS_SEGMENT_TYPE not in {"mpegts", "fmp4"}:
    HLS_SEGMENT_TYPE = "mpegts"
# A half-window margin avoids resuming into deleted live HLS segments.
HLS_PAUSE_RESTART_AFTER = HLS_SEGMENT_SECONDS * HLS_PLAYLIST_SEGMENTS / 2
_GENERATION_PLAYLIST = re.compile(r"movie-([0-9a-f]{32})(-fmp4)?\.m3u8\Z")
_PLAYLIST_PREFIX_BYTES = 64 * 1024  # enough for the header and the first entries


def _hls_url_path(url: str) -> str:
    try:
        return urlsplit(url).path
    except ValueError:
        return ""


def _hls_names_from_url(url: str) -> tuple[str, str]:
    """Recover a safe exact-generation playlist and segment glob from a URL.

    Legacy fixed URLs can be recovered only while their old files exist;
    all newly encoded casts use distinct random resource names.
    """
    path = _hls_url_path(url)
    if path == "/movie.m3u8":
        return HLS_NAME, SEGMENT_GLOB
    match = _GENERATION_PLAYLIST.fullmatch(path.removeprefix("/"))
    if not path.startswith("/") or not match:
        return "", ""
    token, fmp4 = match.groups()
    extension = "m4s" if fmp4 else "ts"
    suffix = "-fmp4" if fmp4 else ""
    return f"movie-{token}{suffix}.m3u8", f"segment-{token}-*.{extension}"


def _hls_init_from_url(url: str) -> str:
    """Return the generation-bound fMP4 initialization resource, if any."""
    match = _GENERATION_PLAYLIST.fullmatch(_hls_url_path(url).removeprefix("/"))
    return f"init-{match.group(1)}.mp4" if match and match.group(2) else ""


def _hls_output(generation: str) -> tuple[str, str, str, list[str]]:
    """Return private resource names and FFmpeg output args for one generation."""
    fmp4 = HLS_SEGMENT_TYPE == "fmp4"
    suffix = "-fmp4" if fmp4 else ""
    extension = "m4s" if fmp4 else "ts"
    playlist = f"movie-{generation}{suffix}.m3u8"
    pattern = f"segment-{generation}-*.{extension}"
    init = f"init-{generation}.mp4" if fmp4 else ""
    output_args = []
    if fmp4:
        output_args += ["-hls_segment_type", "fmp4",
                        "-hls_fmp4_init_filename", init]
    output_args += ["-hls_segment_filename",
                    str(ROOT / f"segment-{generation}-%05d.{extension}"),
                    str(ROOT / playlist)]
    return playlist, pattern, init, output_args


# 10-bit 4:2:0 is decoded on the GPU, converted to nv12 on the CPU, then
# encoded on the GPU: software x264 on a weak CPU cannot hold 1080p HEVC10 at
# real time. A GPU that cannot decode it stalls and takes the software retry.
VAAPI_PIX_FMTS = frozenset({"yuv420p", "nv12", "yuvj420p", "yuv420p10le", "p010le"})
VAAPI_TEN_BIT = frozenset({"yuv420p10le", "p010le"})

VIDEO_EXTS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts",
    ".mpeg", ".mpg", ".wmv", ".flv", ".ogv", ".m2ts", ".mts", ".vob", ".3gp", ".3g2",
}
AUDIO_EXTS = {
    ".mp3", ".aac", ".m4a", ".flac", ".ogg", ".opus", ".wav", ".aiff", ".aif", ".wma", ".oga", ".mka",
}
MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS
DIRECT_EXTS = {".mp4", ".m4v", ".mov"}
DIRECT_VCODECS = {"h264"}
DIRECT_ACODECS = {"aac", "mp3"}
DIRECT_PIX_FMTS = {"yuv420p", "yuvj420p"}
SUBTITLE_EXTS = {".srt", ".vtt", ".ttml", ".ass", ".ssa"}
CAST_SUBTITLE_EXTS = {".srt", ".vtt", ".ttml"}
# FFmpeg's libass subtitles filter can decode these text formats. Bitmap
# tracks (PGS/VobSub/DVB) need a separate overlay path and must not be
# silently presented as supported text subtitles.
TEXT_SUBTITLE_CODECS = frozenset({"subrip", "ass", "ssa", "webvtt", "mov_text", "text", "sami"})
BITMAP_SUBTITLE_CODECS = frozenset({"dvd_subtitle", "hdmv_pgs_subtitle", "dvb_subtitle"})

QUALITY_QP = {"high": 20, "balanced": 24, "saver": 28}
QUALITY_LABELS = {
    "high": "High quality",
    "balanced": "Balanced quality",
    "saver": "Data saver",
}
QUALITY_DETAILS = {
    "high": "Best picture, most bandwidth (QP 20)",
    "balanced": "Everyday viewing (QP 24)",
    "saver": "Softer picture, lighter network use (QP 28)",
}

# Multiband, linked-feeling compression without pumping (#compressor). Three bands
# (low <250 Hz, speech 250 Hz-4 kHz, air >4 kHz) each get a soft 6 dB knee, a gentle
# ratio and a slow, band-appropriate release, so a loud effect only dips the band
# it lives in and the level recovers over ~0.2-0.7 s instead of audibly breathing.
# Band tuple: (crossover Hz, attack s, release s, threshold dB, ratio, makeup dB).
def _multiband(bands) -> str:
    parts = []
    for freq, attack, release, thr, ratio, makeup in bands:
        out_thr = thr + makeup
        top = out_thr + (0 - thr) / ratio          # output level at 0 dBFS input
        parts.append(f"{attack:g},{release:g} 6 -90/{-90 + makeup:g},{thr:g}/{out_thr:g},0/{top:g} {freq}")
    return "mcompand='" + " | ".join(parts) + "'"


def _rate_safe(filters: list[str], sample_rate: int) -> list[str]:
    """Resample ahead of ``mcompand``, which needs every crossover below half the rate (#8898).

    A track already fast enough, or of unreported rate (0), keeps its chain.
    """
    for index, item in enumerate(filters):
        if item.startswith("mcompand="):
            top = max(int(band.split()[-1]) for band in item.split("'")[1].split(" | "))
            if 0 < sample_rate <= 2 * top:
                return filters[:index] + ["aresample=48000"] + filters[index:]
    return filters


# Lookahead limiter with auto-release: a slow, programme-dependent release avoids the
# audible gain "pump" a fixed short release causes after a transient.
_LIMITER = "alimiter=limit=0.95:attack=5:release=200:asc=1"


AUDIO_FILTERS = {
    "original": [],
    # Dialogue: a compressor does the real work — it pulls loud passages *down*
    # while leaving quiet speech untouched (so it can be lifted), which is what
    # stops action scenes from overwhelming dialogue. The limiter is a
    # transparent safety net. A loudness boost (audio_gain) is prepended so it
    # feeds the compressor instead of re-amplifying peaks afterwards. Unlike the
    # old dynaudnorm chain this adds no multi-second buffering, so audio stays in
    # sync with the video.
    "dialogue": [
        _multiband(((250, 0.040, 0.60, -20, 2.2, 0.0), (4000, 0.025, 0.30, -18, 2.0, 1.5),
                    (20000, 0.020, 0.25, -20, 2.0, 0.0))),
        _LIMITER,
    ],
    # Night: stronger compression for late-night, low-volume viewing.
    "night": [
        _multiband(((250, 0.050, 0.70, -32, 3.0, 1.0), (4000, 0.030, 0.40, -32, 3.0, 2.5),
                    (20000, 0.025, 0.30, -32, 3.0, 0.5))),
        _LIMITER,
    ],
}

# Target mean loudness (dBFS) for auto input trim. The soft knees ease
# into compression around -18 dB for dialogue and -22 dB for night.
_AUTO_TRIM_TARGET_DB = -16.0
_AUTO_TRIM_CLAMP_DB = (-12.0, 24.0)
AUDIO_LABELS = {
    "original": "Original audio",
    "dialogue": "Dialogue auto-fix",
    "night": "Night mode",
}
AUDIO_DETAILS = {
    "original": "Untouched soundtrack",
    "dialogue": "Compresses loud action and lifts quiet speech so dialogue stays audible",
    "night": "Stronger compression for late-night, low-volume viewing",
}


def audio_filters(profile: str, gain_db: float = 0.0,
                  loudness_mode: str = loudness.DEFAULT, compressor: dict | None = None) -> list:
    """Return the ffmpeg -af chain for a profile, gain and loudness choice.

    ``gain_db`` is *prepended* so it feeds the compressor: positive values lift
    quiet dialogue above the compressor threshold, while negative values
    attenuate an over-loud soundtrack before compression. Both signs must be
    applied; dropping attenuation would leave a trimmed track too loud.
    ``original`` stays untouched and never gets gain. A neutral explicit
    compressor bypasses the legacy chain and its input gain; None alone
    selects the legacy compressor. An explicit EBU R128 loudness choice is
    appended last (after the limiter) for all profiles.
    """
    filters = list(AUDIO_FILTERS.get(profile) or [])
    if profile == "dialogue" and compressor is not None:
        # None selects the legacy profile; an explicit empty Custom chain means
        # bypass, not a request to resurrect the legacy multiband compressor.
        filters = audio_chain.from_settings(compressor=compressor)  # limiter last (#6225)
    if filters and gain_db is not None and float(gain_db) != 0:
        filters = [f"volume={float(gain_db):g}dB"] + filters
    filters += loudness.filter_args(loudness_mode)
    return filters


def dialogue_preset(audio: settings.AudioSettings | None) -> dict | None:
    """Resolve an explicit preset; None retains the original multiband chain."""
    return audio.compressor_values() if audio is not None else None  # preset or Custom (#6225)


def eq_filters(audio: settings.AudioSettings | None) -> list[str]:
    """Saved parametric EQ; empty for flat, bypassed or absent settings (#6224)."""
    if audio is None:
        return []
    return parametric_eq.filter_args(audio.eq_preset, audio.eq_curve(), audio.eq_bypass)


def master_strip_filters(audio: settings.AudioSettings | None) -> list[str]:
    """Manual master shaping; the legacy/default mode leaves playback unchanged."""
    if audio is None or audio.strip_mode != "manual":
        return []
    gains = tone_knobs.normalize({"bass": audio.strip_bass, "mid": audio.strip_mid,
                                  "treble": audio.strip_top})
    trim = tone_knobs.clamp(audio.strip_trim)
    parts = tone_knobs.band_filters(gains)
    if trim:
        parts.append(f"volume={trim:.1f}dB")
    if trim > 0 or any(value > 0 for value in gains.values()):
        parts.append(tone_knobs.LIMITER)
    return parts


def master_audio_active(audio: settings.AudioSettings | None) -> bool:
    """True when a saved EQ, manual strip or Custom compressor must reach the encoder.

    Shared by the first cast and every restart so a seek/speed/track change keeps the
    sound the user chose (#7033).
    """
    return bool(eq_filters(audio) or master_strip_filters(audio)
                or (audio is not None and audio.compressor_values()))


def _audio_snapshot(audio: settings.AudioSettings) -> dict:
    """Scalar Custom compressor and EQ values for the session snapshot."""
    values: dict[str, object] = {dialogue_compressor.config_key(name): float(value)
                                 for name, value in audio.compressor_custom}
    values.update(compressor_preset=audio.compressor_preset, eq_preset=audio.eq_preset, eq_bypass=audio.eq_bypass,
                  eq_bands=json.dumps(audio.eq_curve(), separators=(",", ":")))
    return {key: value for key, value in values.items() if key in SessionState.__dataclass_fields__}


def _saved_eq_bands(state) -> list | None:
    try:
        bands = json.loads(getattr(state, "eq_bands", "") or "null")
    except (ValueError, RecursionError):
        return None
    return bands if isinstance(bands, list) else None


def state_master_strip(state) -> settings.AudioSettings:
    """Revalidate the saved scalar snapshot; never execute stored filter text."""
    return settings.AudioSettings.from_config({
        key: getattr(state, key, default) for key, default in (
            ("strip_mode", "autogain"), ("strip_bass", 0.0), ("strip_mid", 0.0),
            ("strip_top", 0.0), ("strip_trim", 0.0), ("compressor_preset", "legacy"),
            *((dialogue_compressor.config_key(name), None) for name in dialogue_compressor.RANGES),
            ("eq_preset", "flat"), ("eq_bypass", False))
    } | {"eq_bands": _saved_eq_bands(state)})


def state_loudness(state) -> str:
    """Loudness mode recorded on a session state, including older states."""
    if getattr(state, "music_autogain", False):
        return ("music_autogain_measured" if getattr(
            state, "music_autogain_measured", False) else "music_autogain")
    return getattr(state, "audio_loudness", loudness.DEFAULT) if state else loudness.DEFAULT


def music_hint_not_applied(hint: str, media, cfg: dict) -> str:
    audio = settings.AudioSettings.from_config(cfg)
    enabled = audio.music_autogain and audio.loudness == loudness.DEFAULT
    return hint + " · Music autogain not applied on this route" if (
        enabled and getattr(media, "is_audio_only", False)) else hint


def schedule_music_analysis(path, media, audio_track, owner, cfg) -> bool:
    """Schedule bounded analysis for this and the next queued audio track."""
    audio = settings.AudioSettings.from_config(cfg)
    if not (audio.music_autogain and media.is_audio_only and audio.loudness == loudness.DEFAULT):
        return False
    selected = preferred_audio_track(media, audio_track)
    track = selected.index if selected is not None else 0
    profile = cfg["audio"]
    filters = tuple(AUDIO_FILTERS.get(profile) or ())
    downmix = (audio_downmix.downmix_filter(selected.channels, selected.layout, profile)
               if selected is not None else None)
    loudness.schedule_analysis(path, track, profile, downmix=downmix, pre_filters=filters)
    choices = settings.TrackSettings.from_config(cfg).audio_by_file
    queued = tuple(getattr(owner, "queue", ()) or ())
    try:
        upcoming = queued[queued.index(str(path)) + 1:]
    except ValueError:
        upcoming = ()
    for candidate in upcoming:
        if pathlib.Path(candidate).suffix.lower() not in AUDIO_EXTS:
            continue
        choice = choices.get(candidate, -1) if isinstance(choices, dict) else -1
        next_track = choice if type(choice) is int and choice >= 0 else 0
        loudness.schedule_analysis(candidate, next_track, profile, pre_filters=filters)
        break
    return True


def monitor_summary(profile: str, gain_db: float,
                    loudness_mode: str = loudness.DEFAULT, *,
                    music_state=None, compressor: dict | None = None) -> tuple[list, str]:
    """Metering chain and a concise hint for the current audio settings."""
    music_mode = loudness_mode in {"music_autogain", "music_autogain_measured"}
    measured = loudness_mode == "music_autogain_measured"
    if music_mode:
        loudness_mode = loudness.DEFAULT
    chain = audio_filters(profile, gain_db, loudness_mode, compressor)
    hint = AUDIO_LABELS.get(profile, profile)
    if gain_db > 0:
        hint += f" · +{gain_db:g} dB"
    if loudness.normalize(loudness_mode) != loudness.DEFAULT:
        hint += f" · {loudness.label(loudness_mode)}"
    if music_mode or getattr(music_state, "music_autogain", False):
        chain.append(loudness.music_filter(None))
        hint += " · Music autogain" + (
            " (measured)" if measured or getattr(music_state, "music_autogain_measured", False)
            else " (streaming fallback)")
    return chain, hint


def _finite_speed(speed: float) -> float:
    """Playback speed bounded like ``atempo_filters`` (NaN means normal speed)."""
    speed = float(speed)
    if speed != speed:
        return 1.0
    return min(max(0.05, speed), 100.0)


def _finite_offset(offset: float, duration: float) -> float:
    """Seek offset that is finite, >= 0 and (when known) inside the media.

    ``-ss inf``/``nan`` or a receiver seek to infinity must never be emitted,
    including when the duration is unknown (0).
    """
    offset = float(offset)
    if not math.isfinite(offset):
        offset = 0.0 if offset != offset or offset < 0 else float("inf")
    offset = max(0.0, offset)
    if duration and duration > 0:
        return min(offset, max(0.0, duration - 1.0))
    return 0.0 if math.isinf(offset) else offset


def _reset_progress_file(path: pathlib.Path) -> None:
    """Clear old encoder progress without requiring delete-sharing on Windows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb"):
        pass


def atempo_filters(speed: float) -> list:
    """Build one or more ffmpeg ``atempo`` filters for a playback speed.

    A single ``atempo`` only supports 0.5x–2.0x, so out-of-range speeds are
    achieved by chaining filters (each multiplies the rate).  Returns an empty
    list for normal 1.0x playback.
    """
    speed = float(speed)
    if speed != speed:  # NaN: treat as normal speed rather than loop or crash
        return []
    # Clamp so a non-finite/absurd speed cannot make the halving loops spin
    # forever (inf / 2.0 is still inf).
    speed = min(max(0.05, speed), 100.0)
    if speed == 1.0:
        return []
    filters: list = []
    remaining = speed
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        filters.append("atempo=0.5")
        remaining /= 0.5
    filters.append(f"atempo={remaining:g}")
    return filters


_ROTATION_FILTERS = {
    0: [],
    90: ["transpose=1"],
    180: ["transpose=2,transpose=2"],
    270: ["transpose=2"],
}


def normalize_rotation(degrees) -> int:
    """Return a valid ffmpeg rotation (0/90/180/270 degrees clockwise), defaulting to 0."""
    try:
        degrees = int(degrees)
    except (TypeError, ValueError):
        return 0
    return degrees if degrees in _ROTATION_FILTERS else 0


def rotation_filters(degrees: int) -> list[str]:
    """ffmpeg ``-vf`` entries that rotate the video by *degrees* clockwise."""
    return list(_ROTATION_FILTERS.get(normalize_rotation(degrees), []))


_VOLUME_CACHE: "OrderedDict[tuple, float]" = OrderedDict()
_VOLUME_CACHE_LIMIT = 64
_VOLUME_LOCK = threading.Lock()
_TRIM_PENDING: OrderedDict[tuple, Future] = OrderedDict()
_TRIM_SCOPES: dict[tuple, task_runtime.Scope] = {}
_TRIM_PENDING_LOCK = threading.RLock()


def _volume_cache_key(path: str, max_seconds: int, track: int,
                      downmix: str | None = None) -> tuple | None:
    """Identity of one measurement; None when the file cannot be identified.

    Size and mtime invalidate the entry when the film changes; the track and
    window are part of the key because each is a different measurement.
    """
    try:
        info = os.stat(path)
        return (os.path.realpath(path), info.st_size, info.st_mtime_ns, track, max_seconds, downmix)
    except OSError:
        return None


def measure_mean_volume(path: str, max_seconds: int = 60,
                        audio_track_index: int = 0,
                        downmix: str | None = None) -> float | None:
    """Quick volumedetect pass over the first *max_seconds* of one audio track.

    ``audio_track_index`` is the relative ``0:a:N`` stream, matching the track
    selected for the cast; measuring the default track would trim the wrong
    soundtrack. Skips video (``-vn``) so this is fast even for large files.
    Returns mean volume in dBFS, or ``None`` when the file has no audio stream
    or ffmpeg fails. Bounded by a 30-second timeout so a corrupt file cannot
    stall cast startup. ``downmix`` is an optional ``pan`` filter applied
    first, so the level is measured on the signal that will actually be sent.
    """
    track = (audio_track_index if type(audio_track_index) is int
             and audio_track_index >= 0 else 0)
    # Results are cached for the running app: a VAAPI-to-software retry and
    # every seek restart would otherwise repeat a pass that can take 30 s.
    # Only successful measurements are kept, so a transient failure or
    # timeout is retried rather than remembered.
    key = _volume_cache_key(path, max_seconds, track, downmix)
    if key is not None:
        with _VOLUME_LOCK:
            if key in _VOLUME_CACHE:
                _VOLUME_CACHE.move_to_end(key)
                return _VOLUME_CACHE[key]
    try:
        result = subprocess.run(
            [media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-i", path, "-map", f"0:a:{track}?",
             "-t", str(max_seconds), "-vn",
             "-af", ",".join([downmix, "volumedetect"] if downmix else ["volumedetect"]),
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for line in result.stderr.splitlines():
        if "mean_volume:" in line:
            try:
                value = float(line.split("mean_volume:")[1].split("dB")[0].strip())
            except (ValueError, IndexError):
                continue
            if key is not None and math.isfinite(value):
                with _VOLUME_LOCK:
                    _VOLUME_CACHE[key] = value
                    while len(_VOLUME_CACHE) > _VOLUME_CACHE_LIMIT:
                        _VOLUME_CACHE.popitem(last=False)
            return value
    return None


def auto_trim_gain(path: str, profile: str, audio_track_index: int = 0,
                   downmix: str | None = None) -> float:
    """Deprecated compatibility shim; compressor profiles do not auto-trim."""
    return 0.0


def _cached_auto_trim_gain(path: str, profile: str, audio_track_index: int = 0,
                           downmix: str | None = None) -> float:
    """Use a completed trim measurement or schedule it without delaying playback.

    A late result is stored under the file fingerprint, track and mix that
    produced it, so it can only affect a later start of that same source.
    """
    if profile == "original":
        return 0.0
    track = (audio_track_index if type(audio_track_index) is int
             and audio_track_index >= 0 else 0)
    key = _volume_cache_key(path, 60, track, downmix)
    if key is None:
        return 0.0
    with _VOLUME_LOCK:
        if key in _VOLUME_CACHE:
            _VOLUME_CACHE.move_to_end(key)
            mean = _VOLUME_CACHE[key]
        else:
            mean = None
    if mean is not None:
        lo, hi = _AUTO_TRIM_CLAMP_DB
        return max(lo, min(hi, _AUTO_TRIM_TARGET_DB - mean))

    with _TRIM_PENDING_LOCK:
        if key not in _TRIM_PENDING:
            # Keep queued work bounded; the active measurement is never cancelled.
            if len(_TRIM_PENDING) < 4:
                runtime = task_runtime.shared()
                scope = runtime.scope(deadline=35.0)
                future = runtime.submit(
                    "cpu", scope,
                    lambda _scope: measure_mean_volume(path, 60, track, downmix))
                if future is None:
                    scope.cancel()
                    return 0.0
                _TRIM_PENDING[key] = future
                _TRIM_SCOPES[key] = scope

                def finished(_future: Future, cache_key: tuple = key) -> None:
                    with _TRIM_PENDING_LOCK:
                        _TRIM_PENDING.pop(cache_key, None)
                        completed_scope = _TRIM_SCOPES.pop(cache_key, None)
                    if completed_scope is not None:
                        completed_scope.cancel()

                future.add_done_callback(finished)
    return 0.0


def effective_chain(path: str, profile: str, manual_gain_db: float = 0.0,
                    audio_track_index: int = 0,
                    loudness_mode: str = loudness.DEFAULT) -> list:
    """Build filters from explicit gain, profile and optional loudness mode.

    Dialogue compression now leaves ordinary programme levels alone; music
    autogain remains a separate explicit loudness-normalization feature.
    """
    return audio_filters(profile, manual_gain_db, loudness_mode)


#: Only-IDLE time after catt announces its LOAD before a never-buffered cast is refused (#8816).
DIRECT_IDLE_QUIET_SECONDS = 10.0


class _HelperOutput:
    """Read one load helper's output without ever blocking on a live helper.

    No thread: the confirmation loop polls. Where the pipe cannot be made
    non-blocking (Windows before Python 3.12) there is simply no evidence and
    the full confirmation deadline applies.
    """

    MAX_LINE_BYTES = 8192

    def __init__(self, caster) -> None:
        self.caster = caster
        self.count = 0
        self.load_sent = False
        self._lines: deque[str] = deque(maxlen=20)
        self._partial = b""
        self._partial_truncated = False
        self._fd: int | None = None
        try:
            fd = caster.stdout.fileno()
            if isinstance(fd, int):
                os.set_blocking(fd, False)
                self._fd = fd
        except (AttributeError, OSError, ValueError):
            self._fd = None

    @property
    def readable(self) -> bool:
        """False when the pipe was left to the ordinary blocking read."""
        return self._fd is not None

    def poll(self) -> None:
        if self._fd is None:
            return
        try:
            for _ in range(16):  # bounded, even against a chattering helper
                chunk = os.read(self._fd, 65536)
                if not chunk:
                    return
                self._consume_chunk(chunk)
        except OSError:
            return  # nothing to read yet

    def _consume_chunk(self, chunk: bytes) -> None:
        if not chunk:
            return
        # Partial output is activity too, even if a helper never writes a
        # newline. Bound the retained suffix, not the total observed activity.
        self.count += 1
        parts = chunk.split(b"\n")
        for index, part in enumerate(parts):
            combined = self._partial + part
            if len(combined) > self.MAX_LINE_BYTES:
                self._partial_truncated = True
            self._partial = combined[-self.MAX_LINE_BYTES:]
            if index == len(parts) - 1:
                break
            self.feed(self._partial.decode("utf-8", "replace").rstrip("\r") + "\n",
                      load_evidence=not self._partial_truncated)
            self._partial = b""
            self._partial_truncated = False

    def feed(self, line: str, *, load_evidence: bool = True) -> None:
        self._lines.append(line[-(self.MAX_LINE_BYTES + 1):])
        # A retained suffix is not the beginning of a helper announcement.
        self.load_sent = self.load_sent or (
            load_evidence and line.startswith(('Playing "', 'Showing "')))
        self.count += 1

    def text(self) -> str:
        self.poll()
        return "".join(self._lines) + self._partial.decode("utf-8", "replace")


class DirectPlaybackRejected(StreamPreparationError):
    """The receiver repeatedly reported IDLE after taking up a direct load."""

    def __init__(self) -> None:
        super().__init__("Receiver rejected the direct playback request.",
                         code="cast.playback_unconfirmed")


@dataclass(frozen=True)
class AudioTrack:
    """One audio stream, indexed relative to other audio tracks (0:a:N)."""
    index: int
    codec: str
    channels: int = 0
    language: str = ""
    title: str = ""
    layout: str = ""
    default: bool = False
    profile: str = ""
    sample_rate: int = 0  # Hz; 0 when the probe did not report it

    @property
    def label(self) -> str:
        parts = [self.language.upper() if self.language else "Undetermined"]
        if self.title:
            parts.append(self.title)
        parts.append(self.codec.upper() or "Unknown codec")
        if self.layout:
            parts.append(self.layout)
        elif self.channels:
            parts.append(f"{self.channels} channels")
        if self.default:
            parts.append("default")
        return " · ".join(parts)


def preferred_audio_track(media: "MediaInfo", requested: int = -1) -> AudioTrack | None:
    """Resolve a requested relative audio index, or default/first in auto mode."""
    if requested >= 0:
        return next((t for t in media.audio_streams if t.index == requested), None)
    chosen = language_prefs.choose_audio(media.audio_streams, language_prefs.load(media.path))
    if chosen is not None:
        return chosen
    return next((t for t in media.audio_streams if t.default), None) or (
        media.audio_streams[0] if media.audio_streams else None
    )


def media_summary(media: "MediaInfo") -> str:
    """Describe audio-only media without inventing a video resolution."""
    if media.is_audio_only:
        return " · ".join(bit for bit in (
            f"Audio · {media.acodec or 'unknown codec'}",
            f"{media.channels}ch" if media.channels else "",
        ) if bit)
    return " · ".join(bit for bit in (media.resolution, media.vcodec) if bit)


def audio_cast_options(media: "MediaInfo", subs_mode: str,
                       subs_path: pathlib.Path | None, burn: bool,
                       *, dlna: bool = False) -> tuple[pathlib.Path | None, bool]:
    """Resolve subtitle settings for audio-only media before receiver changes."""
    if getattr(media, "is_audio_only", False) is not True:
        return subs_path, burn
    if subs_mode in {"pick", "embedded"}:
        raise StreamPreparationError("Audio-only media does not support subtitles; choose Auto or Off", code="subtitle.audio_only")
    if dlna:
        raise StreamPreparationError("This DLNA receiver profile has not been verified for audio-only playback; choose a Google Cast target", code="cast.audio_only_unverified")
    return None, False


@dataclass(frozen=True)
class SubtitleTrack:
    """An embedded subtitle stream with a stream-relative FFmpeg si index."""
    index: int
    codec: str
    language: str = ""
    title: str = ""
    default: bool = False
    forced: bool = False

    @property
    def is_text(self) -> bool:
        return self.codec in TEXT_SUBTITLE_CODECS

    @property
    def is_bitmap(self) -> bool:
        return self.codec in BITMAP_SUBTITLE_CODECS

    @property
    def is_supported(self) -> bool:
        return self.is_text or self.is_bitmap

    @property
    def label(self) -> str:
        parts = [self.language.upper() if self.language else "Undetermined", self.title or self.codec]
        if self.forced:
            parts.append("forced")
        elif self.default:
            parts.append("default")
        if self.is_bitmap:
            parts.append("image track")
        elif not self.is_text:
            parts.append("unsupported subtitle format")
        return " · ".join(parts)


def preferred_embedded_subtitle(media: "MediaInfo", selected: int = -1) -> SubtitleTrack | None:
    """Select a supported text or bitmap track without guessing unknown formats."""
    if selected >= 0:
        return next((t for t in media.subtitle_tracks if t.index == selected and t.is_supported), None)
    supported = [t for t in media.subtitle_tracks if t.is_supported]
    if not supported:
        return None
    prefs = language_prefs.load(media.path)
    if prefs.subtitles:
        decision = language_prefs.choose_subtitle(supported, prefs, preferred_audio_track(media))
        if decision.decided:
            return decision.track
    return min(supported, key=lambda t: (
        not t.forced, not t.default, t.language.lower() not in {"en", "eng", "english"}, t.index
    ))


@dataclass(frozen=True)
class Chapter:
    """Source timeline chapter, independent from HLS stream offset."""
    start: float
    end: float
    title: str


MAX_CHAPTERS = 128


def _chapter_seconds(item: dict, field: str) -> float | None:
    try:
        ticks = item[field]
        if type(ticks) not in (str, int) or len(str(ticks)) > 24:
            raise ValueError("invalid chapter ticks")
        time_base = Fraction(str(item["time_base"]))
        if not 0 < time_base <= 1:
            raise ValueError("invalid time base")
        value = float(int(ticks) * time_base)
    except (KeyError, ValueError, TypeError, ZeroDivisionError, OverflowError):
        try:
            value = float(item[field + "_time"])
        except (KeyError, ValueError, TypeError, OverflowError):
            return None
    return value if math.isfinite(value) and 0 <= value <= 100_000_000 else None


def parse_chapters(value: object, duration: float = 0.0) -> tuple[Chapter, ...]:
    """Conservative flat-chapter parser; never invent an alternate edition map."""
    if not isinstance(value, list):
        return ()
    cap = duration if isinstance(duration, (int, float)) and math.isfinite(duration) and duration > 0 else None
    result: list[Chapter] = []
    for item in value[:MAX_CHAPTERS * 4]:
        if not isinstance(item, dict):
            continue
        start, end = _chapter_seconds(item, "start"), _chapter_seconds(item, "end")
        if start is None or end is None or end <= start:
            continue
        if cap is not None:
            if start >= cap:
                continue
            end = min(end, cap)
        if result and start < result[-1].end:
            continue  # Overlapping edition/segment markers are not safely seekable.
        tags = item.get("tags")
        raw_title = tags.get("title") if isinstance(tags, dict) else None
        title = " ".join(raw_title.split()) if isinstance(raw_title, str) else ""
        title = "".join(ch for ch in title if ch.isprintable())[:96]
        result.append(Chapter(start, end, title or f"Chapter {len(result) + 1}"))
        if len(result) >= MAX_CHAPTERS:
            break
    return tuple(result)


@dataclass
class MediaInfo:
    path: pathlib.Path
    duration: float = 0.0
    title: str = ""
    artist: str = ""
    album: str = ""
    track_number: int = 0
    disc_number: int = 0
    # FFprobe's absolute input stream index (not ordinal among video tracks).
    # Cover artwork can occupy stream 0, before the actual motion picture.
    video_stream_index: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    vcodec: str = ""
    vprofile: str = ""
    vlevel: int = 0  # ffprobe H.264 level (41 = 4.1); 0 when unknown
    pix_fmt: str = ""
    acodec: str = ""
    acodec_profile: str = ""
    channels: int = 0
    audio_tracks: int = 0
    audio_streams: list[AudioTrack] = field(default_factory=list)
    subtitle_tracks: list[SubtitleTrack] = field(default_factory=list)
    chapters: tuple[Chapter, ...] = ()
    audio_only: bool = False
    size: int = 0
    bitrate: int = 0
    direct_ok: bool = False
    direct_reason: str = ""
    color_transfer: str = ""
    color_primaries: str = ""
    color_space: str = ""
    # In-memory only: registry owns the generation and its decoder URL.
    browser_source: object | None = field(default=None, repr=False, compare=False)

    @property
    def has_video(self) -> bool:
        """Whether probe found a real motion-video stream (cover art is excluded)."""
        return bool(self.vcodec)

    @property
    def is_audio_only(self) -> bool:
        """Whether the file has audio but no motion-video stream."""
        return self.audio_only

    @property
    def resolution(self) -> str:
        if self.width and self.height:
            return f"{self.width}x{self.height}"
        return "unknown"

    @property
    def size_label(self) -> str:
        value = float(self.size)
        for unit in ("B", "KB", "MB", "GB"):
            if value < 1024 or unit == "GB":
                if unit == "B":
                    return f"{value:.0f} {unit}"
                return f"{value:.1f} {unit}"
            value /= 1024
        return ""

    @property
    def bitrate_label(self) -> str:
        if not self.bitrate:
            return ""
        return f"{self.bitrate / 1_000_000:.1f} Mbps"


def _is_loopback_ipv4(value: str) -> bool:
    try:
        return ipaddress.IPv4Address(value).is_loopback
    except ipaddress.AddressValueError:
        return False


def _usable_ipv4(value: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        return False
    return not (addr.is_loopback or addr.is_link_local or
                addr.is_unspecified or addr.is_multicast)


def _may_still_be_arriving(path: pathlib.Path) -> bool:
    """A guest upload may be cast while it is still arriving; only -readrate
    keeps FFmpeg behind the transfer, so such a file must not burst-read."""
    cache = os.environ.get("XDG_CACHE_HOME") or str(pathlib.Path.home() / ".cache")
    selected = storage_folder.configured(pathlib.Path(__file__).resolve().parents[1])
    root = ((selected if selected is not None else pathlib.Path(cache) / paths.APP_DIR)
            / "portal-uploads")
    try:
        inside = pathlib.Path(path).resolve().is_relative_to(root.resolve())
    except (OSError, ValueError, RuntimeError):
        return True
    if not inside:
        return False
    # Only the staging file (early cast) or a still-registered arriving source
    # can grow; a finished upload bursts like any library file (#2389).
    return pathlib.Path(path).suffix.lower() == ".partial" or growing_http.is_arriving(path)


def require_compatible_ffmpeg() -> tuple[int, int]:
    """Fail before changing active Cast ownership if HLS features are missing."""
    try:
        return ffmpeg_compat.require_supported_ffmpeg()
    except ffmpeg_compat.FFmpegVersionError as exc:
        raise errors.coded(StreamError(str(exc)), exc.code) from exc


def host_ip(device_host: str | None = None) -> str:
    """Choose an outbound LAN IP, preferring the receiver's real route.

    A UDP connect only selects a source address; it sends no packet. If the
    route is unavailable (e.g. isolated LAN), enumerate private IPv4 interface
    addresses on Linux/macOS/Windows. No Linux-only hostname command.
    """
    import demo_mode
    if demo_mode.active():
        # The demo receiver is loopback-only and refuses non-loopback media
        # URLs (#1987). A device-less prewarm must still advertise 127.0.0.1,
        # never this host's LAN address.
        return "127.0.0.1"
    if device_host and _is_loopback_ipv4(device_host):
        # A loopback receiver (the headless e2e fake, #3225) can only reach
        # loopback media URLs; this host's LAN address would be refused.
        return "127.0.0.1"
    if device_host and _usable_ipv4(device_host):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((device_host, 8009))
                candidate = sock.getsockname()[0]
            if _usable_ipv4(candidate):
                return candidate
        except OSError:
            pass

    candidate = lan_interfaces.select_private_lan_ip(device_host)
    if candidate:
        return candidate

    # The default route can work even if OS interface enumeration is denied.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            candidate = sock.getsockname()[0]
        if _usable_ipv4(candidate):
            return candidate
    except OSError:
        pass

    raise errors.coded(StreamError(
        "No usable LAN IPv4 source address for streaming. "
        "Check that Wi-Fi/Ethernet is connected and the receiver is reachable "
        "on the selected network (interface enumeration and route probe failed)."
    ), "network.interface_unavailable")

_IS_WINDOWS = os.name == "nt"


def pid_alive(pid: int | None) -> bool:
    """Return True only if *pid* exists, without ever signalling it.

    ``os.kill(pid, 0)`` is an existence probe on POSIX, but on Windows
    ``os.kill`` maps to ``TerminateProcess`` for any signal, so probing a
    stale saved PID would kill an unrelated process. Windows therefore uses a
    query-only handle instead of ``os.kill``.
    """
    if not pid or pid <= 0:
        return False
    if _IS_WINDOWS:
        if pid > 0xFFFFFFFF:  # Win32 process ids are DWORDs: no process has this id
            return False
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, OverflowError, ValueError):
        return False
    except PermissionError:
        return True
    except OSError:
        # Out-of-range or otherwise invalid PID (e.g. from a corrupt state file).
        return False


def _pid_alive_windows(pid: int) -> bool:
    """Query whether *pid* is running without terminating it (Win32 only)."""
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.windll.kernel32
    except (ImportError, AttributeError):  # pragma: no cover - non-Windows
        return False
    process_query_limited_information = 0x1000
    still_active = 259
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def _pid_is_ours(pid: int | None, role: str, expected_start: float = 0.0) -> bool:
    """Do not adopt a reused saved PID, foreign user or different command."""
    if not pid or pid <= 1:
        return False
    if process_identity.psutil is not None:
        return process_identity.matches(
            process_identity.snapshot(pid), role,
            expected_start=expected_start if expected_start > 0 else None,
            server_script=str(SERVER_SCRIPT), progress_file=str(PROGRESS_FILE),
        )
    # Source-only Linux fallback permits read-only PID observation, never
    # signalling. Saved-session adoption requires an epoch birth time, which
    # /proc start ticks alone cannot validate without the original boot clock.
    if platform.system() != "Linux" or expected_start > 0 or not pid_alive(pid):
        return False
    try:
        argv = tuple(
            part.decode("utf-8", "replace")
            for part in pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            if part
        )
    except OSError:
        return False
    return process_identity.role_of(
        argv, server_script=str(SERVER_SCRIPT), progress_file=str(PROGRESS_FILE),
    ) == role


def _note_termination(role: str, pid: object) -> None:
    """Name the caller of every stop signal in server.log (#7480).

    The server only logs that it received SIGTERM; this adds who sent it. Frames
    are function names and line numbers only, so the line carries no paths.
    Best-effort: a logging failure never changes what gets signalled.
    """
    try:
        frames = traceback.extract_stack(limit=7)[:-2]
        chain = " < ".join(f"{f.name}:{f.lineno}" for f in reversed(frames))
        error_log.ErrorLog(str(ROOT / "server.log")).add(
            f"terminating {role} pid={pid} from {chain}")
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break shutdown
        _ATTEMPT_LOG.debug("termination note failed: %s", exc)


def _terminate_pid(pid: int | None, role: str, expected_start: float = 0.0) -> None:
    """Never use os.kill on an unverified saved PID (especially on Windows)."""
    _note_termination(role, pid)
    process_identity.stop_verified(
        pid, role, expected_start=expected_start if expected_start > 0 else None,
        server_script=str(SERVER_SCRIPT), progress_file=str(PROGRESS_FILE),
    )

class PidHandle:
    """Minimal Popen-like handle for verified processes restored from disk."""

    def __init__(self, pid: int, role: str, created_at: float = 0.0) -> None:
        self.pid = pid
        self.role = role
        self.created_at = created_at

    def poll(self) -> int | None:
        return None if _pid_is_ours(self.pid, self.role, self.created_at) else -1

    def terminate(self) -> None:
        _terminate_pid(self.pid, self.role, self.created_at)

    def wait(self, timeout: float | None = None) -> int:
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.poll() is None:
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("process did not exit")
            time.sleep(0.1)
        return 0


def _kill_windows_tree(pid: int) -> bool:
    """End *pid* and its children; a launcher such as Chocolatey's ffmpeg shim leaves them running."""
    taskkill = pathlib.Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
    try:
        return subprocess.run(
            [str(taskkill), "/PID", str(pid), "/T", "/F"], timeout=4, check=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        _ATTEMPT_LOG.debug("taskkill failed (%s); signalling the leader", exc)
        return False


def _signal_group_or_proc(proc, sig: int) -> None:
    """Signal the whole process group of a child we started in its own session."""
    pid = getattr(proc, "pid", 0)
    if sig == signal.SIGTERM:
        _note_termination("child", pid)
    killpg = getattr(os, "killpg", None)
    if killpg is not None and type(pid) is int and pid > 1 and isinstance(proc, subprocess.Popen):
        try:
            killpg(pid, sig)
            return
        except OSError as exc:  # not a group leader / already gone: signal the leader itself
            _ATTEMPT_LOG.debug("process-group signal failed (%s); signalling the leader", exc)
    elif sys.platform == "win32" and type(pid) is int and pid > 1 and isinstance(proc, subprocess.Popen):
        if _kill_windows_tree(pid):
            return
    if sig == getattr(signal, "SIGKILL", None) or not hasattr(proc, "terminate"):
        proc.kill()
    else:
        proc.terminate()


def _terminate(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        _signal_group_or_proc(proc, signal.SIGTERM)
        proc.wait(timeout=4)
    except (OSError, subprocess.SubprocessError):
        try:
            _signal_group_or_proc(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
            proc.wait(timeout=2)   # reap: never leave the killed child a zombie
        except (OSError, subprocess.SubprocessError):
            pass


def _terminate_all(*procs) -> None:
    """Stop several children together: one shared grace period, not one each."""
    live = [p for p in procs if p is not None and p.poll() is None]
    stubborn = []
    for proc in live:
        try:
            _signal_group_or_proc(proc, signal.SIGTERM)
        except OSError:
            stubborn.append(proc)
    deadline = time.monotonic() + 4
    for proc in live:
        if proc in stubborn:
            continue
        try:
            proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        except (OSError, subprocess.SubprocessError):
            stubborn.append(proc)
    for proc in stubborn:
        try:
            _signal_group_or_proc(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
            proc.wait(timeout=2)   # reap: never leave the killed child a zombie
        except (OSError, subprocess.SubprocessError) as exc:
            _ATTEMPT_LOG.debug("child did not exit after SIGKILL: %s", exc)


# Plan (#822): record transcode start/stop/failure as typed local activity at
# the boundaries that already exist -- the per-attempt outcome in
# ``_end_attempt`` and the session teardown in ``stop``. Only a controlled
# result word and a bounded duration are sent; the free-form attempt reason is
# never forwarded, so no path, URL or receiver identifier can reach the store.
def _transcode_outcome_event(outcome: str) -> tuple[str, str]:
    """Map an attempt outcome to a controlled (event_type, result) pair."""
    if outcome == "started":
        return "transcode_start", "started"
    if outcome == "stalled-retry-software":
        return "transcode_failure", "stalled"
    if outcome == "cancelled":
        return "transcode_stop", "stopped"
    return "transcode_failure", "failed"


def _record_transcode_event(event_type: str, result: str, *, duration_ms: int = 0) -> None:
    """Best-effort transcode lifecycle activity event (#822); never raises."""
    try:
        import install_store
        details = {"result": result}
        if duration_ms > 0:
            details["duration_ms"] = duration_ms
        install_store.record_event(event_type, details)
    except Exception as exc:  # noqa: BLE001 - diagnostics must never affect playback
        _ATTEMPT_LOG.debug("transcode activity event dropped: %s", exc)


def _duration_seconds(raw: object) -> float:
    """Parse FFprobe format/stream duration, including MKV DURATION tags."""
    if raw is None:
        return 0.0
    try:
        value = str(raw).strip()
        if ":" in value:
            parts = value.split(":")
            if len(parts) != 3:
                return 0.0
            hours, minutes, seconds = map(float, parts)
            value_seconds = hours * 3600 + minutes * 60 + seconds
        else:
            value_seconds = float(value)
        return value_seconds if math.isfinite(value_seconds) and value_seconds > 0 else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _stream_duration(stream: dict) -> float:
    """Use ffprobe's seconds, Matroska duration tag, or exact time base."""
    duration = (_duration_seconds(stream.get("duration"))
                or _duration_seconds((stream.get("tags") or {}).get("DURATION")))
    if duration:
        return duration
    try:
        duration_ts = int(stream.get("duration_ts") or 0)
        time_base = Fraction(str(stream.get("time_base") or "0"))
        return _duration_seconds(float(duration_ts * time_base))
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return 0.0


def _motion_video_stream(streams: list[dict]) -> dict | None:
    """Choose real motion video, never an attached/still cover image.

    Matroska can expose a one-frame MJPEG/PNG as an ordinary video stream
    *without* attached_pic. Dispositions alone therefore are insufficient;
    check frame count and per-stream duration too. Preserve the container's
    default-track choice among genuine video tracks.
    """
    candidates = []
    image_codecs = {"mjpeg", "png", "bmp", "gif", "webp", "tiff", "jpeg2000"}
    for position, stream in enumerate(streams):
        if stream.get("codec_type") != "video":
            continue
        disposition = stream.get("disposition") or {}
        if disposition.get("attached_pic") or disposition.get("still_image"):
            continue
        duration = (
            _duration_seconds(stream.get("duration"))
            or _duration_seconds((stream.get("tags") or {}).get("DURATION"))
        )
        raw_frames = stream.get("nb_frames")
        try:
            frames = int(raw_frames) if raw_frames is not None else 0
        except (ValueError, TypeError):
            frames = 0
        codec = str(stream.get("codec_name") or "").lower()
        if codec in image_codecs and (frames == 1 or 0 < duration < 0.5):
            continue
        candidates.append((bool(disposition.get("default")), duration,
                           codec not in image_codecs, -position, stream))
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[:4])[-1]


def _rotated_dimensions(width: int, height: int, rotation: int) -> tuple[int, int]:
    """Picture bounds after FFmpeg's transpose, before output scaling."""
    return (height, width) if rotation in (90, 270) else (width, height)


class _SharedProbe:
    """One in-flight ffprobe shared by simultaneous consumers of the same file."""

    __slots__ = ("event", "data", "_users")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.data: dict | None = None
        self._users = 1  # the owning probe; each joining consumer adds one


_PROBE_LOCK = threading.Lock()
_PROBE_PENDING: dict[tuple, _SharedProbe] = {}


def _probe_identity(path: pathlib.Path) -> tuple | None:
    """Identity for sharing one cold probe; a changed file is a different identity."""
    try:
        stat = path.stat()
    except OSError:
        return None  # probing below reports the real failure
    return (str(path), stat.st_dev, stat.st_ino, stat.st_size,
            stat.st_mtime_ns, stat.st_ctime_ns)


def _leave_probe(identity: tuple, shared: _SharedProbe) -> None:
    """Drop the shared entry once the last consumer of this identity is done."""
    with _PROBE_LOCK:
        shared._users -= 1
        if shared._users == 0 and _PROBE_PENDING.get(identity) is shared:
            _PROBE_PENDING.pop(identity, None)


def ffprobe(path: pathlib.Path, *, cancel: threading.Event | None = None) -> MediaInfo:
    """Probe an ordinary local file without changing its existing input policy.

    Simultaneous consumers of the same unchanged file share one ffprobe run.
    A changed file, or a retry after a failed probe, probes again.
    """
    media = MediaInfo(path=path)
    with contextlib.suppress(OSError):  # size is informational; probing below reports real failures
        media.size = path.stat().st_size
    identity = _probe_identity(path)
    if identity is None:
        return _probe_media(media, str(path), cancel=cancel)
    while True:
        if cancel is not None and cancel.is_set():
            raise StreamError("Media probe cancelled")
        with _PROBE_LOCK:
            shared = _PROBE_PENDING.get(identity)
            if shared is None or (shared.event.is_set() and shared.data is None):
                # A failed generation must not trap its waiters in a retry
                # loop. Old consumers retain their object, not the new slot.
                shared = _SharedProbe()
                _PROBE_PENDING[identity] = shared
                owner = True
            else:
                shared._users += 1
                owner = False
        if owner:
            break
        try:
            if cancel is None:
                shared.event.wait()
            else:
                while not cancel.is_set() and not shared.event.wait(0.05):
                    pass
                if cancel.is_set():
                    raise StreamError("Media probe cancelled")
            data = shared.data
        finally:
            _leave_probe(identity, shared)
        if data is not None:
            _read_probe_into(media, data)
            return media
        # The shared probe failed; this consumer retries it as a fresh owner.
    try:
        data = _run_ffprobe_json(str(path), cancel=cancel)
        _read_probe_into(media, data)
    except Exception:  # noqa: BLE001 - wake waiting consumers and release the probe, then re-raise
        shared.event.set()  # wake waiting consumers so they can retry
        _leave_probe(identity, shared)
        raise
    with _PROBE_LOCK:
        shared.data = data
    shared.event.set()
    _leave_probe(identity, shared)
    # Reuse the successful probe; never delay the shared waiters or re-run FFprobe.
    with contextlib.suppress(Exception):
        import local_probe_harvest
        local_probe_harvest.observe(path, identity, data)
    return media


def ffprobe_browser(source, name: str, *, cancel: threading.Event | None = None) -> MediaInfo:
    """Probe one registered browser generation, never a caller-supplied URL.

    Initially admit only self-contained ISO BMFF media. Other demuxers and
    external data references need separate qualification before activation.
    The MediaInfo path is a logical name, not a readable local file.
    """
    from browser_range_transport import RangeSession

    if not isinstance(source, RangeSession):
        raise TypeError("browser probe requires a registered range session")
    if (not isinstance(name, str) or not name or len(name) > 255
            or "/" in name or chr(92) in name or chr(0) in name):
        raise ValueError("invalid browser media name")
    path = pathlib.Path(name)
    if path.suffix.lower() not in {".mp4", ".m4v", ".mov"}:
        raise StreamPreparationError(
            "This browser source requires a completed upload", code="media.probe_failed")
    media = MediaInfo(path=path, browser_source=source)
    media.size = source.total
    return _probe_media(media, source.input_url(), cancel=cancel, browser=True)


MESH_STREAM_SUFFIXES = frozenset({".mp4", ".m4v", ".mov", ".mkv", ".webm"})


def _is_mesh_source(source) -> bool:
    """Marker check, so the cast agent closure never imports mesh modules."""
    return getattr(source, "is_mesh_source", False) is True


def ffprobe_mesh(source, name: str, *, cancel: threading.Event | None = None) -> MediaInfo:
    """Probe a verified peer generation via the restricted remote MOV demuxer.

    The caller owns the source until playback retires. Failed probes close the
    source immediately; retries need a fresh generation.
    """
    if not _is_mesh_source(source):
        raise TypeError("mesh probe requires a verified mesh playback source")
    try:
        if (not isinstance(name, str) or not name or len(name) > 255
                or "/" in name or chr(92) in name or chr(0) in name):
            raise ValueError("invalid mesh media name")
        path = pathlib.Path(name)
        if path.suffix.lower() not in MESH_STREAM_SUFFIXES:
            raise StreamPreparationError(
                "This mesh source requires a completed copy", code="media.probe_failed")
        if cancel is not None and cancel.is_set():
            raise StreamError("Media probe cancelled")
        media = MediaInfo(path=path, browser_source=source)
        media.size = source.total
        return _probe_media(media, source.input_url(), cancel=cancel, browser=True,
                            suffix=path.suffix.lower())
    except BaseException:  # noqa: BLE001 - release failed preparation then re-raise
        source.close()
        raise


def _source_auto_trim_gain(media: MediaInfo, profile: str, track: int, downmix) -> float:
    """Cold remote mesh uses the local cold-start trim default, without a file scan."""
    if _is_mesh_source(media.browser_source):
        return 0.0
    return _cached_auto_trim_gain(str(media.path), profile, audio_track_index=track, downmix=downmix)


def _browser_encoder_input(media: MediaInfo) -> list[str]:
    """Use the exact probed generation; never fall back to its display name."""
    from browser_range_transport import RangeSession

    mesh = _is_mesh_source(media.browser_source)
    if not (mesh or isinstance(media.browser_source, RangeSession)):
        raise TypeError("remote encoder requires a registered range source")
    suffix = media.path.suffix.lower() if mesh else ".mp4"
    return [*_browser_demuxer_args(suffix), "-i", media.browser_source.input_url()]


def _read_probe_into(media: MediaInfo, data: dict) -> None:
    try:
        _read_probe(media, data)
    except (ValueError, TypeError, AttributeError, ArithmeticError, RecursionError) as exc:
        raise StreamError("ffprobe returned unusable data for this file") from exc


def _probe_media(media: MediaInfo, input_name: str, *,
                 cancel: threading.Event | None, browser: bool = False, suffix: str = ".mp4") -> MediaInfo:
    _read_probe_into(media, _run_ffprobe_json(input_name, cancel=cancel, browser=browser, suffix=suffix))
    return media


def _read_probe(media: MediaInfo, data: dict) -> None:
    """Fill *media* from parsed ffprobe JSON; malformed shapes raise TypeError etc."""
    fmt = data.get("format") or {}
    media.duration = _duration_seconds(fmt.get("duration"))
    media.chapters = parse_chapters(data.get("chapters"), media.duration)
    tags = {str(key).casefold(): value for key, value in (fmt.get("tags") or {}).items()}
    media.title = str(tags.get("title") or "").strip()
    media.artist = str(tags.get("artist") or tags.get("album_artist") or "").strip()
    media.album = str(tags.get("album") or "").strip()

    def positive_tag(*names: str) -> int:
        for name in names:
            value = str(tags.get(name) or "").split("/", 1)[0].strip()
            try:
                number = int(value)
            except ValueError:
                continue
            if number > 0:
                return number
        return 0

    media.track_number = positive_tag("track", "tracknumber", "track_number")
    media.disc_number = positive_tag("disc", "discnumber", "disc_number") or 1
    try:
        media.bitrate = int(fmt.get("bit_rate") or 0)
    except (TypeError, ValueError):
        pass
    streams = data.get("streams") or []
    selected_video = _motion_video_stream(streams)
    subtitle_index = 0
    for stream_position, stream in enumerate(streams):
        kind = stream.get("codec_type")
        if kind == "video" and stream is selected_video:
            media.video_stream_index = int(stream.get("index", stream_position))
            media.vcodec = str(stream.get("codec_name") or "")
            media.vprofile = str(stream.get("profile") or "")
            media.vlevel = stream.get("level") if type(stream.get("level")) is int else 0
            media.pix_fmt = str(stream.get("pix_fmt") or "")
            media.color_transfer = str(stream.get("color_transfer") or "").lower()
            media.color_primaries = str(stream.get("color_primaries") or "").lower()
            media.color_space = str(stream.get("color_space") or "").lower()
            media.width = int(stream.get("width") or 0)
            media.height = int(stream.get("height") or 0)
            try:
                rate = float(Fraction(str(stream.get("avg_frame_rate") or "0")))
                media.fps = rate if math.isfinite(rate) and rate > 0 else 0.0
            except (ValueError, ZeroDivisionError, OverflowError):
                media.fps = 0.0
            if not media.duration:
                media.duration = _stream_duration(stream)
        elif kind == "audio":
            tags = stream.get("tags") or {}
            disposition = stream.get("disposition") or {}
            media.audio_streams.append(AudioTrack(
                index=media.audio_tracks,
                codec=str(stream.get("codec_name") or "").lower(),
                channels=int(stream.get("channels") or 0),
                language=str(tags.get("language") or ""),
                title=str(tags.get("title") or ""),
                layout=str(stream.get("channel_layout") or ""),
                default=bool(disposition.get("default")),
                profile=str(stream.get("profile") or ""),
                sample_rate=int(stream.get("sample_rate") or 0),
            ))
            media.audio_tracks += 1
            if not media.acodec:
                media.acodec = str(stream.get("codec_name") or "")
                media.acodec_profile = str(stream.get("profile") or "")
                media.channels = int(stream.get("channels") or 0)
            if not media.duration:
                media.duration = _stream_duration(stream)
        elif kind == "subtitle":
            tags = stream.get("tags") or {}
            disposition = stream.get("disposition") or {}
            media.subtitle_tracks.append(SubtitleTrack(
                index=subtitle_index,
                codec=str(stream.get("codec_name") or "").lower(),
                language=str(tags.get("language") or ""),
                title=str(tags.get("title") or ""),
                default=bool(disposition.get("default")),
                forced=bool(disposition.get("forced")),
            ))
            subtitle_index += 1
    media.audio_only = selected_video is None and bool(media.audio_streams)
    if not media.vcodec and not media.audio_streams:
        raise errors.coded(
            StreamError("No motion-video stream found (file may contain only cover artwork)"),
            "media.no_playable_stream")
    media.direct_ok, media.direct_reason = _direct_capable(media)


def _direct_capable(media: MediaInfo) -> tuple[bool, str]:
    if media.browser_source is not None:
        return False, "Browser media uses the authenticated HLS transcode route"
    if media.is_audio_only:
        return False, "Audio-only media uses the compatible AAC transcode path"
    if not media.has_video:
        return False, "No motion-video stream is available"
    if media.path.suffix.lower() not in DIRECT_EXTS:
        return False, f"{media.path.suffix or 'This format'} plays best through the transcoder"
    if media.vcodec not in DIRECT_VCODECS:
        return False, f"{media.vcodec or 'This'} video needs transcoding"
    if media.pix_fmt and media.pix_fmt not in DIRECT_PIX_FMTS:
        return False, f"{media.pix_fmt} colour needs transcoding"
    if media.acodec and media.acodec not in DIRECT_ACODECS:
        return False, f"{media.acodec or 'This'} audio needs transcoding"
    if media.acodec and not audio_copy.audio_copy_safe(media.acodec, media.acodec_profile):
        return False, f"{media.acodec_profile or media.acodec} audio needs transcoding to AAC-LC"
    return True, "H.264/AAC plays directly with instant seeking"


def find_subtitles(path: pathlib.Path, preferred: Iterable[str] = ()) -> pathlib.Path | None:
    """Find only this movie's sidecars, not similarly named films.

    Accept Film.srt, Film.en.srt, Film.forced.srt, Film.en.ass, etc.
    Reject Film2.srt for Film.mkv. Prefer SRT for receiver compatibility.
    *preferred* is the user's ordered subtitle-language preference; a matching
    sidecar wins over an untagged one and earlier preferences win over later
    ones (#5133). With no preference the established file-name order is kept.
    """
    stem = path.stem.casefold()
    wanted = subtitle_search.preferred_codes(preferred)
    try:
        candidates = [
            entry for entry in path.parent.iterdir()
            if entry.suffix.lower() in SUBTITLE_EXTS
            and (entry.stem.casefold() == stem
                 or entry.stem.casefold().startswith(stem + "."))
            and entry.is_file()
        ]
    except OSError:
        return None
    if not candidates:
        return None
    candidates.sort(key=lambda entry: (
        subtitle_search.language_rank(entry, stem, wanted),
        entry.stem.casefold() != stem,
        entry.suffix.lower() not in CAST_SUBTITLE_EXTS,
        entry.suffix.lower() != ".srt",
        entry.name.casefold(),
    ))
    return candidates[0].resolve()


def valid_port(value: object) -> bool:
    return type(value) is int and 1024 <= value <= 65535


def configured_hls_port() -> int:
    """The ``hls_port`` setting if valid, else the default; never raises."""
    try:
        raw = json.loads(cache_policy.config_path().read_text())
        port = raw.get("hls_port") if isinstance(raw, dict) else None
    except (OSError, ValueError, RuntimeError):
        return PORT
    return port if valid_port(port) else PORT


def candidate_ports(preferred: int = PORT) -> list[int]:
    """Preferred port first, then the fallback range, without duplicates."""
    first = preferred if valid_port(preferred) else PORT
    return [first] + [p for p in range(PORT, PORT + FALLBACK_PORTS) if p != first]


def _port_open(port: int) -> bool:
    """Detect occupied ports without Windows' slow closed-port TCP connects.

    The Windows exclusive bind checks availability immediately, including
    reserved ports. It never listens or sends traffic; a failed bind is
    conservatively busy, and a separate HTTP probe proves server ownership.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            try:
                sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
                sock.bind(("127.0.0.1", port))
            except OSError:
                return True
            return False
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _server_probe(port: int = PORT, *, deadline: float | None = None
                  ) -> tuple[bool, str | None, int | None]:
    """Return (healthy, listen address, pid) for the server on our port.

    The address and pid come from the health response. A recognised obsolete
    server deliberately reports no compatible bind address, so the next cast
    replaces it only after the usual process ownership checks.
    """
    end = (time.monotonic() + SERVER_PROBE_SECONDS
           if deadline is None else min(deadline, time.monotonic() + SERVER_PROBE_SECONDS))

    def remaining() -> float:
        seconds = end - time.monotonic()
        if seconds <= 0:
            raise socket.timeout("HLS health probe deadline expired")
        return seconds

    connection = HTTPConnection("127.0.0.1", port, timeout=remaining())
    try:
        connection.connect()
        if connection.sock is not None:
            connection.sock.settimeout(remaining())
        connection.request("GET", "/_smoothcast/health")
        if connection.sock is not None:
            connection.sock.settimeout(remaining())
        response = connection.getresponse()
        if response.status != 200:
            return False, None, None
        if connection.sock is not None:
            connection.sock.settimeout(remaining())
        body = response.read(64)
        if body not in (hls_server.HEALTH_BODY, b"SmoothCast HLS server v1\n"):
            return False, None, None
        pid = response.getheader("X-SmoothCast-Pid", "")
        bound = response.getheader("X-SmoothCast-Bind") if body == hls_server.HEALTH_BODY else None
        root = response.getheader("X-SmoothCast-Root")
        if root != hls_server.root_fingerprint(ROOT):
            # A foreign profile is neither reusable nor replaceable. Even an
            # identical live server script may belong to another active room.
            if root or _MEDIA_WORKER is not None:
                return True, None, None
            # A legacy server has no root header: keep the existing verified
            # process-identity replacement path, but never reuse its listener.
            bound = None
        return True, bound, int(pid) if pid.isdigit() else None
    except (OSError, ValueError, HTTPException):
        return False, None, None
    finally:
        connection.close()


def _server_healthy(port: int = PORT, *, ours: bool = False) -> bool:
    """Verify our HLS server is listening; never mistake another app for it.

    ``ours`` additionally requires it to serve this profile's cache directory,
    so a server another process won the bind race for is not taken for the
    one just spawned (its playlists would 404).
    """
    healthy, bound, _pid = _server_probe(port)
    return healthy and (bound is not None or not ours)


@dataclass
class SessionState:
    file: str
    mode: str
    offset: float
    duration: float
    device: str
    title: str
    quality: str = "balanced"
    audio: str = "dialogue"
    audio_gain_db: float = 0.0
    audio_loudness: str = loudness.DEFAULT
    music_autogain: bool = False
    music_autogain_measured: bool = False
    audio_track_index: int = -1
    subs: str = ""
    burn_subs: bool = False
    embedded_subtitle_index: int = -1
    speed: float = 1.0
    rotation: int = 0
    started_at: float = 0.0
    ffmpeg_pid: int = 0
    server_pid: int = 0
    caster_pid: int = 0
    # OS process creation epoch times, distinct from session playback time.
    ffmpeg_created_at: float = 0.0
    server_created_at: float = 0.0
    caster_created_at: float = 0.0
    stream_url: str = ""
    direct_content_id: str = ""  # receiver identity observed at direct LOAD confirmation
    subtitle_delay_ms: int = 0
    audio_delay_ms: int = 0
    aspect_mode: str = "original"
    strip_mode: str = "autogain"
    strip_bass: float = 0.0
    strip_mid: float = 0.0
    strip_top: float = 0.0
    strip_trim: float = 0.0
    compressor_preset: str = "legacy"
    compressor_threshold_db: float = 0.0  # Custom compressor values (#6225); read only for "custom"
    compressor_ratio: float = 1.0
    compressor_attack_ms: float = 20.0
    compressor_release_ms: float = 250.0
    compressor_knee_db: float = 0.0
    compressor_mix: float = 1.0
    compressor_makeup_db: float = 0.0
    compressor_output_gain_db: float = 0.0
    eq_preset: str = "flat"
    eq_bypass: bool = False
    eq_bands: str = ""  # JSON text of the custom curve; revalidated, never executed


def load_session() -> SessionState | None:
    try:
        cache_privacy.ensure_private_directory(SESSION_FILE.parent)
        raw = json.loads(SESSION_FILE.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    known = {k: v for k, v in raw.items() if k in SessionState.__dataclass_fields__}
    return _checked_state(known)


def _field_ok(value: object, expected: type) -> bool:
    if expected is bool:
        return isinstance(value, bool)
    if isinstance(value, bool):
        return False
    if expected is float:
        return isinstance(value, (int, float)) and math.isfinite(value)
    return isinstance(value, expected)


def _checked_state(known: dict) -> SessionState | None:
    """Build a SessionState from untrusted JSON, never trusting field types.

    A hand-edited or corrupt session.json (``"server_pid": []``) must not crash
    startup cleanup or process signalling. Required fields of the wrong type
    reject the whole file; optional ones fall back to their defaults.
    """
    clean: dict = {}
    for name, spec in SessionState.__dataclass_fields__.items():
        required = spec.default is dataclasses.MISSING
        expected = str if required and name not in ("offset", "duration") else (
            float if name in ("offset", "duration") else type(spec.default))
        if name in known and _field_ok(known[name], expected):
            clean[name] = known[name]
        elif required:
            return None
    if "aspect_mode" in clean:
        clean["aspect_mode"] = aspect_override.normalize(clean["aspect_mode"])
    try:
        return SessionState(**clean)
    except TypeError:
        return None


def _save_session(state: SessionState) -> None:
    cache_privacy.write_private_json_atomic(SESSION_FILE, asdict(state))


def clear_session() -> None:
    SESSION_FILE.unlink(missing_ok=True)


def _ffmpeg_log_tail() -> bytes:
    with FFMPEG_LOG.open("rb") as handle:
        end = handle.seek(0, os.SEEK_END)
        size = min(end, _FFMPEG_LOG_TAIL_BYTES)
        handle.seek(end - size)
        return handle.read(size)


class _ReceiverUpdates:
    """Keep the latest push status and wake the confirmation worker.

    The first status that ``matches`` is also kept: a short item can report
    PLAYING and IDLE before the worker reads either (#8904).
    """

    def __init__(self, matches: Callable[[dict | None], bool]) -> None:
        self._changed = threading.Condition()
        self._latest: progress_model.ReceiverInfo | None = None
        self._matches = matches
        self._matched: progress_model.ReceiverInfo | None = None

    def publish(self, info: progress_model.ReceiverInfo) -> None:
        matched = self._matched is None and self._matches(info)
        with self._changed:
            if matched:
                self._matched = info
            self._latest = info
            self._changed.notify()

    def take(self) -> progress_model.ReceiverInfo | None:
        with self._changed:
            if self._matched is not None:
                status, self._matched = self._matched, None
                return status
            status, self._latest = self._latest, None
            return status

    def wait(self, timeout: float) -> None:
        with self._changed:
            if self._latest is None and self._matched is None:
                self._changed.wait(timeout)


# How long a cancelled LOAD waits for its own media status before giving up the STOP (#6200).
# The receiver's status trails the LOAD on a separate connection and a loaded host stretches it;
# stays inside the daemon's 5 s exit budget (headless_lifecycle.STOP_WAIT).
CANCELLED_LOAD_SETTLE = 3.5


class Session:
    """A live casting session: HLS transcode (or direct play) plus cast."""

    def __init__(self, port: int | None = None) -> None:
        # Preferred HLS port (the ``hls_port`` setting); the port actually in
        # use is whatever _start_server settles on and may be a fallback.
        self.port = port if port is not None and valid_port(port) else configured_hls_port()
        self.state: SessionState | None = None
        self.ffmpeg = None
        self.server = None
        self.caster = None
        self._helper_output: _HelperOutput | None = None  # direct casts only
        self.cancelled_load_stopped = False
        self.on_receiver_load: Callable[[str], bool] | None = None
        # Called once, from the sampler thread, if a confirmed cast's encoder dies.
        self.on_encoder_death: Callable[[], None] | None = None
        self._confirmed_encoder = None
        self._receiver_load_command: Callable[[list[str]], list[str]] | None = None
        self.receiver_ready_info: dict | None = None
        # Let the HardwareEncoder port report platform/device availability;
        # bypassing it here hid the reason in software-encode diagnostics.
        self.used_software_fallback = False
        self._vaapi_stalled = False  # set only while retrying on software
        self.audio_chain: list = []
        # Progress and segment counts are read by background sampling so GTK
        # callbacks (seekbar/details) never touch the filesystem. The snapshot
        # belongs to this Session, so a retired session's values are never used
        # after the window swaps to a new one.
        self._snapshot_lock = threading.Lock()
        self._progress_snapshot = progress_model.EMPTY
        self._segments_snapshot = 0
        self._sampler_stop = threading.Event()
        self._sampler: threading.Thread | None = None
        self._sampler_scope: task_runtime.Scope | None = None
        # Private directory holding fonts extracted from the current source's
        # MKV attachments. Removed when the session stops or restarts.
        self._fonts_dir: pathlib.Path | None = None
        self._growing_input_path: pathlib.Path | None = None
        self.uploaded_sidecars = subtitle_encoding.CastSidecars(paths.runtime_dir() / "cast-captions")

    @property
    def mode(self) -> str:
        return self.state.mode if self.state else ""

    def restore(self, state: SessionState) -> None:
        self.state = state
        self._smoothcast_direct_content_id = state.direct_content_id if state.mode == "direct" else ""
        hls_url = state.stream_url if state.mode == "transcode" else ""
        self._playlist_name, self._segment_pattern = _hls_names_from_url(hls_url)
        self._init_name = _hls_init_from_url(hls_url)
        saved_audio = state_master_strip(state)
        self.audio_chain = (audio_filters(state.audio, state.audio_gain_db, state.audio_loudness,
                                          dialogue_preset(saved_audio))
                            + eq_filters(saved_audio) + master_strip_filters(saved_audio))
        def recovered(pid: int, role: str, created_at: float):
            if (type(created_at) not in (int, float)
                    or not math.isfinite(created_at) or created_at <= 0
                    or not _pid_is_ours(pid, role, created_at)):
                return None  # Old, malformed or reused PID: fail closed.
            return PidHandle(pid, role, created_at)

        self.ffmpeg = recovered(state.ffmpeg_pid, "encoder", state.ffmpeg_created_at)
        self.server = recovered(state.server_pid, "server", state.server_created_at)
        self.caster = recovered(state.caster_pid, "caster", state.caster_created_at)
        if state.mode == "transcode":
            self._start_sampler()
        else:
            self._stop_sampler()
            with self._snapshot_lock:
                self._progress_snapshot = progress_model.EMPTY
                self._segments_snapshot = 0

    def active(self) -> bool:
        if self.mode == "direct":
            # catt may exit 0 immediately after instructing the Chromecast
            # to play. The cast keeps playing on the TV independently.
            # A successful direct session remains owned until stop/end.
            return self.state is not None
        if self.ffmpeg is not None and self.ffmpeg.poll() is None:
            return True
        return False

    def recoverable_hls(self) -> bool:
        """Completed local HLS media can outlive its encoder.

        This only proves the server has a finalized, readable playlist.
        The GUI must separately confirm that the receiver still reports
        our exact saved stream URL before reclaiming media ownership.
        """
        if self.mode != "transcode" or self.state is None:
            return False
        if self.ffmpeg is not None and self.ffmpeg.poll() is None:
            return False
        try:
            address = urlsplit(self.state.stream_url)
            port = address.port
        except ValueError:
            return False
        if (address.scheme != "http" or not address.hostname or address.username is not None
                or address.fragment or port is None or not valid_port(port)
                or any(char.isspace() for char in address.netloc)):
            return False
        playlist, pattern = _hls_names_from_url(self.state.stream_url)
        if not playlist or not pattern:
            return False
        self._playlist_name, self._segment_pattern = playlist, pattern
        self._init_name = _hls_init_from_url(self.state.stream_url)
        if not self._playlist_is_complete(ROOT / playlist) or not _server_healthy(port):
            return False
        self.port = port
        return True

    def encoder_finished(self) -> bool:
        if self.mode == "transcode":
            if self.ffmpeg is not None and self.ffmpeg.poll() is not None:
                return True
            return self.progress().done
        if self.mode == "direct":
            return self.caster is not None and self.caster.poll() is not None
        return False

    def progress(self) -> progress_model.Progress:
        """Return the last background progress snapshot (never reads disk)."""
        with self._snapshot_lock:
            return self._progress_snapshot

    def segment_count(self) -> int:
        """Return the last background segment count (never globs on the GTK thread)."""
        with self._snapshot_lock:
            return self._segments_snapshot

    def _read_progress(self, path=None) -> progress_model.Progress:
        progress_path = PROGRESS_FILE if path is None else path
        try:
            size = progress_path.stat().st_size
            with open(progress_path, "rb") as handle:
                handle.seek(max(0, size - 8192))
                tail = handle.read().decode("utf-8", "replace")
        except OSError:
            return progress_model.EMPTY
        return progress_model.parse_progress(tail)

    def _count_segments(self, root=None, pattern=None, playlist=None) -> int:
        segment_root = ROOT if root is None else root
        segment_pattern = SEGMENT_GLOB if pattern is None else pattern
        playlist_name = getattr(self, "_playlist_name", HLS_NAME) if playlist is None else playlist
        if not segment_pattern:
            # Older/invalid saved state has no verified HLS generation.
            # Never treat an empty glob as all media or crash background load.
            return 0
        # Sample only the active HLS playlist. Glob-counting here repeatedly
        # walks every historical generation in the shared cache directory.
        # A capped read stays bounded even if a damaged playlist grows huge.
        try:
            if not playlist_name or pathlib.Path(playlist_name).name != playlist_name:
                return 0
            segment_regex = re.compile(
                re.escape(segment_pattern).replace(r"\*", r"[^/]+") + r"\Z"
            )
            with open(segment_root / playlist_name, "rb") as handle:
                payload = handle.read(_PLAYLIST_PREFIX_BYTES)
            names = payload.decode("utf-8", "replace").splitlines()
            return sum(
                1 for name in names
                if name and not name.startswith("#")
                and pathlib.Path(name).name == name
                and segment_regex.fullmatch(name)
            )
        except (OSError, re.error, TypeError, ValueError):
            return 0

    def _start_sampler(self) -> None:
        """Sample progress and segment count off the GTK thread."""
        self._stop_sampler()
        stop = threading.Event()
        self._sampler_stop = stop
        runtime = task_runtime.shared()
        scope = runtime.scope()
        self._sampler_scope = scope
        # Bind the paths now so a session created inside a patched test
        # environment cannot later read the real cache.
        progress_path = PROGRESS_FILE
        root = ROOT
        pattern = getattr(self, "_segment_pattern", SEGMENT_GLOB)
        playlist = getattr(self, "_playlist_name", HLS_NAME)
        # Prime synchronously so the first UI tick already has data.
        progress = self._read_progress(progress_path)
        segments = self._count_segments(root, pattern, playlist)
        with self._snapshot_lock:
            self._progress_snapshot = progress
            self._segments_snapshot = segments

        def pump():
            while not stop.is_set() and not scope.cancelled:
                self._check_encoder(stop, root / playlist)
                progress = self._read_progress(progress_path)
                if stop.is_set() or scope.cancelled:
                    return
                segments = self._count_segments(root, pattern, playlist)
                with self._snapshot_lock:
                    # A timed-out join does not let this worker publish to
                    # a replacement cast once its disk read returns.
                    if stop.is_set() or scope.cancelled:
                        return
                    self._progress_snapshot = progress
                    self._segments_snapshot = segments
                scope.wait(0.5)

        self._sampler = runtime.spawn_daemon(
            "stream-progress-sampler", scope, lambda _scope: pump(),
            thread_name="smoothcast-progress-sampler")
        if self._sampler is None:
            scope.cancel()

    def _check_encoder(self, stop: threading.Event, playlist: pathlib.Path) -> None:
        """Report a confirmed encoder that died before finishing its stream (#8904)."""
        encoder = self._confirmed_encoder
        if (encoder is None or encoder.poll() in (None, 0) or stop.is_set()
                or self._playlist_is_complete(playlist)):
            return
        self._confirmed_encoder = None
        notify = self.on_encoder_death
        if notify is not None:
            notify()

    def _stop_sampler(self) -> None:
        self._confirmed_encoder = None
        self._sampler_stop.set()
        scope = self._sampler_scope
        self._sampler_scope = None
        if scope is not None:
            scope.cancel()
        thread = self._sampler
        self._sampler = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    _attempt = None  # per-attempt artifact folder for the encoder start in flight (#698)
    _attempt_started = 0.0  # monotonic-ish wall clock of the current attempt (#822)
    _attempt_phases = None  # seconds into the attempt at which each start phase was reached (#5696)

    def _phase(self, name: str) -> None:
        """Note that the current encoder start reached ``name``; never raises."""
        phases, started = self._attempt_phases, getattr(self, "_attempt_started", 0.0)
        if phases is not None and started:
            phases[name] = round(max(0.0, time.time() - started), 3)

    def _begin_attempt(self, args: list[str], software: bool) -> str:
        """Open an attempt folder (argv, plan reason); returns the plan reason. Never raises."""
        fallback_reason = getattr(self, "_hardware_fallback_reason", "")
        plan = (fallback_reason if software and fallback_reason else
                "software encode" if software else
                "hardware encode (VAAPI), software fallback on stall")
        self._attempt = None
        self._attempt_started = time.time()
        self._attempt_phases = {}
        try:
            import attempt_log
            self._attempt = attempt_log.begin(paths.cache_dir(), argv=[str(a) for a in args],
                                              plan_reason=plan)
        except Exception as exc:  # noqa: BLE001 - diagnostics must never break a cast
            _ATTEMPT_LOG.warning("attempt diagnostics unavailable: %s", exc)
            self._attempt = None
        return plan

    def _end_attempt(self, outcome: str, reason: str = "") -> None:
        """Keep this attempt's ffmpeg stderr tail before a retry truncates ffmpeg.log."""
        started = getattr(self, "_attempt_started", 0.0)
        duration_ms = max(0, int((time.time() - started) * 1000)) if started else 0
        _record_transcode_event(*_transcode_outcome_event(outcome), duration_ms=duration_ms)
        attempt, self._attempt = self._attempt, None
        phases, self._attempt_phases = self._attempt_phases, None
        if attempt is None:
            return
        if phases:
            # Where a start's seconds went: encoder, first segments or receiver (#5696).
            try:
                attempt.write("phases.json", json.dumps(phases))
            except OSError as exc:
                _ATTEMPT_LOG.warning("could not keep this attempt's phase timings: %s", exc)
        try:
            attempt.write("ffmpeg.log", _ffmpeg_log_tail())
        except OSError as exc:
            _ATTEMPT_LOG.warning("could not keep ffmpeg stderr for this attempt: %s", exc)
        try:
            attempt.finish(outcome, reason)
        except Exception as exc:  # noqa: BLE001 - diagnostics must never break a cast
            _ATTEMPT_LOG.warning("could not record attempt outcome: %s", exc)

    def log_tail(self, lines: int = 5) -> str:
        try:
            content = _ffmpeg_log_tail().decode("utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        return " ".join(line.strip() for line in content[-lines:] if line.strip())

    def stop_owned_hls(self, device: str, url: str, *, settle: bool = False) -> bool:
        """Release this exact SmoothCast load with at most one bounded STOP.

        After cancelling a dispatched LOAD, its media status may still be in
        flight on the independent status connection. Allow a short settlement
        window while the encoder/server remain alive. Never stop a different
        active content identity, or send a STOP without exact ownership.
        """
        try:
            deadline = time.monotonic() + CANCELLED_LOAD_SETTLE if settle else 0.0
            while True:
                remaining = deadline - time.monotonic() if settle else 2.0
                if remaining <= 0:
                    return False
                info = castctl.info(device, timeout=min(2.0, remaining))
                if playback_state.url_cast_matches(info, url):
                    accepted, _message = castctl.command(device, "stop", timeout=2.0)
                    return bool(accepted)
                if not settle:
                    return False
                if (isinstance(info, dict)
                        and castctl.player_state(info) in playback_state.PLAYING_STATES
                        and info.get("content_id")):
                    return False  # another active load: do not interfere
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                time.sleep(min(0.1, remaining))
        except Exception as exc:  # noqa: BLE001 - best-effort receiver cleanup
            castctl.log_backend_failure(f"Owned Cast release failed: {exc}")
            return False

    def _owns_shared_hls_cleanup(self, match) -> bool:
        """An active replacement's policy protects its shared session assets."""
        token = hls_server.load_policy(ROOT).token
        return not token or (match is not None and token == match.group(1))

    def _cleanup_stopped_hls(self, match) -> None:
        """Retire private output even after a replacement adopts shared assets."""
        owns_shared = self._owns_shared_hls_cleanup(match)
        if owns_shared:
            clear_session()
            if match and hls_server.load_policy(ROOT).token == match.group(1):
                (ROOT / hls_server.POLICY_NAME).unlink(missing_ok=True)
        # The legacy wildcard includes *every* generation's segments. For an
        # obsolete legacy session we leave that debris for the cache sweeper.
        pattern = getattr(self, "_segment_pattern", SEGMENT_GLOB)
        if match is not None:
            token, fmp4 = match.groups()
            pattern = f"segment-{token}-*.{'m4s' if fmp4 else 'ts'}"
        if pattern and (match is not None or owns_shared):
            for segment in ROOT.glob(pattern):
                segment.unlink(missing_ok=True)
        init_name = getattr(self, "_init_name", "")
        if init_name and re.fullmatch(r"init-[0-9a-f]{32}\.mp4", init_name):
            (ROOT / init_name).unlink(missing_ok=True)
        playlist = getattr(self, "_playlist_name", HLS_NAME)
        if playlist == HLS_NAME or _GENERATION_PLAYLIST.fullmatch(playlist):
            (ROOT / playlist).unlink(missing_ok=True)
        if owns_shared:
            for suffix in SUBTITLE_EXTS:
                (ROOT / f"burned_subs{suffix}").unlink(missing_ok=True)
            (ROOT / "receiver_subs.srt").unlink(missing_ok=True)
        font_attachments.cleanup_fonts(self._fonts_dir)
        self._fonts_dir = None

    def retain_direct_after_failed_load(self, device: str) -> bool:
        """Restore the saved session only if the receiver still owns this LOAD."""
        state = self.state
        if state is None or state.mode != "direct" or state.device != device:
            return False
        try:
            observed = castctl.info(device, timeout=2)
        except (OSError, ValueError, TypeError, TimeoutError):
            return False
        if not playback_state.direct_owned_matches(observed, state.title, state.direct_content_id):
            return False
        # The failed candidate's local cleanup may have removed the resume file.
        try:
            _save_session(state)
        except OSError as exc:
            _ATTEMPT_LOG.warning("Could not restore the previous cast resume file (errno %s)", exc.errno)
        return True

    def stop(self, device: str, *, send_stop: bool = True, replaced: bool = False,
             preserve_uploaded_subtitle: pathlib.Path | None = None) -> bool:
        if preserve_uploaded_subtitle is not None and not self.uploaded_sidecars.owns(preserve_uploaded_subtitle):
            raise StreamError("Uploaded subtitle selection is no longer owned")
        remote_stopped = False
        state = self.state
        if state is not None and state.mode == "transcode":
            started = state.started_at
            duration_ms = max(0, int((time.time() - started) * 1000)) if started else 0
            _record_transcode_event("transcode_stop", "stopped", duration_ms=duration_ms)
        self._stop_sampler()
        # #5575: the receiver STOP must not wait behind slow local teardown (each
        # _terminate can wait 4 s). A load helper still running is ended first so
        # it cannot LOAD again after the STOP; encoder and server follow.
        _terminate(self.caster)
        remote_error: BaseException | None = None
        if send_stop:
            try:
                if state is not None and state.mode == "transcode":
                    # Never stop an unrelated replacement just because this
                    # encoder still has local resources. Legacy HLS state
                    # without an exact URL cannot establish ownership.
                    if state.device == device and state.stream_url:
                        remote_stopped = self.stop_owned_hls(device, state.stream_url)
                else:
                    remote_stopped, _message = castctl.stop(device)
                    remote_stopped = bool(remote_stopped)
            except Exception as exc:  # noqa: BLE001 - local teardown must finish; re-raised below
                remote_error = exc
        # #7496: a newer cast may have adopted this session's kept-alive server.
        # Only the session whose generation still owns the policy ends it.
        match = _GENERATION_PLAYLIST.fullmatch(getattr(self, "_playlist_name", HLS_NAME))
        owns_server = self._owns_shared_hls_cleanup(match)
        _terminate_all(self.ffmpeg, self.server if owns_server else None)
        if self._growing_input_path is not None:
            growing_http.release_for(self._growing_input_path)
            self._growing_input_path = None
        if self.state is not None:
            for pid, role, created in (
                *(((self.state.server_pid, "server", self.state.server_created_at),)
                  if owns_server else ()),
                (self.state.ffmpeg_pid, "encoder", self.state.ffmpeg_created_at),
                (self.state.caster_pid, "caster", self.state.caster_created_at),
            ):
                if type(created) in (int, float) and math.isfinite(created) and created > 0:
                    _terminate_pid(pid, role, created)
        # Process termination may have taken seconds. Re-read ownership rather
        # than reuse the earlier server verdict for shared filesystem cleanup.
        # A confirmed replacement already published its own session and subtitles.
        if not replaced:
            self._cleanup_stopped_hls(match)
        self.uploaded_sidecars.retain(preserve_uploaded_subtitle)
        self.state = None
        self.ffmpeg = None
        self.server = None
        self.caster = None
        if remote_error is not None:
            raise remote_error
        return remote_stopped

    def _start_server(self, bind_ip: str | None = None,
                      receiver_ip: str | None = None, token: str = "") -> None:
        """Start (or reuse) the HLS server, reachable only by the receiver.

        The server listens on loopback plus *bind_ip* (never 0.0.0.0) and
        rejects other clients per the access policy published here before
        any reuse, so a server kept alive for a previous receiver follows the
        new one. A kept server bound to a different interface, or one that
        predates this restriction, is replaced only if its PID is verified
        as our own server; otherwise the cast is refused.
        """
        # CATT/yt-dlp probes the advertised HLS URL from this host's LAN IP.
        # Authorise that exact interface as well as the known receiver; do
        # not narrow the existing private-LAN fallback for unknown receivers.
        policy = hls_server.make_policy(receiver_ip, token=token)
        if bind_ip and not policy.any_private:
            policy = hls_server.make_policy(receiver_ip, extra=(bind_ip,), token=token)
        hls_server.write_policy(ROOT, policy)
        ports = candidate_ports(self.port)
        scan_deadline = time.monotonic() + SERVER_SCAN_SECONDS
        # Pass 1: reuse (or verifiably replace) a SmoothCast server that is
        # already listening on any candidate port, so a kept-alive server on a
        # fallback port is never orphaned when the preferred port frees up.
        busy = []
        for port in ports:
            if time.monotonic() >= scan_deadline:
                raise errors.coded(StreamError(
                    "HLS server port scan exceeded its startup time budget"),
                    "network.port_in_use")
            if not _port_open(port):
                continue
            healthy, bound, pid = _server_probe(port, deadline=scan_deadline)
            if not healthy:
                busy.append(port)         # another program owns it: leave it alone
                continue
            if bound is not None and (bind_ip is None or bound == bind_ip):
                self.port = port
                return  # Verified compatible server left alive by keep-streaming.
            if pid is None or not _pid_is_ours(pid, "server"):
                # Another SmoothCast install or profile serves here and we
                # cannot prove ownership: never signal it, fall back instead.
                busy.append(port)
                continue
            self.port = port
            _terminate_pid(pid, "server")
            if _port_open(port):
                raise errors.coded(StreamError(f"Port {port} is still in use by the previous streaming server"), "network.port_in_use")
            break
        else:
            # Pass 2: the first port nobody is listening on.
            free = next((p for p in ports if p not in busy), None)
            if free is None:
                raise errors.coded(StreamError(
                    f"Port {ports[0]} is already occupied by an unrecognised server and no "
                    f"fallback port in {PORT}-{PORT + FALLBACK_PORTS - 1} is free"),
                    "network.port_in_use")
            self.port = free
        self.server = subprocess.Popen(
            frozen_runtime.server_command(pathlib.Path(_hls_server_script()))
            + ["--port", str(self.port)]
            + (["--bind", bind_ip] if bind_ip else []),
            env=process_identity.tagged_environment("server"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(50):
            if self.server.poll() is not None:
                raise StreamPreparationError(
                    "The SmoothCast streaming server exited during startup",
                    code="cast.stream_server_failed")
            if _server_healthy(self.port, ours=True):
                return
            time.sleep(0.1)
        _terminate(self.server)
        self.server = None
        raise StreamPreparationError(
            "The SmoothCast streaming server did not become ready",
            code="cast.stream_server_failed")

    def _stage_subs(
        self, subs_file: pathlib.Path | None, *, receiver: bool = False,
        offset: float = 0.0, speed: float = 1.0,
    ) -> pathlib.Path | None:
        """Stage owned caption bytes in the private cache, never user media.

        SRT is decoded and normalised to UTF-8 for both FFmpeg burn-in and
        Cast receiver subtitles; other formats retain their original bytes.
        A failed conversion never overwrites a previous valid staged file.
        """
        if subs_file is None:
            return None
        extension = subs_file.suffix.lower()
        if extension not in SUBTITLE_EXTS:
            raise StreamPreparationError(
                f"Unsupported subtitle file format: {extension or 'unknown'}",
                code="subtitle.format_unsupported")
        if receiver and extension != ".srt":
            raise StreamPreparationError(
                "Only SRT supports receiver subtitle normalisation",
                code="subtitle.format_unsupported")
        cache_privacy.ensure_private_directory(ROOT)
        staged = ROOT / ("receiver_subs.srt" if receiver else f"burned_subs{extension}")
        try:
            if extension == ".srt":
                subtitle_encoding.stage_srt(subs_file, staged)
                if receiver and (offset > 0 or speed != 1.0):
                    # #5560: assumes the receiver reads sidecar cues on the
                    # stream timeline (UNVERIFIED on a real device).
                    subtitle_encoding.shift_staged_srt(staged, offset, speed)
            else:
                subtitle_encoding.stage_raw(subs_file, staged)
        except subtitle_encoding.SubtitleEncodingError as exc:
            raise StreamError(str(exc)) from exc
        return staged

    def _hw_state_path(self) -> pathlib.Path:
        return ROOT / hw_encoder_state.STATE_NAME

    @staticmethod
    def _vaapi_port() -> hw_port.Vaapi:
        """VAAPI backend bound to the first real render node (#703)."""
        port = hw_port.Vaapi(nodes=lambda: render_nodes.render_nodes())
        port.available()
        return port

    def _vaapi_known_bad(self, port: hw_port.Vaapi | None = None) -> bool:
        """A fresh, matching record says VAAPI stalled here before (#236)."""
        port = port or self._vaapi_port()
        return hw_encoder_state.is_known_bad(
            self._hw_state_path(), hw_encoder_state.current_key(port.node or render_nodes.FALLBACK))

    def _select_hardware(self) -> hw_port.Selection:
        """Select the currently supported VAAPI backend through the encoder port."""
        return hw_port.select([self._vaapi_port()])

    def _hwaccel_args(self, software: bool, backend: hw_port.HardwareEncoder | None = None) -> list[str]:
        """Hardware decoder args — must come BEFORE -i (input options)."""
        if software:
            return []
        return (backend or self._vaapi_port()).input_args()

    def _codec_args(self, quality: str, software: bool,
                    encoder: str = "h264_vaapi") -> list[str]:
        """Output video codec args — must come AFTER -i (output options)."""
        qp = QUALITY_QP.get(quality, 24)
        if software:
            # 8-bit 4:2:0 H.264/AAC is decodable by older Google Cast models.
            # Explicitly constrain output: a 10-bit HEVC/AV1 MKV must not
            # accidentally produce unsupported H.264 10-bit or 4:4:4 video.
            return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(qp + 1),
                    "-pix_fmt", "yuv420p", "-profile:v", "high", "-level:v", "4.1"]
        return [
            "-c:v", encoder, "-profile:v", "high", "-level:v", "4.1",
            "-qp", str(qp), "-g", "96",
        ]

    @staticmethod
    def _filter_path(path: pathlib.Path) -> str:
        """Escape a filename through FFmpeg filtergraph and option parsing.

        FFmpeg parses the filter graph and then the subtitle filter options,
        so ':' and apostrophes require additional quoting layers. Never pass
        untrusted filenames as interpolated shell command strings.
        """
        return (path.as_posix().replace("\\", "\\\\")
                .replace(":", "\\\\:").replace("'", "\\\\\\'")
                .replace(",", "\\,").replace(";", "\\;")
                .replace("[", "\\[").replace("]", "\\]"))

    def _filter_args(self, burn_subs: bool, staged: pathlib.Path | None, software: bool, speed: float, rotation: int = 0, *, aspect_mode: str = "original", embedded_subtitle_index: int | None = None, embedded_source: pathlib.Path | None = None, embedded_bitmap: bool = False, video_stream_index: int = 0, video_size: tuple[int, int] | None = None, subtitle_offset: float = 0.0, subtitle_delay_ms: int = 0, video_plan: video_policy.Plan | None = None, subtitle_force_style: str = "", fonts_dir: pathlib.Path | None = None, hdr_filter: str | None = None, quality: str = "balanced", source_fps: float = 0.0, picture_config: dict | None = None, picture_enhancement_filters: tuple[str, ...] = (), ten_bit: bool = False) -> list[str]:
        chain: list[str] = []
        # H.264 High@4.1 is the conservative 1080p30 Cast baseline. Scale
        # alone does not make 1080p60/4K60 compatible with older receivers.
        # Adjust for the user's playback speed; leave 24/25/30fps unchanged.
        fps_cap = (math.isfinite(source_fps) and source_fps > 0
                   and source_fps * speed > 30.0)
        aspect_filters = aspect_override.filters(aspect_mode)
        # Optional auto deinterlace/crop (#54) run first, so captions are drawn on
        # the picture that is actually sent and every later size check sees it.
        plan_filters = video_plan.filters() if video_plan is not None else []
        if hdr_filter:
            # Tone-map the source before drawing any SDR caption overlays.
            plan_filters.append(hdr_filter)
        # Colour adjustments affect source pixels, not overlaid subtitle glyphs.
        # Include them in the hardware fallback decision below.
        plan_filters.extend(picture_adjustments.filters(picture_config))
        plan_filters.extend(picture_adjustment for picture_adjustment in picture_enhancement_filters)
        if plan_filters and video_size and video_plan is not None:
            video_size = video_plan.output_size(*video_size)
        chain.extend(plan_filters)
        if embedded_bitmap and embedded_subtitle_index is not None:
            # FFmpeg exposes bitmap subtitle rectangles as a temporary video
            # input to filter_complex. Keep this path on software frames; the
            # subtitle stream already carries its palette, geometry and timing.
            post_overlay = list(chain[len(plan_filters):])
            if speed != 1.0:
                post_overlay.append(f"setpts=PTS/{speed:g}")
            if fps_cap:
                post_overlay.append("fps=fps=30")
            post_overlay.extend(rotation_filters(rotation))
            post_overlay.extend(aspect_filters)
            if video_size and not aspect_filters:
                out_w, out_h = _rotated_dimensions(*video_size, rotation)
                if quality == "saver" and software and (out_w > 1280 or out_h > 720):
                    post_overlay.append(
                        "scale=w=1280:h=720:force_original_aspect_ratio=decrease:"
                        "force_divisible_by=2"
                    )
                elif out_w > 1920 or out_h > 1080:
                    post_overlay.append(
                        "scale=w=1920:h=1080:force_original_aspect_ratio=decrease:"
                        "force_divisible_by=2"
                    )
                elif out_w % 2 or out_h % 2:
                    post_overlay.append("scale=w=trunc(iw/2)*2:h=trunc(ih/2)*2")
            video = f"[0:{video_stream_index}]"
            graph = ""
            if plan_filters:
                graph += f"{video}{','.join(plan_filters)}[picture];"
                video = "[picture]"
            delay = subtitle_delay.normalize(subtitle_delay_ms) / 1000
            graph += (f"[0:s:{embedded_subtitle_index}]setpts=PTS{delay:+g}/TB[bitmap];"
                      f"{video}[bitmap]overlay=eof_action=pass:repeatlast=0")
            if post_overlay:
                graph += f",{','.join(post_overlay)}"
            graph += "[v]"
            return ["-filter_complex", graph]
        sub_filter: str | None = None
        if embedded_subtitle_index is not None and embedded_source is not None:
            fonts = f":fontsdir='{self._filter_path(fonts_dir)}'" if fonts_dir else ""
            sub_filter = (f"subtitles=filename={self._filter_path(embedded_source)}"
                          f":si={embedded_subtitle_index}{fonts}{subtitle_force_style}")
        elif burn_subs and staged is not None:
            sub_filter = f"subtitles=filename={staged.name}{subtitle_force_style}"
        if sub_filter is not None:
            # libass sees encode-relative timestamps: re-add the -ss start and
            # apply the user delay, then restore the stream's own timeline.
            shift = subtitle_delay.filter_shift(subtitle_offset, subtitle_delay_ms)
            chain.extend([shift[0], sub_filter, shift[1]] if shift else [sub_filter])
        if speed != 1.0:
            chain.append(f"setpts=PTS/{speed:g}")
        if fps_cap:
            chain.append("fps=fps=30")
        chain.extend(rotation_filters(rotation))
        chain.extend(aspect_filters)
        # Scale the *transposed* picture. A 1920x1080 source rotated 90°
        # becomes 1080x1920; looking at input bounds alone missed this.
        # Both x264/yuv420p and h264_vaapi need even output dimensions.
        if video_size and ((quality == "saver" and software)
                           or (not aspect_filters and (software or rotation in (90, 270, 180)))):
            out_w, out_h = _rotated_dimensions(*video_size, rotation)
            if quality == "saver" and software and (out_w > 1280 or out_h > 720):
                chain.append(
                    "scale=w=1280:h=720:force_original_aspect_ratio=decrease:"
                    "force_divisible_by=2"
                )
            elif out_w > 1920 or out_h > 1080:
                chain.append(
                    "scale=w=1920:h=1080:force_original_aspect_ratio=decrease:"
                    "force_divisible_by=2"
                )
            elif out_w % 2 or out_h % 2:
                chain.append("scale=w=trunc(iw/2)*2:h=trunc(ih/2)*2")
        # VAAPI keeps frames on GPU unless burning subtitles, so a rotation
        # filter (which runs in software) forces a download/upload round trip.
        need_subtitle_filter = ((burn_subs and staged is not None)
                                or embedded_subtitle_index is not None)
        force_software = not software and (
            ten_bit or rotation != 0 or bool(plan_filters) or bool(aspect_filters))
        if (not software and need_subtitle_filter) or force_software:
            # p010 surfaces must be converted before h264_vaapi sees them.
            head = "hwdownload,format=p010le,format=nv12" if ten_bit else "hwdownload,format=nv12"
            return ["-vf", ",".join([head, *chain, "hwupload"])]
        if chain:
            return ["-vf", ",".join(chain)]
        return []

    def _receiver_load_argv(self, args: list[str]) -> list[str]:
        """A guarded LOAD has its own route; never downgrade to the global helper."""
        builder = getattr(self, "_receiver_load_command", None)
        return builder(args) if builder is not None else castctl.catt_command(args)

    def start_transcode(
        self,
        media: MediaInfo,
        offset: float,
        *,
        device: str,
        quality: str,
        audio_profile: str,
        subs_file: pathlib.Path | None,
        burn_subs: bool,
        title: str,
        audio_gain_db: float = 0.0,
        audio_loudness: str = loudness.DEFAULT,
        device_ip: str | None = None,
        speed: float = 1.0,
        rotation: int = 0,
        aspect_mode: str = "original",
        embedded_subtitle_index: int | None = None,
        audio_track_index: int = -1,
        subtitle_delay_ms: int = 0,
        subtitle_preset: str = subtitle_style.DEFAULT,
        audio_delay_ms: int = 0,
        music_autogain: bool = False,
        picture_config: dict | None = None,
        picture_enhancement_filters: tuple[str, ...] = (),
        master_strip: settings.AudioSettings | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        self.cancelled_load_stopped = False
        allowed_picture_filters = set(picture_adjustments._ENHANCEMENT_FILTERS.values())
        if (type(picture_enhancement_filters) is not tuple
                or len(picture_enhancement_filters) > len(allowed_picture_filters)
                or any(type(item) is not str or item not in allowed_picture_filters
                       for item in picture_enhancement_filters)):
            raise StreamPreparationError("The selected picture enhancement plan is invalid",
                                         code="ffmpeg.enhancement_unavailable")
        strip = master_strip or settings.AudioSettings()
        master_filters = eq_filters(strip) + master_strip_filters(strip)  # EQ before the strip limiter
        if not device.strip():
            raise StreamError(castctl.NO_DEVICE_MESSAGE)
        if cancel is not None and cancel.is_set():
            raise StreamError("Cast cancelled before encoder preparation")
        # Browser-backed sources have no readable local path. Reject operations
        # that need a completed file before touching the existing stream.
        browser_input = None
        mesh_input = _is_mesh_source(media.browser_source)
        if media.browser_source is not None:
            if (subs_file is not None or burn_subs or embedded_subtitle_index is not None
                    or music_autogain or (not mesh_input and (AUDIO_FILTERS.get(audio_profile) or master_filters))
                    or picture_enhancement_filters
                    or any(video_policy.load_flags())):
                raise StreamPreparationError(
                    "These playback settings require a completed upload", code="media.probe_failed")
            browser_input = _browser_encoder_input(media)
        # Fail before touching existing streaming resources or launching FFmpeg.
        ffmpeg_version = require_compatible_ffmpeg()
        try:
            hdr_tonemap.require_available(media)
        except hdr_tonemap.TonemapUnavailable as exc:
            raise errors.coded(StreamError(str(exc)), exc.code) from exc
        subtitle_delay_ms = subtitle_delay.normalize(subtitle_delay_ms)
        audio_delay_ms = audio_delay.normalize(audio_delay_ms)
        # Detect an unusable source address before spawning encoder/server jobs.
        local_ip = host_ip(device_ip)
        speed = _finite_speed(speed)
        offset = _finite_offset(offset, media.duration)
        rotation = normalize_rotation(rotation)
        aspect_mode = aspect_override.normalize(aspect_mode)
        cache_privacy.ensure_private_directory(ROOT)
        # File names, not just query parameters, identify each encoder
        # generation: stale TV requests cannot read the replacement film.
        generation = secrets.token_hex(16)
        (self._playlist_name, self._segment_pattern, self._init_name,
         hls_output_args) = _hls_output(generation)
        # The sampler can briefly hold a read handle. Truncating in place avoids
        # Windows' delete-sharing failure when a seek starts a replacement encoder.
        _reset_progress_file(PROGRESS_FILE)
        for segment in ROOT.glob(SEGMENT_GLOB):
            segment.unlink(missing_ok=True)
        for segment in ROOT.glob("segment-*.m4s"):
            if re.fullmatch(r"segment-[0-9a-f]{32}-[0-9]+\.m4s", segment.name):
                segment.unlink(missing_ok=True)
        for init in ROOT.glob("init-*.mp4"):
            if re.fullmatch(r"init-[0-9a-f]{32}\.mp4", init.name):
                init.unlink(missing_ok=True)
        # Remove only generated HLS playlists, not arbitrary cache content.
        for playlist in ROOT.glob("movie-*.m3u8"):
            if _GENERATION_PLAYLIST.fullmatch(playlist.name):
                playlist.unlink(missing_ok=True)
        (ROOT / HLS_NAME).unlink(missing_ok=True)
        audio_only = media.is_audio_only
        if audio_only and (subs_file is not None or embedded_subtitle_index is not None):
            raise StreamPreparationError(
                "Audio-only media does not support subtitles", code="subtitle.audio_only")
        # Embedded text subtitles must be drawn by libass; the receiver
        # cannot decode Matroska subtitle tracks from a transcoded HLS stream.
        embedded_codec = ""
        bitmap_track = None
        if embedded_subtitle_index is not None:
            track = next((t for t in media.subtitle_tracks
                          if t.index == embedded_subtitle_index), None)
            if track is None or not track.is_supported:
                raise StreamPreparationError("Selected embedded subtitle track is unavailable or unsupported", code="subtitle.unavailable")
            bitmap_track = track if track.is_bitmap else None
            embedded_codec = track.codec if track.is_text else ""
            burn_subs = True
        # Explicit selections must fail before starting a new encoder. Keep
        # the optional audio map for silent videos with no audio streams.
        audio_track = preferred_audio_track(media, audio_track_index)
        if audio_track_index >= 0 and audio_track is None:
            raise StreamError(f"Audio track {audio_track_index + 1} is unavailable in this file")
        audio_map = f"0:a:{audio_track.index}" if audio_track is not None else "0:a:0?"
        staged = self._stage_subs(subs_file) if burn_subs and subs_file is not None else None
        receiver_subs = (
            self._stage_subs(subs_file, receiver=True, offset=offset, speed=speed)
            if not burn_subs and subs_file is not None and subs_file.suffix.lower() == ".srt"
            else subs_file
        )
        # The baseline Google Cast H.264 profile is capped at 1080p30; large
        # frames and high bit-depth/4:4:4 sources require a software downscale.
        video_plan = None
        if audio_only:
            # Audio-only HLS has no synthetic video stream and never invokes
            # VAAPI or the video policy planner.
            software = True
        else:
            video_plan = (video_policy.EMPTY_PLAN if browser_input is not None else
                          video_policy.make_plan(
                              str(media.path), media.duration, media.width, media.height,
                              video_stream=media.video_stream_index))
            out_w, out_h = _rotated_dimensions(*video_plan.output_size(media.width, media.height), rotation)
            if (out_w > 1920 or out_h > 1080 or hdr_tonemap.filter_for(media)
                    or (media.pix_fmt and media.pix_fmt not in VAAPI_PIX_FMTS)):
                self.used_software_fallback = True
        if bitmap_track is not None or picture_adjustments.active(picture_config) or picture_enhancement_filters:
            self.used_software_fallback = True
        hardware = None
        fallback_reason = ""
        if not audio_only and not self.used_software_fallback:
            selection = self._select_hardware()
            hardware = selection.chosen
            if hardware is None:
                self.used_software_fallback = True
                fallback_reason = selection.reason
            elif isinstance(hardware, hw_port.Vaapi) and self._vaapi_known_bad(hardware):
                # Skip a hardware start that already stalled on this exact setup.
                self.used_software_fallback = True
                hardware = None
                fallback_reason = "software encode (vaapi: previously stalled on this setup)"
        software = True if audio_only else self.used_software_fallback
        # Opt-in (SMOOTHCAST_HLS_COPY=1) until qualified on real receivers (#2363): carry plain
        # H.264 unchanged instead of re-encoding it.
        copy_video = (
            not audio_only and os.environ.get("SMOOTHCAST_HLS_COPY") == "1"
            and browser_input is None and not burn_subs and not _may_still_be_arriving(media.path)
            and (video_plan is None or video_plan.empty)
            and not picture_enhancement_filters
            and not hls_copy_plan.video_copy_reason(
                media, speed=speed, rotation=rotation, offset_seconds=offset,
                picture_adjusted=(picture_adjustments.active(picture_config)
                                  or bool(picture_enhancement_filters)),
                hdr=bool(hdr_tonemap.filter_for(media)), aspect_changed=aspect_mode != "original"))
        self.video_copied = copy_video
        args = [
            media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "warning",
            "-progress", str(PROGRESS_FILE), "-nostats",
            # Read source samples at the requested playback rate: a 2×
            # setpts/atempo stream needs 2× input, otherwise the TV starves.
            "-ss", str(max(0.0, offset)), "-readrate", f"{speed:g}",
        ]
        if browser_input is None and not _may_still_be_arriving(media.path):
            # The first two segments no longer take 8 s of wall clock.
            args += ffmpeg_compat.initial_burst_args()
        if not audio_only and not copy_video:
            args += self._hwaccel_args(software, hardware)
        if browser_input is not None:
            args += browser_input
        else:
            input_path = growing_http.input_for(media.path)
            if input_path != str(media.path):
                self._growing_input_path = media.path
            args += ["-i", input_path]
        if audio_only:
            args += ["-vn"]
        elif bitmap_track is None:
            args += ["-map", f"0:{media.video_stream_index}"]
        args += ["-map", audio_map]
        if copy_video:
            args += hls_copy_plan.video_copy_args()
        elif not audio_only:
            args += self._codec_args(quality, software,
                                     hardware.encoder() if hardware is not None else "h264_vaapi")
        # Extract Matroska font attachments so embedded ASS/SSA styles keep
        # their intended typeface. Bitmap tracks are burned from their own
        # images and plain-text tracks carry no font references, so neither
        # needs the extraction. Replacing the previous session's directory
        # first keeps a failed restart from leaking its fonts.
        font_attachments.cleanup_fonts(self._fonts_dir)
        self._fonts_dir = None
        if bitmap_track is None and embedded_codec.lower() in {"ass", "ssa"}:
            self._fonts_dir = font_attachments.prepare_fonts(media.path, ROOT, generation)
        filter_args = [] if audio_only or copy_video else self._filter_args(
            burn_subs, staged, software, speed, rotation, aspect_mode=aspect_mode,
            embedded_subtitle_index=embedded_subtitle_index,
            embedded_source=media.path if embedded_subtitle_index is not None else None,
            embedded_bitmap=bitmap_track is not None,
            video_stream_index=media.video_stream_index,
            video_size=(media.width, media.height),
            source_fps=media.fps,
            ten_bit=media.pix_fmt in VAAPI_TEN_BIT,
            quality=quality,
            subtitle_offset=max(0.0, offset),
            subtitle_delay_ms=subtitle_delay_ms,
            video_plan=video_plan,
            hdr_filter=hdr_tonemap.filter_for(media),
            picture_config=picture_config,
            picture_enhancement_filters=picture_enhancement_filters,
            subtitle_force_style=subtitle_style.force_style(
                subtitle_preset, codec=embedded_codec, path=staged) or "",
            fonts_dir=self._fonts_dir,
        )
        args += filter_args
        if filter_args[:1] == ["-filter_complex"]:
            args += ["-map", "[v]"]
        downmix = (audio_downmix.downmix_filter(audio_track.channels, audio_track.layout, audio_profile)
                   if audio_track is not None else None)
        compressor = dialogue_preset(strip)
        profile_filters = audio_filters(audio_profile, compressor=compressor)
        music_autogain_active = (
            bool(music_autogain) and media.is_audio_only
            and loudness.normalize(audio_loudness) == loudness.DEFAULT
        )
        music_analysis = (loudness.get_cached(
            media.path, audio_track.index if audio_track is not None else 0,
            audio_profile, downmix=downmix, pre_filters=tuple(profile_filters),
        ) if music_autogain_active else None)
        if profile_filters and not music_autogain_active:
            # Auto-trim the selected soundtrack so the compressor always
            # engages, then apply the user's manual gain on top.  Store the
            # total so the monitor and resume paths use the exact same chain.
            # Cold mesh playback keeps the streaming filters and user gain.
            # Never run a separate path-based analysis against an unverified copy.
            trim = _source_auto_trim_gain(
                media, audio_profile, audio_track.index if audio_track is not None else 0, downmix)
            effective_gain = trim + audio_gain_db
        else:
            effective_gain = 0.0
        if music_autogain_active:
            filters = list(profile_filters)
            filters.append(loudness.music_filter(music_analysis))
        else:
            filters = audio_filters(audio_profile, effective_gain, audio_loudness, compressor)
        if downmix:
            filters = [downmix] + filters  # matrix first, then gain/compressor
        if audio_track is not None:
            filters += master_filters  # master shaping after programme processing
        if speed != 1.0:
            # Change the playback/transcode rate: video timestamps are scaled
            # and audio is resampled with atempo so A/V stay in sync.
            filters += atempo_filters(speed)
        # Each limiter introduces lookahead. Compensate at the real encoder boundary
        # using the verified executable version; keep FFmpeg 5.0 graphs compatible.
        filters = ffmpeg_compat.compensate_limiter_latency(filters, ffmpeg_version)
        self.audio_chain = filters
        # Lip-sync delay last, after atempo, so it is measured in output time (#113).
        filters = filters + audio_delay.filters(audio_delay_ms)
        if filters:
            if audio_track is not None:
                filters = _rate_safe(filters, audio_track.sample_rate)
            args += ["-af", ",".join(filters)]
        if not audio_only and not copy_video and media.fps > 30.01:
            args += ["-r", "30"]
        if not audio_only and not copy_video:
            # The HLS muxer cuts on keyframes. Without this, a long encoder
            # GOP can delay the first playable segments well past hls_time.
            args += ["-force_key_frames", f"expr:gte(t,n_forced*{HLS_SEGMENT_SECONDS})"]
        args += [
            "-c:a", "aac", "-b:a", "192k", "-ac", "2",
            "-f", "hls", "-hls_time", str(HLS_SEGMENT_SECONDS),
            "-hls_list_size", str(HLS_PLAYLIST_SEGMENTS),
            "-hls_flags", "delete_segments+independent_segments",
        ]
        args += hls_output_args
        if cancel is not None and cancel.is_set():
            raise StreamError("Cast cancelled before encoder startup")
        self._hardware_fallback_reason = fallback_reason
        plan_reason = self._begin_attempt(args, software)
        with open(FFMPEG_LOG, "w") as log:
            # This encoder feeds the TV in real time; below 1x the receiver
            # buffers, so it keeps normal priority. At nice 10 a busy host
            # starved it to 0.5x (#686). Background conversions (DLNA,
            # previews) keep the #247 lower priority.
            low_priority = False
            self.ffmpeg = subprocess.Popen(
                args, cwd=str(ROOT),
                env=process_identity.tagged_environment("encoder"),
                stdout=subprocess.DEVNULL, stderr=log,
                start_new_session=True,
                **process_priority.launch_kwargs(low_priority),
            )
            process_priority.lower(self.ffmpeg, low_priority)
        self._phase("encoder_spawned")
        try:
            self._start_server(local_ip, device_ip, token=generation)
            self._phase("server_ready")
        except Exception as exc:  # noqa: BLE001 - record the attempt outcome, then re-raise
            self._end_attempt("failed", f"stream server did not start: {exc}")
            _terminate(self.ffmpeg)
            self.ffmpeg = None
            raise
        self._start_sampler()
        # Hardware FFmpeg can stall without exiting; a live PID isn't proof
        # that its VAAPI encoder is producing media. Retry once on software
        # after a bounded startup window, terminating the old encoder first.
        timeout = 15 if not software else 30
        if burn_subs or embedded_subtitle_index is not None:
            # libass must scan the whole source for fonts and cues before the
            # first frame; a large or cold MKV can exceed the plain window while
            # ffmpeg is healthy and silent (empty log).
            timeout *= 3
        segments_ready = self._wait_for_segments(
            timeout, **({"cancel": cancel} if cancel is not None else {}))
        if segments_ready:
            self._phase("segments_ready")
        if cancel is not None and cancel.is_set():
            self._end_attempt("cancelled", "Superseded while preparing media segments")
            _terminate(self.ffmpeg)
            self.ffmpeg = None
            raise StreamError("Cast cancelled while preparing media segments")
        if not segments_ready:
            tail = self.log_tail()
            self._end_attempt("stalled-retry-software" if not software else "failed",
                              f"no media segments within {timeout}s ({plan_reason})")
            if not software:
                _terminate(self.ffmpeg)
                self.ffmpeg = None
                self.used_software_fallback = True
                # Persist only if the software retry then succeeds: a broken
                # source must not get hardware encoding disabled. A network-backed
                # input (arriving upload, browser ranges) may simply have starved
                # the encoder, which says nothing about the GPU (#2347).
                self._vaapi_stalled = (browser_input is None
                                       and self._growing_input_path is None)
                self.start_transcode(
                    media, offset, device=device, quality=quality,
                    audio_profile=audio_profile, subs_file=subs_file,
                    burn_subs=burn_subs, title=title,
                    audio_gain_db=audio_gain_db,
                    audio_loudness=audio_loudness, device_ip=device_ip,
                    speed=speed, rotation=rotation,
                    aspect_mode=aspect_mode,
                    embedded_subtitle_index=embedded_subtitle_index,
                    audio_track_index=audio_track_index,
                    subtitle_delay_ms=subtitle_delay_ms,
                    audio_delay_ms=audio_delay_ms,
                    music_autogain=music_autogain,
                    master_strip=master_strip,
                    picture_enhancement_filters=picture_enhancement_filters,
                    cancel=cancel,
                )
                return
            raise errors.coded(StreamError(
                "the encoder failed to produce a stream within "
                f"{timeout}s ({plan_reason})" + (f" — {tail}" if tail else " — ffmpeg was silent (large source or subtitle burn-in?)")
            ), "ffmpeg.encoder_stalled")
        if self._vaapi_stalled:
            self._vaapi_stalled = False
            hw_encoder_state.record_failure(
                self._hw_state_path(), hw_encoder_state.current_key(self._vaapi_port().node or render_nodes.FALLBACK))
        url = f"http://{local_ip}:{self.port}/{self._playlist_name}"
        cast_args = ["-d", device, "cast", "--stream-type", "live", "-l", title, url]
        if not burn_subs and receiver_subs is not None and receiver_subs.suffix.lower() in CAST_SUBTITLE_EXTS:
            cast_args += ["-s", str(receiver_subs)]
        else:
            cast_args += ["--no-subs"]
        try:
            if cancel is not None and cancel.is_set():
                raise StreamError("Cast cancelled before receiver load")
            castctl.reset_status_route(device)
            if cancel is not None and cancel.is_set():
                raise StreamError("Cast cancelled before receiver load")
            if self.on_receiver_load is not None and not self.on_receiver_load(url):
                raise StreamError("Cast generation superseded before receiver load")
            argv = self._receiver_load_argv(cast_args)
            if cancel is not None and cancel.is_set():
                raise StreamError("Cast cancelled before receiver dispatch")
            self.caster = subprocess.Popen(
                argv,
                env=process_identity.tagged_environment("caster"),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                start_new_session=True, text=True,
            )
            self._phase("receiver_load_sent")
            self.receiver_ready_info = self._await_receiver(
                device,
                lambda info: playback_state.hls_start_confirmed(info, url, title),
                own_url=url, cancel=cancel,
            )
            if cancel is not None and cancel.is_set():
                raise StreamError("Cast cancelled while waiting for receiver readiness")
            self._phase("receiver_playing")
        except Exception as exc:  # noqa: BLE001 - record the attempt outcome, then re-raise
            self._end_attempt("failed", f"receiver did not accept the stream: {exc}")
            if self.caster is not None:
                _terminate(self.caster)
                self.caster = None
                if cancel is not None and cancel.is_set():
                    self.cancelled_load_stopped = self.stop_owned_hls(device, url, settle=True)
                else:
                    self.stop_owned_hls(device, url)
            raise
        self.state = SessionState(
            file=str(media.path), mode="transcode", offset=max(0.0, offset),
            duration=media.duration, device=device, title=title, quality=quality,
            audio=audio_profile, audio_gain_db=effective_gain,
            audio_loudness=loudness.normalize(audio_loudness),
            music_autogain=music_autogain_active,
            music_autogain_measured=music_analysis is not None,
            strip_mode=strip.strip_mode, strip_bass=strip.strip_bass,
            strip_mid=strip.strip_mid, strip_top=strip.strip_top, strip_trim=strip.strip_trim,
            **_audio_snapshot(strip),
            audio_track_index=audio_track_index,
            subs=str(subs_file or ""), burn_subs=burn_subs,
            embedded_subtitle_index=(embedded_subtitle_index if embedded_subtitle_index is not None else -1),
            speed=speed,
            rotation=rotation,
            aspect_mode=aspect_mode,
            subtitle_delay_ms=subtitle_delay_ms,
            audio_delay_ms=audio_delay_ms,
            started_at=time.time(),
            ffmpeg_pid=getattr(self.ffmpeg, "pid", 0),
            server_pid=getattr(self.server, "pid", 0) if self.server else 0,
            caster_pid=getattr(self.caster, "pid", 0) if self.caster else 0,
            ffmpeg_created_at=process_identity.start_time(getattr(self.ffmpeg, "pid", 0)),
            server_created_at=process_identity.start_time(getattr(self.server, "pid", 0)),
            caster_created_at=process_identity.start_time(getattr(self.caster, "pid", 0)),
            stream_url=url,
        )
        _save_session(self.state)
        self._confirmed_encoder = self.ffmpeg  # its exit is now news (#8904)
        self._end_attempt("started", plan_reason)

    def _wait_for_segments(self, timeout: float, *, max_wait: float = 120.0,
                           cancel: threading.Event | None = None) -> bool:
        # A busy CPU or subtitle burn-in can make a healthy encoder slower than
        # the initial window. While FFmpeg visibly advances, extend the wait
        # (bounded); a stalled encoder writes no progress and still times out.
        start = time.monotonic()
        deadline = start + timeout
        hard_cap = start + max(timeout, max_wait)
        last_progress: tuple[float, int | None] | None = None
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                return False
            current = self._read_progress()
            marker = (current.out_time, current.frame)
            if marker is not None and marker != (0.0, None):
                if last_progress is not None and marker != last_progress:
                    deadline = max(deadline, min(hard_cap, time.monotonic() + 10.0))
                last_progress = marker
            playlist = ROOT / getattr(self, "_playlist_name", HLS_NAME)
            if self._first_segments_ready(playlist):
                return True
            if self.ffmpeg is not None and self.ffmpeg.poll() is not None:
                # A two-second clip, or a seek into a film's final seconds, can
                # finalise with a single complete segment and then exit. Accept
                # that, but only for a successful encode whose finalised
                # playlist references segments that actually exist.
                return self.ffmpeg.returncode == 0 and self._playlist_is_complete(playlist)
            if cancel is None:
                time.sleep(SEGMENT_POLL_SECONDS)
            elif cancel.wait(SEGMENT_POLL_SECONDS):
                return False
        return False

    def _await_receiver(
        self, device: str, matches: Callable[[dict | None], bool], *,
        timeout: float = 40.0, interval: float = 0.25,
        reject_repeated_idle: bool = False,
        own_load: Callable[[dict], bool] | None = None,
        own_url: str = "",
        cancel: threading.Event | None = None,
    ) -> dict:
        """Confirm the receiver plays our media before a cast is treated as started.

        A fixed sleep cannot tell a successful cast from one that fails a moment
        later. Observe receiver status until it reports our content or times
        out. A catt process that exits non-zero fails immediately.
        """
        # The isolated fake-receiver suite may shorten a known-refusal case;
        # production keeps the full connection and discovery window.
        if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
            try:
                test_timeout = float(os.environ.get("SMOOTHCAST_TEST_RECEIVER_CONFIRM_TIMEOUT", ""))
            except ValueError:
                test_timeout = timeout
            if math.isfinite(test_timeout) and 0 < test_timeout < timeout:
                timeout = test_timeout
        # catt itself allows up to 30 seconds for connection, plus discovery.
        # A 10-second confirmation deadline could kill a still-connecting load.
        deadline = time.monotonic() + timeout
        if not castctl.supports_push_status():
            return self._confirm_receiver(
                device, matches, deadline, interval, None,
                reject_repeated_idle=reject_repeated_idle,
                own_load=own_load, own_url=own_url, cancel=cancel,
            )
        updates = _ReceiverUpdates(matches)
        watch = castctl.CastStatusWatch(updates.publish)
        try:
            try:
                subscribed = watch.select(device, True)
            except (castctl.CastError, OSError, ValueError):
                subscribed = False
            return self._confirm_receiver(device, matches, deadline, interval,
                                   updates if subscribed else None,
                                   reject_repeated_idle=reject_repeated_idle,
                                   own_load=own_load, own_url=own_url, cancel=cancel)
        finally:
            watch.close()

    def _confirm_receiver(
        self, device: str, matches: Callable[[dict | None], bool],
        deadline: float, interval: float, updates: _ReceiverUpdates | None, *,
        reject_repeated_idle: bool = False,
        own_load: Callable[[dict], bool] | None = None,
        own_url: str = "",
        cancel: threading.Event | None = None,
    ) -> dict:
        observed = False
        known_state = False
        last_status = {}
        unknown_since: float | None = None
        route_reset = False
        idle_count = 0
        load_seen = False  # an IDLE before our LOAD lands is the previous item, not a refusal
        helper = getattr(self, "_helper_output", None)
        if helper is not None and helper.caster is not self.caster:
            helper = None  # an earlier helper's LOAD says nothing about this one
        quiet_since: float | None = None
        output_count = 0
        while True:
            if cancel is not None and cancel.is_set():
                raise StreamError("Cast cancelled while waiting for receiver readiness")
            if self.caster is not None and self.caster.poll() not in (None, 0):
                raise StreamPreparationError(
                    "Cast helper failed to start playback. Check the receiver connection.",
                    detail=self._caster_output("casting failed"), code="cast.command_failed")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # Read before this poll's status, so that status postdates the exit.
            load_seen = load_seen or (self.caster is not None and self.caster.poll() == 0)
            if helper is not None:
                helper.poll()
            load_sent = helper is not None and helper.load_sent
            info = updates.take() if updates is not None else None
            if info is None:
                try:
                    info = castctl.info(device, timeout=min(8.0, remaining))
                except (OSError, ValueError, TypeError):
                    pass
                if updates is not None:
                    newer = updates.take()
                    if newer is not None:
                        info = newer
            if cancel is not None and cancel.is_set():
                raise StreamError("Cast cancelled while waiting for receiver readiness")
            if isinstance(info, dict) and info:
                observed = True
                last_status = info
                known_state |= castctl.player_state(info) not in {"UNKNOWN", "OFFLINE"}
            if matches(info):
                return dict(info or {})
            state = castctl.player_state(info)
            # Only an error naming this generation's URL is authoritative (#4858).
            if (own_url and state == "IDLE" and info.get("content_id") == own_url
                    and str(info.get("idle_reason") or "").upper() == "ERROR"):
                raise StreamPreparationError(
                    "The receiver refused to load this media.",
                    detail=self._caster_output("receiver reported a load error"),
                    code="cast.command_failed")
            load_seen = load_seen or (
                state == "BUFFERING" and (own_load is None or own_load(info or {})))
            idle_count = idle_count + 1 if state == "IDLE" and load_seen else 0
            # A refusal that never buffers: only IDLE since the LOAD, and a helper
            # with nothing new to say (its HTTP log shows a TV still fetching).
            if helper is None or not load_sent or state != "IDLE":
                quiet_since = None
            elif quiet_since is None or helper.count != output_count:
                quiet_since, output_count = time.monotonic(), helper.count
            if reject_repeated_idle and (idle_count >= 3 or (
                    quiet_since is not None
                    and time.monotonic() - quiet_since >= DIRECT_IDLE_QUIET_SECONDS)):
                raise DirectPlaybackRejected()
            # An explicit UNKNOWN playback state can indicate a stale route.
            # App metadata alone is normal while the receiver loads media.
            if not known_state and not route_reset:
                if isinstance(info, dict) and info.get("player_state") == "UNKNOWN":
                    now = time.monotonic()
                    unknown_since = now if unknown_since is None else unknown_since
                    if now - unknown_since >= 4.0 and now < deadline:
                        route_reset = True
                        try:
                            castctl.reset_status_route(device)
                        except Exception as exc:  # noqa: BLE001 - best-effort recovery only
                            castctl.log_backend_failure(f"status route reset failed: {exc}")
                else:
                    unknown_since = None
            remaining = min(interval, deadline - time.monotonic())
            if remaining > 0:
                if updates is None:
                    time.sleep(remaining)
                else:
                    updates.wait(remaining)
        if not observed:
            raise StreamPreparationError(
                "Receiver did not return status. Check its power, network and Cast connection.",
                detail=castctl.last_info_failure(device) or None,
                code="cast.receiver_offline")
        if not known_state:
            raise StreamPreparationError(
                "Receiver responded but did not report playback state. Check the TV's Cast app.",
                detail=f"Receiver app={last_status.get('app_id')!r}, "
                       f"state={castctl.player_state(last_status)}, "
                       f"media_present={bool(last_status.get('content_id'))}; "
                       f"{self._caster_output('helper still running or no output')}",
                code="cast.status_unavailable")
        raise StreamPreparationError(
            "Receiver is reachable but did not confirm playback of this media. Check the TV.",
            detail=self._caster_output("playback not confirmed"), code="cast.playback_unconfirmed")

    def _caster_output(self, fallback: str) -> str:
        """Best-effort catt output for an error; never block on a live catt."""
        output = ""
        try:
            if (self.caster is not None and self.caster.stdout is not None
                    and self.caster.poll() is not None):
                helper = getattr(self, "_helper_output", None)
                output = (helper.text()
                          if helper is not None and helper.readable and helper.caster is self.caster
                          else self.caster.stdout.read())
        except Exception:  # noqa: BLE001 - best-effort diagnostics; a catt read must never break a cast
            pass
        return (output or fallback).strip()[-300:]

    @staticmethod
    def _nonempty_hls_file(name: str) -> bool:
        try:
            info = (ROOT / name).stat()
        except OSError:
            return False
        return stat.S_ISREG(info.st_mode) and info.st_size > 0

    def _listed_segments_ok(self, names: list[str], text: str, *, file_limit: int | None = None) -> bool:
        """Validate every segment name and stat only the required files."""
        if not names:
            return False
        playlist_name = getattr(self, "_playlist_name", HLS_NAME)
        if playlist_name == HLS_NAME:
            pattern = re.compile(r"segment-[0-9]+\.ts")
        else:
            match = _GENERATION_PLAYLIST.fullmatch(playlist_name)
            if match is None:
                return False
            generation, fmp4 = match.groups()
            extension = "m4s" if fmp4 else "ts"
            if fmp4:
                init = f"init-{generation}.mp4"
                expected = f'#EXT-X-MAP:URI="{init}"'
                maps = [line.strip() for line in text.splitlines()
                        if line.lstrip().startswith("#EXT-X-MAP:")]
                if (not maps or any(line != expected and not line.startswith(expected + ",")
                                    for line in maps)
                        or not self._nonempty_hls_file(init)):
                    return False
            pattern = re.compile(rf"segment-{generation}-[0-9]+\.{extension}")
        return (all(pattern.fullmatch(name) for name in names)
                and all(self._nonempty_hls_file(name) for name in names[:file_limit]))

    def _playlist_is_complete(self, playlist: pathlib.Path) -> bool:
        """True when a finalised playlist references only complete segments."""
        try:
            text = playlist.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if "#EXT-X-ENDLIST" not in text:
            return False
        names = [line.strip() for line in text.splitlines()
                 if line.strip() and not line.startswith("#")]
        return self._listed_segments_ok(names, text)

    def _first_segments_ready(self, playlist: pathlib.Path, count: int = 2) -> bool:
        """Validate all names and check that the first *count* files are playable."""
        try:
            text = playlist.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        names = [line.strip() for line in text.splitlines()
                 if line.strip() and not line.startswith("#")]
        return len(names) >= count and self._listed_segments_ok(names, text, file_limit=count)

    def start_direct(
        self,
        media: MediaInfo,
        *,
        device: str,
        subs_file: pathlib.Path | None,
        subs_disabled: bool,
        title: str,
        offset: float = 0.0,
        cancel: threading.Event | None = None,
    ) -> None:
        if not device.strip():
            raise StreamError(castctl.NO_DEVICE_MESSAGE)
        if cancel is not None and cancel.is_set():
            raise StreamError("Cast cancelled before direct preparation")
        if media.browser_source is not None:
            raise StreamPreparationError(
                "Browser media must use the HLS relay", code="media.probe_failed")
        args = ["-d", device, "cast", "--stream-type", "buffered", "-l", title]
        if subs_disabled:
            args.append("--no-subs")
        elif subs_file is not None:
            receiver_subs = (
                self._stage_subs(subs_file, receiver=True)
                if subs_file.suffix.lower() == ".srt" else subs_file
            )
            args += ["-s", str(receiver_subs)]
        args.append(str(media.path))
        if cancel is not None and cancel.is_set():
            raise StreamError("Cast cancelled before receiver load")
        castctl.reset_status_route(device)
        if cancel is not None and cancel.is_set():
            raise StreamError("Cast cancelled before receiver load")
        self.caster = subprocess.Popen(
            castctl.catt_command(args),
            env=process_identity.tagged_environment("caster"),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True, text=True,
        )
        self._helper_output = _HelperOutput(self.caster)
        content_id = ""

        def confirmed(info):
            nonlocal content_id
            if (not playback_state.direct_session_matches(info, title)
                    or castctl.player_state(info) not in {"PLAYING", "PAUSED"}):
                return False
            content_id = playback_state.direct_content_identity(info)
            return True

        self._await_receiver(
            device, confirmed, reject_repeated_idle=True, cancel=cancel,
            own_load=lambda info: playback_state.direct_session_matches(info, title),
        )
        if cancel is not None and cancel.is_set():
            raise StreamError("Cast cancelled while waiting for receiver readiness")
        # A previously watched file must resume on the TV, not merely report
        # its old position in the GUI. Fail the direct attempt if the receiver
        # cannot seek, so the caller can recover using an offset transcoder.
        offset = _finite_offset(offset, media.duration)
        if offset > 0.0:
            ok, message = castctl.seek(device, offset)
            if not ok:
                raise StreamError(f"Direct resume seek failed: {message or 'receiver did not seek'}")
        self.state = SessionState(
            file=str(media.path), mode="direct", offset=offset,
            direct_content_id=content_id,
            duration=media.duration, device=device, title=title,
            audio="original",
            subs=str(subs_file or ""), burn_subs=False,
            started_at=time.time(),
            caster_pid=getattr(self.caster, "pid", 0),
            caster_created_at=process_identity.start_time(getattr(self.caster, "pid", 0)),
        )
        self._smoothcast_direct_content_id = content_id
        _save_session(self.state)
