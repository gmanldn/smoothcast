"""The subtitle files that lie beside a film the headless room casts."""
from __future__ import annotations

import pathlib
import tempfile
import zlib

from settings import SubtitleSettings
import streamer
import subtitle_encoding
import subtitle_search

FIRST_FILE = 10_000   # picker index, and up: the files beside the film but the first, by name so that a new one moves none
MAX_FILES = 16


def stageable(path: pathlib.Path) -> bool:
    """Whether the encoder can read this file, proven before any stream is torn down."""
    with tempfile.TemporaryDirectory(prefix="sc-subs-") as folder:
        try:
            staged = pathlib.Path(folder) / f"check{path.suffix.lower()}"
            stage = subtitle_encoding.stage_srt if path.suffix.lower() == ".srt" else subtitle_encoding.stage_raw
            stage(path, staged)
        except (OSError, subtitle_encoding.SubtitleEncodingError):
            return False
    return True


def find_sidecar(path: pathlib.Path, cfg: dict) -> pathlib.Path | None:
    subtitles = SubtitleSettings.from_config(cfg)
    preferred = subtitles.preferred_languages
    if subtitles.mode == "pick":
        picked = pathlib.Path(subtitles.path).expanduser()
        found = picked if picked.is_file() else None
    else:
        found = (streamer.find_subtitles(path, preferred) or subtitle_search.find_subtitle(
            path, subtitles.search_folders, preferred=preferred))
    if found is None or found.suffix.lower() not in streamer.SUBTITLE_EXTS:
        return None
    return found if stageable(found) else None


def other_files(film: pathlib.Path, first: pathlib.Path | None) -> dict[int, pathlib.Path]:
    """Every other subtitle file beside the film, for somebody who wants a different one."""
    import tv_apps_media  # first use: not at daemon import (import budget)
    found = [path for path in tv_apps_media.sidecars(film) if first is None or path.resolve() != first.resolve()]
    return {FIRST_FILE + zlib.crc32(path.name.encode("utf-8", "surrogatepass")): path for path in found[:MAX_FILES]}


def file_label(film: str, path: pathlib.Path) -> str:
    """The part of the name that tells it from the others; the picker keeps 24 characters."""
    stem, name = pathlib.Path(film).stem, path.name
    rest = name[len(stem) + 1:] if name.startswith(stem + ".") else name
    name = rest if "." in rest else name
    return "File: " + (name if len(name) <= 18 else "…" + name[-17:])
