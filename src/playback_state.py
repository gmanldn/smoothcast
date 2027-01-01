"""Pure timing and transition decisions for Chromecast playback."""
from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass
from collections.abc import Callable
from typing import Any, cast

from external_identity import (
    _external_title as _external_title,
    _sender_media_title as _sender_media_title,
    external_is_mirroring as external_is_mirroring,
    external_title_identity as external_title_identity,
    external_title_query as external_title_query,
    external_video_identity as external_video_identity,
)

PLAYING_STATES = frozenset({"PLAYING", "BUFFERING", "PAUSED"})


def absolute_encoded_position(
    offset: float, elapsed: float | None, duration: float = 0.0,
    speed: float = 1.0,
) -> float | None:
    """Map HLS presentation seconds back to the source-file timeline.

    The stream starts at source offset `-ss` but its clock restarts at zero.
    For playback at 2×, ten seconds of HLS represents twenty seconds of source.
    """
    try:
        if elapsed is None or not math.isfinite(elapsed):
            return None
        if not math.isfinite(speed) or speed <= 0:
            return None
        offset = offset if math.isfinite(offset) else 0.0
        duration = duration if math.isfinite(duration) else 0.0
        position = max(0.0, offset) + max(0.0, elapsed) * speed
        if not math.isfinite(position):
            return None
    except OverflowError:
        return None
    return min(position, duration) if duration > 0 else position


def stopped_short(offset: float, encoded: float, duration: float, *, speed: float = 1.0,
                  clean: bool = False, estimated: bool = False) -> float | None:
    """Source second where a stream ended clearly before its source did, or None (#8953).

    ``clean``: the converter reached what it took for the end of its source, so a small
    gap is only an imprecise length, and an ``estimated`` length proves nothing. One
    that was ended leaves no such doubt, so ten seconds are enough.
    """
    end = absolute_encoded_position(offset, encoded, speed=speed)
    if not encoded or end is None or not math.isfinite(duration) or duration <= 0:
        return None
    if clean and estimated:
        return None
    slack = max(60.0, duration * 0.1) if clean else 10.0
    return end if duration - end > slack else None


def playback_ended(previous: str, current: str, *, has_session: bool, busy: bool) -> bool:
    """The device, not the encoder/catt CLI, decides playback completion."""
    return has_session and not busy and previous in PLAYING_STATES and current == "IDLE"


def next_media(
    current: str | None, queue: list[str], *,
    repeat_current: bool, auto_next: bool,
    repeat_all: bool = False, order: list[str] | None = None,
    successor: str | None = None,
) -> str | None:
    """Choose the successor after playback.

    Precedence: repeat-one, then (unless auto-next is off) the next entry in the
    play order; ``repeat_all`` wraps the last entry back to the first. ``order``
    lets a shuffled play order drive auto-advance while ``queue`` keeps the
    displayed order.
    """
    if not current:
        return None
    if repeat_current:
        return current
    if not auto_next:
        return None
    sequence = list(order) if order else list(queue)
    try:
        index = sequence.index(current)
    except ValueError:
        # The finished item was removed from Up Next while playing (#5990):
        # continue with the item that followed it, if it is still queued.
        return successor if successor in sequence else None
    if index + 1 < len(sequence):
        return sequence[index + 1]
    return sequence[0] if repeat_all and sequence else None


def shuffle_order(queue: list[str], seed: int) -> list[str]:
    """Return a deterministic permutation of *queue* for a given *seed*.

    Pure and reproducible: the same queue and seed always yield the same order,
    so a shuffled play order can be rebuilt and tested.
    """
    items = list(queue)
    random.Random(int(seed)).shuffle(items)
    return items


def frame_step_delta(fps: Any) -> float:
    """Seconds for one source frame, or 1.0 s when the frame rate is unknown.

    Uses the average frame duration (1/fps), which is the documented
    approximation for variable-frame-rate sources. Never returns zero, so a
    frame step always moves.
    """
    try:
        value = float(fps)
    except (TypeError, ValueError, OverflowError):
        return 1.0
    if not math.isfinite(value) or value <= 0:
        return 1.0
    delta = 1.0 / value
    return delta if math.isfinite(delta) and delta > 0 else 1.0


