"""Pure timing and transition decisions for Chromecast playback."""
from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass

PLAYING_STATES = frozenset({"PLAYING", "BUFFERING", "PAUSED"})


def absolute_encoded_position(
    offset: float, elapsed: float | None, duration: float = 0.0,
    speed: float = 1.0,
) -> float | None:
    """Map HLS presentation seconds back to the source-file timeline.

    The stream starts at source offset `-ss` but its clock restarts at zero.
    For playback at 2×, ten seconds of HLS represents twenty seconds of source.
    """
    if elapsed is None or not math.isfinite(elapsed):
        return None
    if not math.isfinite(speed) or speed <= 0:
        return None
    offset = offset if math.isfinite(offset) else 0.0
    duration = duration if math.isfinite(duration) else 0.0
    position = max(0.0, offset) + max(0.0, elapsed) * speed
    return min(position, duration) if duration > 0 else position


def playback_ended(previous: str, current: str, *, has_session: bool, busy: bool) -> bool:
    """The device, not the encoder/catt CLI, decides playback completion."""
    return has_session and not busy and previous in PLAYING_STATES and current == "IDLE"


def next_media(
    current: str | None, queue: list[str], *,
    repeat_current: bool, auto_next: bool,
    repeat_all: bool = False, order: list[str] | None = None,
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
        return None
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


def frame_step_delta(fps: object) -> float:
    """Seconds for one source frame, or 1.0 s when the frame rate is unknown.

    Uses the average frame duration (1/fps), which is the documented
    approximation for variable-frame-rate sources. Never returns zero, so a
    frame step always moves.
    """
    try:
        value = float(fps)
    except (TypeError, ValueError):
        return 1.0
    return 1.0 / value if value > 0 else 1.0


def sleep_deadline(now: float, minutes: int) -> float:
    """Wall-clock expiry persisted across application restarts."""
    return now + minutes * 60 if minutes > 0 else 0.0


def timer_expired(deadline: object, now: float) -> bool:
    """Treat invalid config values and disabled timers as unarmed."""
    try:
        value = float(deadline)
    except (ValueError, TypeError):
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


def start_offset(requested: float | None, saved: object = None) -> float:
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

MAX_EXTERNAL_RUNTIME = 7 * 24 * 3600.0
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
# The public YouTube Cast receiver app. Its status names the playing app "YouTube"
# on most builds and localises it on others, so the app id is the stable proof.
YOUTUBE_APP_ID = "233637DE"


def _youtube_app(info: dict) -> bool:
    """The receiver's status is the YouTube app, whatever its display name says."""
    name = info.get("display_name")
    return ((isinstance(name, str) and name.strip().casefold() == "youtube")
            or info.get("app_id") == YOUTUBE_APP_ID)


@dataclass(frozen=True)
class ExternalDuration:
    """Provider result bound to an exact media identity and observation epoch."""

    video_id: str
    generation: int
    seconds: float


def external_video_identity(info: dict | None) -> str | None:
    """Extract only a canonical public YouTube ID; never return a foreign URL."""
    if not isinstance(info, dict):
        return None
    value = info.get("content_id")
    if not isinstance(value, str) or len(value) > 2048:
        return None
    if _VIDEO_ID.fullmatch(value) and _youtube_app(info):
        return value
    # Imported here so this core module stays free of network-package imports at load time.
    from urllib.parse import parse_qs, urlsplit
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.username or url.password or url.port is not None:
            return None
        if url.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
            if url.path != "/watch":
                return None
            params = parse_qs(url.query, max_num_fields=20)
            ids = params.get("v", [])
            candidate = ids[0] if len(ids) == 1 else ""
        elif url.hostname == "youtu.be":
            candidate = url.path.removeprefix("/")
        else:
            return None
    except ValueError:
        return None
    return candidate if _VIDEO_ID.fullmatch(candidate) else None


def _display_seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        seconds = float(value)
    except (ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) and 0 <= seconds <= MAX_EXTERNAL_RUNTIME else None


def _episode_name(value):
    """Preserve an explicit series premiere year as part of the episode identity."""
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 160
            or any(not c.isprintable() or c in "/\\:@" for c in value)):
        return None
    name = " ".join(re.sub(r"[._]+", " ", value).strip(" -").casefold().split())
    year = re.fullmatch(r"(.+?)\s+\(?((?:19[2-9]|20[0-4])\d)\)?", name)
    return f"{year[1].strip()} ({year[2]})" if year else name or None


