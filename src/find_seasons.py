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


@dataclass
class SeasonGroup:
    label: str
    season: int | None
    pack: dict | None = None
    episodes: list[tuple[int, dict]] = field(default_factory=list)
    others: list[dict] = field(default_factory=list)


def _seeds(row: dict) -> int:
    try:
        return int(row.get("seeds") or 0)
    except (TypeError, ValueError):
        return 0


def group_results(rows: list[dict]) -> list[SeasonGroup]:
    """Season groups ascending (complete series first), then 'Other' for the unparseable.

    Each season keeps one pack row and one row per episode, the best seeded of any
    duplicates; episodes are sorted by number.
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
            if g.pack is None or _seeds(row) > _seeds(g.pack):
                g.pack = row
            continue
        for i, (num, old) in enumerate(g.episodes):
            if num == rel.episode:
                if _seeds(row) > _seeds(old):
                    g.episodes[i] = (num, row)
                break
        else:
            g.episodes.append((rel.episode, row))
    for g in groups.values():
        g.episodes.sort(key=lambda e: e[0])
    out = [groups[k] for k in sorted(groups, key=lambda s: (s is not None, s or 0))]
    other.others.sort(key=_seeds, reverse=True)
    if other.others:
        out.append(other)
    return out