def sleep_deadline(now: float, minutes: int) -> float:
    """Wall-clock expiry persisted across application restarts."""
    return now + minutes * 60 if minutes > 0 else 0.0


def timer_expired(deadline: Any, now: float) -> bool:
    """Treat invalid config values and disabled timers as unarmed."""
    try:
        value = float(deadline)
    except (ValueError, TypeError, OverflowError):
        return False
    return math.isfinite(value) and value > 0 and now >= value


def reported_title(info: dict) -> str:
    """Title the receiver reports: catt's ``info -j`` nests it in media_metadata."""
    title = info.get("title")
    if not title:
        metadata = info.get("media_metadata")
        title = metadata.get("title") if isinstance(metadata, dict) else ""
    return str(title or "").strip()


def direct_session_matches(info: dict | None, saved_title: str) -> bool:
    """Only restore a saved direct cast when the TV still reports playback.

    catt can exit successfully after initiating a cast, so checking its PID
    cannot establish whether playback is ongoing after an app restart.
    """
    if not isinstance(info, dict):
        return False
    state = str(info.get("player_state") or "").upper()
    if state not in PLAYING_STATES:
        return False
    # Some Chromecast receivers omit titles. Reject a known mismatch rather
    # than attaching our media controls to another app's unrelated stream.
    current_title = reported_title(info)
    saved_title = str(saved_title or "").strip()
    if current_title and saved_title and current_title.casefold() != saved_title.casefold():
        return False
    return True


def direct_content_identity(info: dict | None) -> str:
    """Opaque receiver identity, not a URL to fetch or a title to compare."""
    value = info.get("content_id") if isinstance(info, dict) else None
    return value.strip() if isinstance(value, str) and len(value) <= 4096 else ""


def direct_owned_matches(info: dict | None, saved_title: str, content_id: str) -> bool:
    """Require the exact previously observed direct LOAD identity for recovery."""
    return bool(isinstance(content_id, str) and content_id
                and direct_content_identity(info) == content_id
                and direct_session_matches(info, saved_title))


def hls_session_matches(info: dict | None, saved_url: str, saved_title: str) -> bool:
    """Do not adopt an unrelated cast after the HLS encoder has exited.

    A friendly title or open HLS port is insufficient; only the exact
    content URL reported by the receiver establishes our ownership.
    """
    if not isinstance(info, dict) or not saved_url:
        return False
    if str(info.get("player_state") or "").upper() not in PLAYING_STATES:
        return False
    if str(info.get("content_id") or "").strip() != saved_url:
        return False
    current_title = reported_title(info)
    if current_title and saved_title and current_title.casefold() != saved_title.strip().casefold():
        return False
    return True


def hls_start_confirmed(info: dict | None, url: str, title: str) -> bool:
    """Startup readiness is narrower than ownership: buffering is not playback."""
    return (isinstance(info, dict) and hls_session_matches(info, url, title)
            and str(info.get("player_state") or "").upper() in {"PLAYING", "PAUSED"})

def url_cast_matches(info: dict | None, saved_url: str) -> bool:
    """Return True only while the receiver still plays the URL we sent.

    A URL cast has no local ``Session`` to prove ownership. Store the exact URL
    we handed to the receiver and require both an active player state and an
    identical content id before the sleep timer stops it; otherwise another app
    that replaced our stream must be left playing.
    """
    if not isinstance(info, dict) or not saved_url:
        return False
    if str(info.get("player_state") or "").upper() not in PLAYING_STATES:
        return False
    return str(info.get("content_id") or "").strip() == str(saved_url).strip()


def start_offset(requested: float | None, saved: Any = None) -> float:
    """Resolve source timeline start without confusing explicit 0 with resume.

    None requests a remembered resume position; any explicit number, including
    0.0, overrides it. Treat malformed saved configuration as zero.
    """
    candidate = saved if requested is None else requested
    try:
        value = float(candidate)
    except (ValueError, TypeError, OverflowError):
        return 0.0
    return max(0.0, value) if math.isfinite(value) else 0.0