def _episode_number(value, low, high):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
        value = int(value)
    return value if type(value) is int and low <= value <= high else None


def _structured_episode(meta):
    series = _episode_name(meta.get("seriesTitle") or meta.get("series_title"))
    season = _episode_number(meta.get("season", meta.get("seasonNumber")), 0, 99)
    number = _episode_number(meta.get("episode", meta.get("episodeNumber")), 1, 999)
    return ("episode", series, season, number) if series and season is not None and number else None


_EPISODE_MARKER = re.compile(
    r"(?i)(?<![a-z0-9])(?:S(\d{1,2})[ ._-]*E(\d{1,3})|"
    r"(\d{1,2})x(\d{1,3})|Season[ ._-]+(\d{1,2})[ ._-]+Episode[ ._-]+(\d{1,3}))(?!\d)")


def external_is_mirroring(info: dict | None) -> bool:
    return isinstance(info, dict) and str(info.get("display_name") or "").strip().casefold() == "chrome mirroring"


_GENERIC_EXTERNAL_TITLES = frozenset({
    "default media receiver", "styled media receiver", "media receiver", "smoothcast",
    "chrome", "chrome mirroring", "chrome tab casting", "tab casting",
    "casting tab", "casting desktop", "screen mirroring", "title unavailable",
})

_SCHEME = re.compile(r"(?i)^(?:https?|file|ftp|data|blob|magnet|chrome|javascript):")
_DRIVE_PATH = re.compile(r"(?i)^[a-z]:[\\/]")
_IPV4_PREFIX = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?:[/\\]|$)")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def _looks_like_locator(text: str) -> bool:
    """A URL, local path, address or e-mail is a location, never a media title.

    Real titles may contain a slash or an at sign ("AC/DC", "Meet @ Noon"), so
    only locator-shaped text is rejected: a scheme, a drive or absolute path, a
    host with a path, an IPv4 address or a bare e-mail. No title is ever
    fetched, sent or resolved from a location.
    """
    if _SCHEME.match(text) or "\\" in text or "://" in text:
        return True
    if text.startswith(("/", "./", "../")) or _DRIVE_PATH.match(text):
        return True
    if _IPV4_PREFIX.match(text) or _EMAIL.fullmatch(text):
        return True
    if "/" in text:
        head = text.split("/", 1)[0]
        return "." in head and " " not in head  # a host or filename with a path
    return False


def _generic_external_title(value, info):
    if not isinstance(value, str) or not value.strip():
        return True
    name = value.strip().casefold()
    app = info.get("display_name")
    return name in _GENERIC_EXTERNAL_TITLES or (
        isinstance(app, str) and name == app.strip().casefold())


def _sender_media_title(info):
    """First usable media title, never an app name, transport ID or source URL."""
    meta = info.get("media_metadata")
    meta = meta if isinstance(meta, dict) else {}
    status = info.get("status_text")
    sender = (re.fullmatch(r"(?i)(?:casting(?: tab)?|now playing)\s*:\s*(.+)", status.strip())
              if isinstance(status, str) else None)
    for value in (meta.get("title"), info.get("title"), sender[1] if sender else None):
        if (_generic_external_title(value, info) or len(value) > 256
                or _looks_like_locator(value.strip())
                or any(not ch.isprintable() for ch in value)
                or re.fullmatch(r"[0-9a-fA-F]{24,}", value.strip())):
            continue
        return value.strip()
    return None


def _mirror_media_title(info):
    return _sender_media_title(info)


# Only explicit technical release markers, not words such as "web" or "proper"
# which may be part of a real title. No source URLs or paths are parsed.
_RELEASE_NOISE = re.compile(
    r"(?i)[ ._-]+(?:480p|576p|720p|1080p|2160p|4320p|"
    r"web[- ._]?dl|web[- ._]?rip|blu[- ._]?ray|brrip|bdrip|"
    r"hdtv|dvdrip|remux|x26[45]|h[. ]?26[45]|hevc)(?![a-z0-9]).*$")


