"""Sidecar subtitles next to a film: beside it, or in a Subs folder beside it.

Release folders commonly keep captions in ``Subs/`` or ``Subtitles/``, either
named after the film or as ``2_English.srt`` in a per-episode subfolder. Scans
are bounded, never follow symlinks and never raise. No GTK or network.
"""
from __future__ import annotations

from collections.abc import Iterable
import os
from pathlib import Path

import subtitle_search

SIBLING_FOLDERS = frozenset({"subs", "sub", "subtitles", "subtitle"})


def folder_sidecars(folder: Path | str, media_stem: str, loose: bool, *, nested: bool = True) -> list[Path]:
    """Subtitle files for one film in a ``Subs`` folder; bounded, symlink-free, never raises.

    Files named after the film always count. With *loose*, any subtitle file
    does (``2_English.srt``), as it does inside a subfolder named exactly
    after the film (``Subs/Show.S01E02/``).
    """
    found: list[Path] = []
    try:
        entries = os.scandir(folder)
    except OSError:
        return found
    with entries:
        for seen, entry in enumerate(entries):
            if seen >= subtitle_search.MAX_ENTRIES:
                break
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if nested and entry.name.casefold() == media_stem:
                        found.extend(folder_sidecars(entry.path, media_stem, True, nested=False))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            name, suffix = os.path.splitext(entry.name)
            if suffix.lower() in subtitle_search.SUBTITLE_EXTS and (loose or subtitle_search._matches(name.casefold(), media_stem)):
                found.append(Path(entry.path))
    return found


def beside_media(media: Path | str, preferred: Iterable[str],
                 video_exts: Iterable[str]) -> Path | None:
    """Best sidecar next to *media* or in a Subs/Subtitles folder beside it.

    Loosely named files directly in that folder belong to the film only when
    it is the one video there; a season folder's ``Subs`` is never guessed at.
    At equal language rank and kind, a file right beside the film wins.
    """
    media = Path(media)
    stem = media.stem.casefold()
    wanted = subtitle_search.preferred_codes(preferred)
    videos = frozenset(video_exts)
    found: list[tuple[int, Path]] = []
    folders: list[Path] = []
    video_count = 0
    complete = True
    try:
        with os.scandir(media.parent) as entries:
            for seen, entry in enumerate(entries):
                if seen >= subtitle_search.MAX_ENTRIES:
                    complete = False
                    break
                name, suffix = os.path.splitext(entry.name)
                suffix = suffix.lower()
                if suffix in subtitle_search.SUBTITLE_EXTS:
                    if subtitle_search._matches(name.casefold(), stem) and entry.is_file(follow_symlinks=False):
                        found.append((0, Path(entry.path)))
                elif suffix in videos:
                    video_count += 1
                elif entry.name.casefold() in SIBLING_FOLDERS and entry.is_dir(follow_symlinks=False):
                    folders.append(Path(entry.path))
    except OSError:
        return None
    # An incomplete parent scan cannot establish that this is the only film.
    for folder in folders:
        found.extend((1, path) for path in folder_sidecars(folder, stem, complete and video_count <= 1))
    if not found:
        return None

    def order(item: tuple[int, Path]):
        language, forced, *rest = subtitle_search.sidecar_rank(item[1], stem, wanted)
        return (language, forced, item[0], *rest, item[1].name.casefold())

    return min(found, key=order)[1].resolve()