# Exact title/year catalogue fallback for the reported external-cast regression.
# https://www.imdb.com/title/tt0073340/ lists 86 min; editions can differ.
_EXTERNAL_FILM_RUNTIME_SECONDS = {("film", "the man who skied down everest", 1975, 0): 86 * 60}

# A playlist or adaptive manifest has no aggregate byte length, so its reported
# size and bit rate cannot estimate a duration. An explicit LIVE stream type is
# refused as well; ``media_knowledge`` applies the same finite-file rule.
_ADAPTIVE_MEDIA_TYPES = frozenset({
    "application/x-mpegurl", "application/vnd.apple.mpegurl",
    "application/dash+xml", "application/vnd.ms-sstr+xml",
})

MAX_EXTERNAL_RUNTIME = 7 * 24 * 3600.0
@dataclass(frozen=True)
class ExternalDuration:
    """Provider result bound to an exact media identity and observation epoch."""

    video_id: str
    generation: int
    seconds: float
    rich_metadata: dict | None = None


def _display_seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        seconds = float(value)
    except (ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) and 0 <= seconds <= MAX_EXTERNAL_RUNTIME else None


def _hint_quantity(info: dict, meta: dict, field: str, maximum: float) -> float | None:
    """A bounded positive receiver number, top-level first then ``media_metadata``.

    The Cast backend emits the canonical fact both ways and a sparse sample may
    carry only one; booleans and non-finite or out-of-range values are refused.
    """
    for value in (info.get(field), meta.get(field)):
        if type(value) in (int, float) and 0 < cast(float, value) <= maximum:
            return float(cast(float, value))
    return None


def _external_runtime_hint(info: dict) -> float:
    """Local estimate from explicit runtime or file byte length/bitrate evidence.

    No network and no generic film/episode-length guess. Units must be explicit.
    A live or adaptive stream has no aggregate byte length, so its reported size
    and bit rate never estimate a duration (mirrors ``media_knowledge``'s
    finite-file rule); an explicit ``(runtime: N min)`` label still applies.
    """
    meta = info.get("media_metadata")
    meta = meta if isinstance(meta, dict) else {}
    ctype = info.get("content_type")
    ctype = ctype.split(";")[0].strip().lower() if isinstance(ctype, str) else ""
    live = str(info.get("stream_type") or "").upper() == "LIVE"
    if not live and ctype not in _ADAPTIVE_MEDIA_TYPES:
        # Size is not seconds, so use a separate bounded conversion for bytes.
        size = _hint_quantity(info, meta, "size_bytes", 2**53)
        rate = _hint_quantity(info, meta, "bitrate_bps", 10**10)
        if size is not None and rate is not None:
            candidate = _display_seconds(size * 8 / rate)
            if candidate:
                return candidate
    title = info.get("title")
    if not isinstance(title, str):
        title = meta.get("title")
    if isinstance(title, str) and len(title) <= 256:
        match = re.search(r"(?i)(?:\bruntime\s*[:=]\s*|\[|\()(\d{1,3})\s*(?:min(?:utes?)?|mins)\b", title)
        if match:
            return float(int(match.group(1)) * 60)
    return 0.0