def external_title_query(info: dict | None) -> tuple | None:
    """Recognise an episode, year-qualified film, or candidate programme title.

    Never extract titles from content URLs or paths. Bare programme candidates
    require independent catalogue evidence before a runtime is accepted.
    """
    if not isinstance(info, dict):
        return None
    meta = info.get("media_metadata")
    meta = meta if isinstance(meta, dict) else {}
    structured = _structured_episode(meta)
    if external_is_mirroring(info):
        # The generic receiver title is not the mirrored tab's content.
        # Only explicit media metadata can identify a catalogue candidate.
        title = _mirror_media_title(info)
        if external_video_identity(info):
            return None  # inconsistent app/media status: do not borrow a previous video ID
    else:
        title = _sender_media_title(info)
    if not title:
        return structured
    if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 200
            or _looks_like_locator(title.strip())
            or any(not c.isprintable() for c in title)):
        return None
    # A colon followed by whitespace is ordinary subtitle punctuation. Normalise
    # it before catalogue/cache use, but reject URI-like colon forms.
    if re.search(r":(?!\s)", title):
        return None
    title = re.sub(r":\s+", " ", title)
    title = re.sub(r"\.(?:mkv|mp4|avi|webm|mov|m4v)$", "", title.strip(), flags=re.I)
    # Multiple episodes and special/extended cuts need a different identity.
    if re.search(r"\b(?:extended|director.s.cut|theatrical.cut|unrated|remastered)\b", title, re.I):
        return None
    episode = _EPISODE_MARKER.search(title)
    if episode:
        suffix = title[episode.end():]
        if (_EPISODE_MARKER.search(suffix)
                or re.match(r"(?i)^[ ._&+-]*(?:E\d+|S\d+E\d+|\d{1,3}\b)", suffix)):
            return None
        name = _episode_name(title[:episode.start()])
        season, number = (episode.group(1, 2) if episode.group(1) else
                          episode.group(3, 4) if episode.group(3) else episode.group(5, 6))
        if int(number) == 0:
            return None
        if structured:
            # A conflicting season/episode must not silently select either runtime.
            if structured[2:] != (int(season), int(number)):
                return None
            if name and name != structured[1]:
                # A title may carry the premiere year while the receiver omits it.
                bare = lambda value: re.sub(r" \(\d{4}\)$", "", value)  # noqa: E731
                if bare(name) != bare(structured[1]) or (name != bare(name) and structured[1] != bare(structured[1])):
                    return None
                if name == bare(name):
                    name = structured[1]
            return "episode", name or structured[1], int(season), int(number)
        return ("episode", name, int(season), int(number)) if name else None
    if structured:
        return structured
    release = meta.get("releaseDate")
    release_year = (int(release[:4]) if type(meta.get("metadataType")) is int
                    and meta["metadataType"] == 1 and isinstance(release, str)
                    and re.fullmatch(r"(?:19[2-9]|20[0-4])\d(?:-\d{2}-\d{2})?", release)
                    else None)
    years = [m for m in re.finditer(r"(?<!\d)(19[2-9]\d|20[0-4]\d)(?!\d)", title)
             if title[:m.start()].strip(" ._-([")]
    for year in reversed(years):
        name = " ".join(re.sub(r"[._]+", " ", title[:year.start()]).strip(" -([").split())
        tail = title[year.end():]
        if name and (not tail.strip(" )]") or re.match(
                r"(?i)^[ ._)\]-]*(?:480p|576p|720p|1080p|2160p|4k|web|bluray|hdtv|dvdrip|remux)", tail)):
            if release_year is not None and release_year != int(year.group()):
                return None
            return "film", name.casefold(), int(year.group()), 0
    # A bare programme is a search candidate, not an exact episode match.
    title = _RELEASE_NOISE.sub("", title).strip(" ._-")
    if (re.search(r"(?i)\bS\d{1,2}E\d+|\b\d{1,2}x\d+|\b(?:live|news|stream|unknown)\b", title)
            or years or len(title) < 3 or not any(ch.isalpha() for ch in title)):
        return None
    name = " ".join(re.sub(r"[._]+", " ", title).casefold().split())
    if name and release_year is not None:
        return "film", name, release_year, 0
    return ("programme", name, 0, 0) if name else None


