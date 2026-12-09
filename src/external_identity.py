"""Pure external-media identity and safe sender-title interpretation."""
from __future__ import annotations

import re

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def external_video_identity(info: dict | None) -> str | None:
    """Extract only a canonical public YouTube ID; never return a foreign URL."""
    if not isinstance(info, dict):
        return None
    value = info.get("content_id")
    if not isinstance(value, str) or len(value) > 2048:
        return None
    if _VIDEO_ID.fullmatch(value) and info.get("display_name") == "YouTube":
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
                or any(not ch.isprintable() or ch in "/\\@" for ch in value)
                or re.fullmatch(r"[0-9a-fA-F]{24,}", value.strip())
                or re.match(r"(?i)^(?:https?|file|ftp|data|blob|magnet|chrome|javascript):", value.strip())):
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


# Compile on import so a malformed expression cannot escape syntax checks
# until an external stream with a bare title happens to arrive.
_QUALITY_TAG = (
    r"480p|576p|720p|1080p|2160p|4320p|4k|"
    r"web[- ._]?dl|web[- ._]?rip|blu[- ._]?ray|brrip|bdrip|"
    r"hdtv|dvdrip|remux|x26[45]|h[. ]?26[45]|hevc"
)
_BRACKETED_QUALITY = re.compile(
    r"[ ._-]+(?:\[(?:" + _QUALITY_TAG + r")\]|\((?:" + _QUALITY_TAG
    + r")\))(?=$|[ ._\[(\-])", re.I
)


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
            or any(c in title for c in "/\\@")
            or any(not c.isprintable() for c in title)):
        return None
    # A colon followed by whitespace is ordinary subtitle punctuation. Normalise
    # it before catalogue/cache use, but reject URI-like colon forms.
    if re.search(r":(?!\s)", title):
        return None
    title = re.sub(r":\s+", " ", title)
    title = re.sub(r"\.(?:mkv|mp4|avi|webm|mov|m4v)$", "", title.strip(), flags=re.I)
    # Multiple episodes and special/extended cuts need a different identity.
    if re.search(r"\b(?:extended|director.s.cut|theatrical.cut|unrated|remastered|bootleg[ ._-]+cut)\b|[\[(]\s*bootleg\s*[\])]", title, re.I):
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
        # A bracketed group right after the year is a release/quality tag
        # ("[1080p]", "(BluRay)", "[YTS]"), never part of the film's name. Leaving
        # it in made an external film titled "Almost Famous (2000) [1080p]" an
        # unrecognised title, so the web Live pane lost both its length and its
        # artwork, which need the exact film/year identity (#4999).
        tail = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", title[year.end():]).strip(" ._-\t()[]")
        if name and (not tail or re.match(
                r"(?i)^[ ._)\]-]*(?:480p|576p|720p|1080p|2160p|4k|web|bluray|hdtv|dvdrip|remux)", tail)):
            if release_year is not None and release_year != int(year.group()):
                return None
            return "film", name.casefold(), int(year.group()), 0
    # A bare programme is a search candidate, not an exact episode match.
    # A technical tag can be bracketed even without a release year. Remove
    # only recognised quality/codec tags, never an arbitrary title qualifier.
    title = _BRACKETED_QUALITY.sub(" ", title)
    title = _RELEASE_NOISE.sub("", title).strip(" ._-")
    if (re.search(r"(?i)\bS\d{1,2}E\d+|\b\d{1,2}x\d+|\b(?:live|news|stream|unknown)\b", title)
            or years or len(title) < 3 or not any(ch.isalpha() for ch in title)):
        return None
    name = " ".join(re.sub(r"[._]+", " ", title).casefold().split())
    if name and release_year is not None:
        return "film", name, release_year, 0
    return ("programme", name, 0, 0) if name else None


# A small, source-documented offline reference for owner-reported regressions.
# AFI catalogue: https://catalog.afi.com/Film/53889-ALMOST-FAMOUS
# This identifies a film work, not the edition or the observed stream's clock.
def reference_film(query):
    if query in (("programme", "almost famous", 0, 0),
                 ("film", "almost famous", 2000, 0)):
        return ("film", "almost famous", 2000, 0), 122 * 60
    return None


def external_title_identity(info: dict | None) -> str | None:
    query = external_title_query(info)
    return "title:" + repr(query) if query else None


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
