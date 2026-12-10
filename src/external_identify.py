"""Candidates for a title a person typed for an unrecognised external stream (#4241).

A receiver that reports no usable title (Chrome tab mirroring above all) leaves
nothing to look up, so the person may type what is playing. This turns that
text into a short ranked list of film, episode and series candidates for them to
confirm; nothing here is applied without that confirmation. Pure: the caller
supplies ``fetch`` (the pinned catalogue transport) and ``cancelled``.

Sources: Apple iTunes Search (films), TVmaze (series and episodes). Runtimes are
catalogue estimates; an edition on screen can differ.
"""
from __future__ import annotations

import difflib
import re
from urllib.parse import urlencode

from external_identity import _EPISODE_MARKER

MAX_TEXT = 120
MAX_SECONDS = 7 * 86400
_YEAR = r"(?:19[2-9]|20[0-4])\d"
_SIMILAR = 0.72


def _normal(value) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold())) if isinstance(value, str) else ""


def _display(value) -> str | None:
    """Catalogue text made safe to show and to hand back to the catalogue."""
    if not isinstance(value, str):
        return None
    text = " ".join("".join(c if c.isprintable() and c not in "/\\@" else " " for c in value).split())
    text = re.sub(r":(?!\s)", " ", text)[:160].strip()
    return text or None


def parse(text) -> tuple[str, int | None, int | None, int | None] | None:
    """``(name, year, season, episode)`` from typed text; None when there is nothing to search."""
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        return None
    text = " ".join("".join(c if c.isprintable() and c not in "/\\@:" else " " for c in text).split())
    season = episode = year = None
    marker = _EPISODE_MARKER.search(text)
    if marker:
        pair = (marker.group(1, 2) if marker.group(1) else
                marker.group(3, 4) if marker.group(3) else marker.group(5, 6))
        season, episode = int(pair[0]), int(pair[1])
        text = text[:marker.start()]
        if episode == 0:
            return None
    dated = re.fullmatch(rf"(.+?)[ (\[]+({_YEAR})[)\]]?", text.strip(" -"))
    if dated and _normal(dated[1]):
        text, year = dated[1], int(dated[2])
    name = text.strip(" -.,")
    return (name, year, season, episode) if len(_normal(name)) >= 2 else None


def _score(wanted: str, found: str) -> float:
    if not wanted or not found:
        return 0.0
    if wanted == found:
        return 1.0
    if found.startswith(wanted + " ") or wanted.startswith(found + " "):
        return 0.86
    if f" {wanted} " in f" {found} ":
        return 0.8
    ratio = difflib.SequenceMatcher(None, wanted, found).ratio()
    return ratio * 0.9 if ratio >= _SIMILAR else 0.0


def _seconds(value, unit: float) -> float | None:
    if type(value) not in (int, float) or not 0 < value * unit <= MAX_SECONDS:
        return None
    return float(value * unit)


def _get(fetch, url):
    try:
        return fetch(url)
    except Exception:  # noqa: BLE001 - codeql[py/catch-base-exception] one catalogue failing must not hide the other
        return None


def _films(name, year, fetch, cancelled) -> list[tuple[float, dict]]:
    wanted, found = _normal(name), {}
    params = {"term": name, "media": "movie", "entity": "movie", "limit": 50}
    for country in (None, "GB"):
        if cancelled():
            break
        if country:
            params["country"] = country
        data = _get(fetch, "https://itunes.apple.com/search?" + urlencode(params))
        rows = data.get("results") if isinstance(data, dict) else None
        for order, row in enumerate(rows[:50] if isinstance(rows, list) else ()):
            title = _display(row.get("trackName")) if isinstance(row, dict) else None
            released = row.get("releaseDate") if title else None
            if (not title or row.get("kind") != "feature-movie" or not isinstance(released, str)
                    or not re.fullmatch(_YEAR, released[:4])):
                continue
            made, score = int(released[:4]), _score(wanted, _normal(title))
            if not score:
                continue
            if year is not None:
                score += 0.2 if made == year else -0.3
            key = (_normal(title), made)
            entry = {"kind": "film", "title": title, "year": made,
                     "runtime": _seconds(row.get("trackTimeMillis"), 0.001),
                     "query": ("film", title.casefold(), made, 0), "artwork": None}
            # Earlier storefront rows are the catalogue's own best matches.
            if key not in found or (found[key][1]["runtime"] is None and entry["runtime"]):
                found[key] = (score - order * 0.001, entry)
        if any(score >= 1.0 for score, _ in found.values()):
            break  # an exact title needs no second storefront
    return list(found.values())