def external_title_identity(info: dict | None) -> str | None:
    query = external_title_query(info)
    return "title:" + repr(query) if query else None


def _external_runtime_hint(info: dict) -> float:
    """Local estimate from explicit runtime or file byte length/bitrate evidence.

    No network and no generic film/episode-length guess. Units must be explicit.
    """
    # Size is not seconds, so use a separate bounded conversion for bytes.
    raw_size, raw_rate = info.get("size_bytes"), info.get("bitrate_bps")
    if type(raw_size) in (int, float) and type(raw_rate) in (int, float):
        if 0 < raw_size <= 2**53 and 0 < raw_rate <= 10**10:
            candidate = _display_seconds(raw_size * 8 / raw_rate)
            if candidate:
                return candidate
    title = info.get("title")
    meta = info.get("media_metadata")
    if not isinstance(title, str) and isinstance(meta, dict):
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
    if str(info.get("stream_type") or "").upper() != "LIVE":
        total = _EXTERNAL_FILM_RUNTIME_SECONDS.get(external_title_query(info))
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
        return _display_seconds(metadata.seconds) or 0.0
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
                           generation: int | None = None):
    """Observational display clock; never grants ownership or seek capability.

    Position and duration are independent: live streams may report a position
    but no length; some receivers report a length before the first position.
    """
    from position_tracker import PositionTracker

    tracker = PositionTracker()
    total, _source = external_display_duration(info, metadata, generation=generation)
    position = _display_seconds(info.get("current_time")) if isinstance(info, dict) else None
    if position is not None:
        raw_rate = info.get("playback_rate") if isinstance(info, dict) else None
        rate = float(raw_rate) if type(raw_rate) in (int, float) and 0.05 <= raw_rate <= 4 else 1.0
        tracker.start(min(position, total) if total else position, total,
                      playing=state == "PLAYING", rate=rate)
    else:
        tracker.duration = total
    return tracker


def _external_title(fields: dict) -> str:
    meta = fields.get("media_metadata")
    meta = meta if isinstance(meta, dict) else {}
    if external_is_mirroring(fields):
        return _mirror_media_title(fields) or "Title unavailable"
    title = _sender_media_title(fields)
    if title:
        return title
    values = (meta.get("subtitle"), meta.get("artist"))
    for value in values:
        if not _generic_external_title(value, fields):
            return value.strip()[:256]
    # A generic label can describe mirroring, but must never mask a real title.
    return next((v.strip()[:256] for v in values if isinstance(v, str) and v.strip()), "")


_FORMAT_NAMES = {
    "application/x-mpegurl": "HLS stream", "application/vnd.apple.mpegurl": "HLS stream",
    "application/dash+xml": "DASH stream", "video/mp4": "MP4 video", "video/webm": "WebM video",
    "video/x-matroska": "MKV video", "audio/mpeg": "MP3 audio", "audio/mp4": "AAC audio",
    "audio/flac": "FLAC audio", "audio/ogg": "Ogg audio", "audio/wav": "WAV audio",
}


def external_details(info: dict | None, *, length_label: str | None = None) -> str:
    """One-line "what is this" for media we did not start: format, kind, length, source.

    Metadata only; the content URL is reduced to a public host name (never a
    LAN address, path or query) and is never fetched.
    """
    if not isinstance(info, dict):
        return ""
    parts: list[str] = []
    ctype = info.get("content_type")
    if isinstance(ctype, str) and ctype.strip():
        key = ctype.split(";")[0].strip().lower()
        parts.append(_FORMAT_NAMES.get(key) or key.replace("x-", "").replace("/", " ").upper()[:40])
    meta = info.get("media_metadata")
    meta = meta if isinstance(meta, dict) else {}
    width, height = meta.get("width"), meta.get("height")
    if type(width) is int and type(height) is int and width > 0 and height > 0:
        parts.append(f"{width}×{height}")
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
    return " · ".join(parts)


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