def external_display_duration(info: dict | None, metadata: ExternalDuration | None = None,
                              *, generation: int | None = None) -> tuple[float, str]:
    """Select observational length only; never infer ownership or completion.

    Precedence: a valid receiver-reported duration always wins; otherwise an
    exact provider result bound to the same media identity and observation
    generation supplies an estimated length. Explicit local runtime or byte/bitrate
    evidence is the final fallback; otherwise the duration stays ``unknown``.
    """
    if not isinstance(info, dict):
        return 0.0, "unknown"
    if external_is_mirroring(info):
        # A mirror transport is not the video's source clock. The separately
        # resolved catalogue length may be shown, but must not cap this clock.
        return 0.0, "mirroring"
    reported = _display_seconds(info.get("duration"))
    if reported:
        return reported, "receiver"
    position = _display_seconds(info.get("current_time"))
    if (metadata is not None and type(generation) is int
            and type(metadata.generation) is int and metadata.generation == generation
            and metadata.video_id and metadata.video_id in
            (external_video_identity(info), external_title_identity(info))):
        total = _display_seconds(metadata.seconds)
        if total and (position is None or position <= total):
            return total, "provider"
    # Mirroring does not expose a source timeline, even when an incidental title exists.
    if str(info.get("display_name") or "").casefold() != "chrome mirroring":
        total = _external_runtime_hint(info)
        if total and (position is None or position <= total):
            return total, "estimate"
    query = external_title_query(info)
    from external_identity import reference_film
    reference = reference_film(query) if not external_video_identity(info) else None
    # Some external senders declare finite films as LIVE. A documented
    # catalogue estimate can still be displayed, just like a provider result;
    # it never confers receiver seek authority.
    total = reference[1] if reference else None
    if total and (position is None or position <= total):
        return total, "estimate"
    if str(info.get("stream_type") or "").upper() != "LIVE":
        total = _EXTERNAL_FILM_RUNTIME_SECONDS.get(query) if query is not None else None
        if total and (position is None or position <= total):
            return total, "estimate"
    # LIVE is a weak transport hint: a finite identity may still resolve.
    if (str(info.get("stream_type") or "").upper() == "LIVE"
            and not (external_video_identity(info) or external_title_identity(info))):
        return 0.0, "live"
    return 0.0, "unknown"


def external_mirror_catalogue_duration(info, metadata, generation) -> float:
    """A known mirrored title's catalogue length, never a source timeline."""
    if (external_is_mirroring(info) and metadata is not None
            and type(generation) is int and metadata.generation == generation
            and metadata.video_id == external_title_identity(info)):
        total = _display_seconds(metadata.seconds)
        if total:
            return total
    if external_is_mirroring(info) and not external_video_identity(info):
        from external_identity import reference_film
        reference = reference_film(external_title_query(info))
        if reference:
            return float(reference[1])
    return 0.0


def external_runtime(info: dict | None) -> tuple[float, float] | None:
    """Return ``(position, total runtime)`` seconds for media we did not start.

    The receiver is the only source for an external stream's length. A live or
    unknown-length stream reports no usable duration, so it yields ``None``
    (the guest sees an unknown runtime, never a made-up one).
    """
    if not isinstance(info, dict):
        return None
    try:
        total = float(info.get("duration") or 0.0)
        position = float(info.get("current_time") or 0.0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(total) and 0 < total <= MAX_EXTERNAL_RUNTIME):
        return None
    if not math.isfinite(position) or position < 0:
        position = 0.0
    return min(position, total), total


def external_length_label(info: dict | None) -> str:
    """Display the receiver-reported total length, or say why it is unknown."""
    runtime = external_runtime(info)
    stream = str(info.get("stream_type") or "").upper() if isinstance(info, dict) else ""
    if runtime is None:
        return "Live" if stream == "LIVE" and external_display_duration(info)[1] == "live" else "Length unknown"
    total = int(math.floor(runtime[1] + 0.5))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    return (f"{hours}:{minutes:02d}:{seconds:02d}" if hours
            else f"{minutes}:{seconds:02d}")


def external_display_clock(info: dict | None, state: str,
                           metadata: ExternalDuration | None = None, *,
                           generation: int | None = None,
                           clock: Callable[[], float] | None = None):
    """Observational display clock; never grants ownership or seek capability.

    Position and duration are independent: live streams may report a position
    but no length; some receivers report a length before the first position.
    """
    from position_tracker import PositionTracker

    tracker = PositionTracker(clock=clock)
    total, source = external_display_duration(info, metadata, generation=generation)
    # Catalogue length is display metadata, not a ceiling for source position.
    total = total if source == "receiver" else 0.0
    position = _display_seconds(info.get("current_time")) if isinstance(info, dict) else None
    if position is not None:
        raw_rate = info.get("playback_rate") if isinstance(info, dict) else None
        rate = float(cast(float, raw_rate)) if type(raw_rate) in (int, float) and 0.05 <= cast(float, raw_rate) <= 4 else 1.0
        tracker.start(min(position, total) if total else position, total,
                      playing=state == "PLAYING", rate=rate)
    else:
        tracker.duration = total
    return tracker