def _shows(name, year, season, episode, fetch, cancelled) -> list[tuple[float, dict]]:
    wanted, out = _normal(name), []
    rows = _get(fetch, "https://api.tvmaze.com/search/shows?" + urlencode({"q": name}))
    for order, row in enumerate(rows[:10] if isinstance(rows, list) else ()):
        show = row.get("show") if isinstance(row, dict) else None
        title = _display(show.get("name")) if isinstance(show, dict) else None
        ident = show.get("id") if title else None
        score = _score(wanted, _normal(title)) if title else 0.0
        if not score or type(ident) is not int or not 0 < ident <= 999999999:
            continue
        premiered = show.get("premiered")
        made = int(premiered[:4]) if isinstance(premiered, str) and re.fullmatch(_YEAR, premiered[:4]) else None
        if year is not None and made is not None:
            score += 0.2 if made == year else -0.3
        image = show.get("image") if isinstance(show.get("image"), dict) else {}
        art = image.get("original") or image.get("medium")
        runtime = _seconds(show.get("averageRuntime") or show.get("runtime"), 60)
        out.append((score - order * 0.001, {
            "kind": "series", "title": title, "year": made, "runtime": runtime, "id": ident,
            "query": None, "artwork": art if isinstance(art, str) else None}))
    if season is None or episode is None:
        return out
    out.sort(key=lambda pair: -pair[0])
    episodes = []
    for score, show in out[:2]:  # the two likeliest series only: bounded lookups
        if cancelled():
            break
        row = _get(fetch, f"https://api.tvmaze.com/shows/{show['id']}/episodebynumber?"
                   + urlencode({"season": season, "number": episode}))
        if not isinstance(row, dict) or row.get("season") != season or row.get("number") != episode:
            continue
        series = show["title"].casefold() + (f" ({show['year']})" if show["year"] else "")
        episodes.append((score + 0.1, {
            "kind": "episode", "title": f"{show['title']} S{season:02d}E{episode:02d}",
            "episode_title": _display(row.get("name")), "year": show["year"],
            "runtime": _seconds(row.get("runtime"), 60) or show["runtime"],
            "query": ("episode", series, season, episode), "artwork": None}))
    return episodes


def label(candidate: dict) -> str:
    """The question put to the person, e.g. ``Movie: Field of Dreams (1989)``."""
    kind = {"film": "Movie", "episode": "Episode", "series": "TV series"}[candidate["kind"]]
    text = f"{kind}: {candidate['title']}"
    if candidate["kind"] == "episode" and candidate.get("episode_title"):
        text += f" – {candidate['episode_title']}"
    elif candidate.get("year"):
        text += f" ({candidate['year']})"
    return text


def candidates(text, fetch, cancelled=lambda: False, *, limit: int = 4) -> list[dict]:
    """Likeliest first. Empty when the text is unusable or nothing resembles it."""
    parsed = parse(text)
    if parsed is None:
        return []
    name, year, season, episode = parsed
    found = _shows(name, year, season, episode, fetch, cancelled)
    if season is None:
        found += _films(name, year, fetch, cancelled)
    # A film outranks a same-scored series: a typed bare title is more often a film.
    found.sort(key=lambda pair: (-pair[0], pair[1]["kind"] != "film"))
    out = []
    for _score_value, entry in found[:limit]:
        entry.pop("id", None)
        entry["label"] = label(entry)
        out.append(entry)
    return out
