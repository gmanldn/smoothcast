"""Pure filename parsing for episodes and years (issue #408)."""
from __future__ import annotations

import re

_SXXEYY = re.compile(r"(?i)\bS(\d{1,2})[ ._-]*E(\d{1,3})(?:[ ._-]*E?\d{1,3})*\b")
_NXMM = re.compile(r"(?i)\b(\d{1,2})x(\d{2,3})\b")
_LONG = re.compile(r"(?i)\bseason[ .-]*(\d{1,2})[ .-]*episode[ .-]*(\d{1,3})\b")
_SEASON_DIR = re.compile(r"(?i)^(?:season|series|s)[ ._-]*(\d{1,2})$")
_EP_ONLY = re.compile(r"(?i)^(?:episode|ep|e)[ ._-]*(\d{1,3})\b")
_YEAR = re.compile(r"(?<!\d)(19[2-9]\d|20[0-4]\d)(?!\d)")
_JUNK = re.compile(r"(?i)\b(480p|576p|720p|1080p|2160p|4k|uhd|hdr|hdr10|10bit|x264|x265|h264|h265|"
                   r"hevc|av1|xvid|divx|bluray|brrip|bdrip|hdrip|webrip|web-dl|hdtv|dvdrip|aac|ac3|"
                   r"eac3|dts|truehd|remux)\b.*$")


def _tidy(text: str) -> str:
    text = re.sub(r"[._]+", " ", text)
    return " ".join(text.split(" -")[0].split()).strip(" -")


def _episode_marker(stem: str) -> re.Match[str] | None:
    # "_" is a word character, so "Show_S01E02" has no word boundary before the S.
    spaced = stem.replace("_", " ")
    return _SXXEYY.search(spaced) or _NXMM.search(spaced) or _LONG.search(spaced)


def parse_episode(name: str, parent: str = "") -> tuple[str, int, int] | None:
    """Return (show, season, episode) from a file name (and its folder)."""
    stem = name.rsplit(".", 1)[0]
    match = _episode_marker(stem)
    if match:
        show = _tidy(stem[:match.start()]) or _tidy(parent)
        return (show, int(match.group(1)), int(match.group(2))) if show else None
    season = _SEASON_DIR.match(parent.strip())
    episode = _EP_ONLY.match(stem.strip()) or re.match(r"(?i)^(\d{1,3})\b", stem.strip())
    if season and episode:
        return ("", int(season.group(1)), int(episode.group(1)))
    return None


def parse_year(name: str) -> int | None:
    stem = name.rsplit(".", 1)[0]
    years = _YEAR.findall(stem)
    return int(years[-1]) if years else None


def _words(text: str) -> str:
    return " ".join(re.sub(r"[()\[\]]", " ", text).split())


def clean_title(name: str) -> str:
    """Readable title from a file name: strip extension, release year and quality junk.

    The last year-like number is the release year: it and the release tags
    after it go. Earlier ones belong to the title (``Blade Runner 2049 (2017)``,
    ``2001 A Space Odyssey 1968``), as does a number that is the whole name.
    """
    stem = re.sub(r"[._]+", " ", name.rsplit(".", 1)[0])
    if _episode_marker(stem):  # episode names keep their words; years are just removed
        return _words(_YEAR.sub(" ", _JUNK.sub("", stem))) or name
    years = list(_YEAR.finditer(stem))
    head = _words(stem[:years[-1].start()]).strip(" -") if years else ""
    if head:
        return _words(_JUNK.sub("", head)) or head
    # No release year after a title: the name is the title, less trailing release tags.
    bare = _JUNK.sub("", stem).strip()
    if len(years) == 1 and bare != years[0].group():  # "2020 - Film"; "(2001)" has no title
        return _words(_YEAR.sub(" ", bare)).strip(" -") or name
    return _words(bare) or name
