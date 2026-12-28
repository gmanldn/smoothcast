"""Bounded local subtitle search over user-supplied folders (SC-042 / #51).

Pure and GTK-free. The search never downloads, never reads subtitle contents,
never follows symlinks, and stops after a small entry budget so a huge or
hostile folder cannot stall a cast start. Only sidecar files whose name
matches the film stem are considered; similarly named films are rejected.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
import os
from pathlib import Path
import re

import language_prefs

SUBTITLE_EXTS = frozenset({".srt", ".vtt", ".ttml", ".ass", ".ssa"})
CAST_SUBTITLE_EXTS = frozenset({".srt", ".vtt", ".ttml"})
MAX_FOLDERS = 8
MAX_PATH = 4096
MAX_ENTRIES = 2000
MAX_DEPTH = 4
MAX_CANDIDATES = 8
_LANGUAGE = re.compile(r"[a-z]{2,3}(?:-[a-z]{2})?")
_FORCED = frozenset({"forced", "foreign"})  # foreign-dialogue lines only, not full subtitles
_FLAGS = _FORCED | {"sdh", "cc", "default", "full"}


def clean_folders(value: object) -> list[str]:
    """Validated, deduplicated user folders; malformed rows are dropped."""
    if not isinstance(value, (list, tuple)):
        return []
    folders: list[str] = []
    seen: set[str] = set()
    for item in value:
        if isinstance(item, os.PathLike):
            item = os.fspath(item)
        if not isinstance(item, str) or len(item) > MAX_PATH:
            continue
        expanded = os.path.expanduser(item.strip())
        if not expanded or not os.path.isabs(expanded):
            continue
        key = os.path.normcase(os.path.normpath(expanded))
        if key in seen:
            continue
        seen.add(key)
        folders.append(expanded)
        if len(folders) >= MAX_FOLDERS:
            break
    return folders


def _tags(path: Path | str, media_stem: str, loose: bool = False) -> list[str]:
    """Words describing a sidecar: the dotted tags after the film's name.

    A sidecar named exactly like the film has none, and nor does another
    film's. With *loose*, a file already accepted for this film under its own
    name (``Subs/2_English.srt``) is split into plain words instead.
    """
    stem = Path(path).stem.casefold()
    if not media_stem:
        return stem.split(".")
    prefix = media_stem.casefold()
    if stem == prefix:
        return []
    if stem.startswith(prefix + "."):
        return stem[len(prefix) + 1:].split(".")
    return [word for word in re.split(r"[^a-z]+", stem) if word] if loose else []


def language_of(path: Path | str, media_stem: str = "", *, loose: bool = False) -> str:
    """Language tag in the sidecar suffix, or an empty string.

    Tokens inside the film title are ignored when ``media_stem`` is supplied,
    so ``It.2017.en.srt`` reports ``en`` rather than ``it``. ``forced``,
    ``sdh``, ``cc`` and similar describe the track, not its language, and
    ``hi`` means hearing-impaired when another language is named beside it.
    """
    stem = Path(path).stem.casefold()
    dotted = not media_stem or stem.startswith(media_stem.casefold() + ".")
    tokens = [token for token in _tags(path, media_stem, loose) if token not in _FLAGS]
    if "hi" in tokens and any(language_prefs.known(token) for token in tokens if token != "hi"):
        tokens.remove("hi")
    named = [token for token in tokens if language_prefs.known(token)]
    if named:
        # Plain words from a loose name: "My Film in English" is English, not Burmese ("my").
        return named[0] if dotted else max(named, key=len)
    for token in tokens:
        if dotted and _LANGUAGE.fullmatch(token):
            return token  # an unlisted code such as "xx": still a tag, never a title word
    return ""


def preferred_codes(preferred: Iterable[str]) -> list[str]:
    """Ordered, deduplicated canonical language codes for user preferences (#5133).

    Config stores ISO 639-2/T codes while a sidecar suffix is usually the short
    ISO 639-1 tag, so both sides are compared through ``language_prefs.normalize``.
    The user's order is kept: the first preference that matches a sidecar wins.
    """
    codes: list[str] = []
    if preferred is None or isinstance(preferred, str):
        return codes
    for index, language in enumerate(preferred):
        if index >= language_prefs.MAX_LANGUAGES * 4:
            break
        code = language_prefs.normalize(language)
        if code and code not in codes:
            codes.append(code)
        if len(codes) >= language_prefs.MAX_LANGUAGES:
            break
    return codes


def language_rank(path: Path | str, media_stem: str, wanted: Sequence[str],
                  *, loose: bool = False) -> int:
    """Position of the sidecar's language in *wanted*; one past the end when unmatched.

    Both sides are normalised, so a stored ``fra`` and a sidecar's ``fr`` agree and
    the user's own ordering decides between several matching sidecars (#5133).
    """
    code = language_prefs.normalize(language_of(path, media_stem, loose=loose))
    position = 0
    for entry in wanted:
        if code and language_prefs.normalize(entry) == code:
            return position
        position += 1
    return position


def _matches(stem: str, media_stem: str) -> bool:
    return stem == media_stem or stem.startswith(media_stem + ".")


def _scan(folder: str, media_stem: str):
    """Yield matching subtitle paths under *folder*, bounded and symlink-free."""
    stack = [(Path(folder), 0)]
    seen = 0
    while stack:
        directory, depth = stack.pop()
        try:
            entries = os.scandir(directory)
        except OSError:
            continue
        with entries:
            for entry in entries:
                seen += 1
                if seen > MAX_ENTRIES:
                    return
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if depth < MAX_DEPTH and not entry.name.startswith("."):
                            stack.append((Path(entry.path), depth + 1))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                suffix = os.path.splitext(entry.name)[1].lower()
                if suffix not in SUBTITLE_EXTS:
                    continue
                stem = os.path.splitext(entry.name)[0].casefold()
                if _matches(stem, media_stem):
                    yield Path(entry.path)


def sidecar_rank(path: Path | str, media_stem: str, wanted: Sequence[str]) -> tuple[int, ...]:
    """Sort key, best first: language, full before forced, then name and format.

    A forced track carries only the foreign-language lines, so it is chosen
    over a full track of the same language rank only when nothing else exists.
    """
    path = Path(path)
    stem = path.stem.casefold()
    suffix = path.suffix.lower()
    tags = set(_tags(path, media_stem, True))
    language = language_of(path, media_stem, loose=True)
    impaired = bool(tags & {"sdh", "cc"}) or ("hi" in tags and language != "hi")
    return (
        language_rank(path, media_stem, wanted, loose=True),
        1 if tags & _FORCED else 0,
        0 if stem == media_stem else 1 if _matches(stem, media_stem) else 2,
        0 if suffix in CAST_SUBTITLE_EXTS else 1,
        0 if suffix == ".srt" else 1,
        1 if impaired else 0,
    )


def _rank(path: Path, media_stem: str, wanted: Sequence[str]):
    return (*sidecar_rank(path, media_stem, wanted), str(path).casefold())


def candidates(media: Path | str, folders: object,
               preferred: Iterable[str] = ()) -> list[Path]:
    """Rank across all configured folders within the existing per-folder scan budget."""
    media_path = Path(media)
    media_stem = media_path.stem.casefold()
    wanted = preferred_codes(preferred)
    found: list[Path] = []
    for folder in clean_folders(folders):
        found.extend(_scan(folder, media_stem))
    unique: dict[str, Path] = {}
    for path in found:
        try:
            key = str(path.resolve())
        except OSError:
            key = str(path)
        unique.setdefault(key, path)
    ordered = sorted(unique.values(), key=lambda path: _rank(path, media_stem, wanted))
    return ordered[:MAX_CANDIDATES]


def find_subtitle(media: Path | str, folders: object,
                  preferred: Iterable[str] = ()) -> Path | None:
    """Best matching local sidecar, or None; never raises for bad folders."""
    found = candidates(media, folders, preferred)
    return found[0] if found else None