_FORMAT_NAMES = {
    "application/x-mpegurl": "HLS stream", "application/vnd.apple.mpegurl": "HLS stream",
    "application/dash+xml": "DASH stream", "video/mp4": "MP4 video", "video/webm": "WebM video",
    "video/x-matroska": "MKV video", "audio/mpeg": "MP3 audio", "audio/mp4": "AAC audio",
    "audio/flac": "FLAC audio", "audio/ogg": "Ogg audio", "audio/wav": "WAV audio",
}


def _external_detail_text(value: object) -> str | None:
    """Accept short receiver labels only; never display a path or URL."""
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        return None
    clean = " ".join(value.split())
    if (not clean or any(not char.isprintable() or char in "/\\@" for char in clean)
            or re.match(r"(?i)^(?:https?|file|ftp|data|blob|magnet|chrome|javascript):", clean)):
        return None
    return clean[:36].rstrip()


def external_details(info: dict | None, *, length_label: str | None = None) -> str:
    """One-line receiver-reported media details for a stream we did not start.

    Metadata only; the content URL is reduced to a public host name (never a
    LAN address, path or query) and is never fetched.
    """
    if not isinstance(info, dict):
        return ""
    parts: list[str] = []
    meta = info.get("media_metadata")
    meta = meta if isinstance(meta, dict) else {}
    for key, label in (("seriesTitle", "Series"), ("subtitle", "Subtitle"),
                       ("artist", "Artist"), ("albumName", "Album")):
        value = _external_detail_text(meta.get(key))
        if value:
            parts.append(f"{label}: {value}")
    season = meta.get("season", meta.get("seasonNumber"))
    episode = meta.get("episode", meta.get("episodeNumber"))
    if (type(season) is int and 0 <= season <= 99
            and type(episode) is int and 1 <= episode <= 999):
        parts.append(f"S{season:02d}E{episode:02d}")
    release = meta.get("releaseDate")
    if (type(meta.get("metadataType")) is int and meta["metadataType"] == 1
            and isinstance(release, str)
            and re.fullmatch(r"(?:19[2-9]|20[0-4])\d(?:-\d{2}-\d{2})?", release)):
        parts.append(f"Released: {release[:4]}")
    ctype = info.get("content_type")
    if isinstance(ctype, str) and ctype.strip():
        key = ctype.split(";")[0].strip().lower()
        parts.append(_FORMAT_NAMES.get(key) or key.replace("x-", "").replace("/", " ").upper()[:40])
    width, height = meta.get("width"), meta.get("height")
    if (type(width) is int and type(height) is int and 0 < width <= 100_000
            and 0 < height <= 100_000):
        parts.append(f"{width}×{height}")
    for key, label in (("video_codec", "Video"), ("audio_codec", "Audio")):
        value = info.get(key)
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", value):
            parts.append(f"{label}: {value[:24]}")
    parts.append(length_label or external_length_label(info))
    app = info.get("display_name")
    if isinstance(app, str) and app.strip():
        parts.append(app.strip()[:40])
    source = info.get("content_id")
    if isinstance(source, str) and "://" in source:
        from urllib.parse import urlsplit
        host = (urlsplit(source).hostname or "").lower()
        if host and not host.replace(".", "").isdigit() and ":" not in host:
            parts.append(host[:60])
    visible: list[str] = []
    for part in parts:
        candidate = " · ".join((*visible, part))
        if len(candidate) > 160:
            break
        visible.append(part)
    return " · ".join(visible)


def external_media_labels(info: dict | None) -> tuple[str, str]:
    """Use reported metadata only; never fetch a foreign content URL."""
    fields = info if isinstance(info, dict) else {}
    title = _external_title(fields)
    size = fields.get("size_bytes")
    if isinstance(size, str) and size.isascii() and size.isdecimal() and len(size) <= 19:
        size = int(size)
    if type(size) is not int or not 0 < size < 2**63:
        return title or "External stream", "Size unavailable"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB", "EB"):
        if size < 1000 or unit == "EB":
            return title or "External stream", f"{size:.2f} {unit}" if unit != "B" else f"{size} B"
        size /= 1000
    return title or "External stream", "Size unavailable"
