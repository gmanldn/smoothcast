"""Parse release names into season/episode/pack and group Find results (#8070).

Pure and GTK-free. Rows are dicts with ``name`` and optionally ``seeds`` and
anything else the caller wants carried through (e.g. ``link``).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_SXXEYY = re.compile(r"(?<![a-z0-9])s(\d{1,2})[ ._-]?e(\d{1,3})(?:[ ._-]?(?:e|-e?)(\d{1,3}))?(?![a-z0-9])", re.I)
_NXNN = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?![a-z0-9])", re.I)
_SEASON_WORD = re.compile(r"(?<![a-z0-9])(?:season|series|saison|temporada)[ ._-]*(\d{1,2})(?![a-z0-9])", re.I)
_SXX_ONLY = re.compile(r"(?<![a-z0-9])s(\d{1,2})(?:[ ._-]?-?[ ._-]?s?(\d{1,2}))?(?![a-z0-9])", re.I)
_COMPLETE = re.compile(r"complete[ ._-]*(?:series|collection|boxset|box[ ._-]set)|all[ ._-]seasons|(?:series|show)[ ._-]*complete", re.I)

OTHER = "Other"


@dataclass(frozen=True)
class Release:
    season: int | None = None
    episode: int | None = None
    pack: bool = False       # whole season (or whole series when season is None)

    @property
    def parsed(self) -> bool:
        return self.pack or self.season is not None


def parse_release(name: str) -> Release:
    """Season/episode/pack from a release name; years and resolutions are ignored."""
    m = _SXXEYY.search(name)
    if m:
        return Release(int(m.group(1)), int(m.group(2)))
    m = _NXNN.search(name)
    if m:
        return Release(int(m.group(1)), int(m.group(2)))
    if _COMPLETE.search(name):
        return Release(None, None, True)
    m = _SEASON_WORD.search(name) or _SXX_ONLY.search(name)
    if m:
        return Release(int(m.group(1)), None, True)
    return Release()


def possible_series_release(query: object, title: object) -> bool:
    """Advisory title-prefix and season evidence, never a verified work match."""
    if not isinstance(query, str) or not isinstance(title, str):
        return False

    def split(value):
        marker = next((pattern.search(value) for pattern in
                       (_SXXEYY, _NXNN, _COMPLETE, _SEASON_WORD, _SXX_ONLY)
                       if pattern.search(value)), None)
        prefix = value[:marker.start()] if marker else value
        return tuple(re.findall(r"[^\W_]+", prefix.casefold())), parse_release(value)

    wanted, requested = split(query)
    actual, release = split(title)
    if not wanted or not actual or not release.parsed:
        return False
    # A year in the release can qualify an otherwise exact series title;
    # a user-supplied year must not be silently discarded.
    if wanted != actual and not (len(actual) == len(wanted) + 1
            and actual[:-1] == wanted and re.fullmatch(r"(?:18|19|20)\d{2}", actual[-1])
            and not re.fullmatch(r"(?:18|19|20)\d{2}", wanted[-1])):
        return False
    if requested.parsed:
        if requested.season is not None and requested.season != release.season:
            return False
        if requested.episode is not None and requested.episode != release.episode:
            return False
    return True


@dataclass
class SeasonGroup:
    label: str
    season: int | None
    pack: dict | None = None
    episodes: list[tuple[int, dict]] = field(default_factory=list)
    others: list[dict] = field(default_factory=list)
    pack_variants: list[dict] = field(default_factory=list)
    episode_variants: dict[int, list[dict]] = field(default_factory=dict)


def _seed_rank(row: dict) -> tuple[bool, int]:
    value = row.get("seeds")
    return (True, value) if type(value) is int and value >= 0 else (False, 0)


def group_results(rows: list[dict]) -> list[SeasonGroup]:
    """Retain every release; keep best pack/episode pointers for older clients.

    These are filename-derived season coordinates, not verified work identity.
    Different shows with the same season numbers require separate work binding.
    """
    groups: dict[int | None, SeasonGroup] = {}
    other = SeasonGroup(OTHER, None)
    for row in rows:
        rel = parse_release(str(row.get("name", "")))
        if not rel.parsed:
            other.others.append(row)
            continue
        g = groups.get(rel.season)
        if g is None:
            label = "Complete series" if rel.season is None else f"Season {rel.season}"
            g = groups[rel.season] = SeasonGroup(label, rel.season)
        if rel.episode is None:
            g.pack_variants.append(row)
        else:
            g.episode_variants.setdefault(rel.episode, []).append(row)
    for g in groups.values():
        g.pack_variants.sort(key=_seed_rank, reverse=True)
        g.pack = g.pack_variants[0] if g.pack_variants else None
        for number, variants in sorted(g.episode_variants.items()):
            variants.sort(key=_seed_rank, reverse=True)
            g.episodes.append((number, variants[0]))
    out = [groups[k] for k in sorted(groups, key=lambda s: (s is not None, s or 0))]
    other.others.sort(key=_seed_rank, reverse=True)
    if other.others:
        out.append(other)
    return out
