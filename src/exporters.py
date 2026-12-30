"""Export SmoothCast state as plain, portable files (#435).

``smoothcast export --to DIR`` writes queue.m3u8, queue.xspf, history.json,
rooms.json and preferences.json. Headless: never imports GTK, never contacts a
receiver, and never writes credentials (tokens, PINs, secrets) or session
state. Each file is replaced atomically, so an interrupted export leaves the
previous copy intact.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import quote, unquote, urlparse
from urllib.request import url2pathname

import cache_policy
import store
import watch_history

FILES = ("queue.m3u8", "queue.xspf", "history.json", "rooms.json", "preferences.json")
XSPF_NS = "http://xspf.org/ns/0/"
QUEUE_DOUBT = ("The queue in this export may be out of date: SmoothCast could not read the room's latest changes. "
               "Check it against Up Next.")
QUEUE_MISSING = "The queue is not in this export: SmoothCast could not read the saved copy."
MAX_XSPF_BYTES = 8 * 1024 * 1024
# Never export anything that could unlock a room, node or account.
_SECRET = re.compile(r"(token|password|passwd|secret|credential|api_?key|pin_code|private)", re.I)
# Watch state lives in history.json; window geometry is machine-local.
_NOT_PREFERENCES = frozenset({"watch_history", "positions", "window_width", "window_height",
                              "window_x", "window_y", "sleep_timer_deadline"})


class ExportError(Exception):
    """A user-facing export failure."""


def _clean_items(items: Iterable[str]) -> list[str]:
    result = []
    for item in items:
        if not isinstance(item, str) or not item or any(c in item for c in "\n\r\0"):
            raise ExportError("Queue contains an invalid media path")
        try:
            item.encode("utf-8")
        except UnicodeEncodeError:  # e.g. a non-UTF-8 filename (lone surrogate)
            raise ExportError("Queue contains a media path that is not valid text") from None
        result.append(item)
    return result


def _title(value: object) -> str:
    """Display text safe for M3U/XML: no surrogates, no control characters."""
    return "".join(c for c in str(value)
                   if unicodedata.category(c) not in ("Cs", "Cc") or c in "\t\n\r"
                   ).replace("\ufffe", "").replace("\uffff", "")


def _json(value: object, **kwargs) -> str:
    """JSON text that always encodes as UTF-8 (lone surrogates stay as ``\\udXXX`` escapes)."""
    text = json.dumps(value, ensure_ascii=False, **kwargs)
    return text.encode("utf-8", "backslashreplace").decode("utf-8") + "\n"


def m3u8_text(items: Iterable[str], names: Mapping[str, str] | None = None) -> str:
    """Extended M3U with absolute paths, in queue order."""
    names = names or {}
    lines = ["#EXTM3U"]
    for item in _clean_items(items):
        title = " ".join(_title(names.get(item) or Path(item).stem).split())
        lines += [f"#EXTINF:-1,{title}", item]
    return "\n".join(lines) + "\n"


def _location(item: str) -> str:
    return Path(item).as_uri() if Path(item).is_absolute() else quote(item)


def xspf_text(items: Iterable[str], names: Mapping[str, str] | None = None) -> str:
    names = names or {}
    from xml.etree import ElementTree  # first use: the daemon imports this module at start (#9302)
    ElementTree.register_namespace("", XSPF_NS)
    root = ElementTree.Element(f"{{{XSPF_NS}}}playlist", version="1")
    ElementTree.SubElement(root, f"{{{XSPF_NS}}}title").text = "SmoothCast queue"
    tracks = ElementTree.SubElement(root, f"{{{XSPF_NS}}}trackList")
    for item in _clean_items(items):
        track = ElementTree.SubElement(tracks, f"{{{XSPF_NS}}}track")
        ElementTree.SubElement(track, f"{{{XSPF_NS}}}location").text = _location(item)
        if _title(names.get(item) or ""):
            ElementTree.SubElement(track, f"{{{XSPF_NS}}}title").text = _title(names[item])
    ElementTree.indent(root)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            + ElementTree.tostring(root, encoding="unicode") + "\n")


def read_xspf(path: Path) -> list[str]:
    """Track locations in order; file:// URIs become local paths."""
    data = Path(path).read_bytes()
    if len(data) > MAX_XSPF_BYTES:
        raise ExportError("Playlist is too large")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ExportError("Playlist uses unsupported XML declarations")
    from xml.etree import ElementTree  # first use (#9302)
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise ExportError(f"Playlist is not valid XSPF: {exc}") from exc
    result = []
    for node in root.iter(f"{{{XSPF_NS}}}location"):
        text = (node.text or "").strip()
        parsed = urlparse(text)
        result.append(url2pathname(parsed.path) if parsed.scheme == "file" else unquote(text))
    return result


def read_m3u8(path: Path) -> list[str]:
    """Entries in order, without resolving or dropping missing files."""
    text = Path(path).read_text(encoding="utf-8-sig")
    # Only CR/LF end an entry: str.splitlines() would also cut a path at U+2028, U+0085, FF, VT...
    lines = re.split(r"\r\n|\r|\n", text)
    return [line.strip(" \t") for line in lines if line.strip(" \t") and not line.startswith("#")]


def preferences(config: Mapping) -> dict:
    """User preferences without credentials, watch state or window geometry."""
    def scrub(value):
        if isinstance(value, dict):
            return {k: scrub(v) for k, v in value.items()
                    if not (isinstance(k, str) and _SECRET.search(k))}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        return value
    return {key: scrub(value) for key, value in config.items()
            if isinstance(key, str) and key not in _NOT_PREFERENCES and not _SECRET.search(key)}


def history(config: Mapping) -> dict:
    positions = config.get("positions")
    return {
        "schema_version": 1,
        "watch_history": watch_history.clean(config.get("watch_history")),
        "positions": {str(k): v for k, v in positions.items()
                      if isinstance(v, (int, float)) and not isinstance(v, bool)}
        if isinstance(positions, dict) else {},
    }


def _write_atomic(path: Path, text: str) -> None:
    store.replace_bytes(path, text.encode("utf-8"))


def bundle(*, config: Mapping, queue: Iterable[str],
           names: Mapping[str, str] | None = None) -> dict[str, str]:
    """Text of every export file, keyed by file name (no I/O)."""
    items = _clean_items(queue)
    names = dict(names or {})
    return {
        "queue.m3u8": m3u8_text(items, names),
        "queue.xspf": xspf_text(items, names),
        "history.json": _json(history(config), indent=2),
        "rooms.json": _json({"schema_version": 1, "rooms": [
            {"name": "This room", "queue": items,
             "display_names": {k: _title(v) for k, v in names.items() if k in items}}]},
            indent=2),
        "preferences.json": _json(preferences(config), indent=2, sort_keys=True),
    }


def _saved_queue(config_file: Path):
    import queue_holds  # first use: keep it off the start-up import path
    return queue_holds.saved_queue(config_file.parent / "room-checkpoint.json")


def local_bundle() -> dict[str, str]:
    """Bundle for this computer's saved settings and room queue (host web export)."""
    config_file = cache_policy.config_path()
    config = _load_config(config_file)
    checkpoint, _doubtful = _saved_queue(config_file)
    return bundle(config=config, queue=checkpoint.items, names=dict(checkpoint.display_names))


def queue_notice() -> str:
    """What the reader of an export must know about its queue; "" when it is the current one (#10315)."""
    checkpoint, doubtful = _saved_queue(cache_policy.config_path())
    if checkpoint.error:
        return QUEUE_MISSING
    return QUEUE_DOUBT if doubtful else ""


def export(destination: Path, *, config: Mapping, queue: Iterable[str],
           names: Mapping[str, str] | None = None) -> list[Path]:
    """Write every export file into ``destination``; return the paths written."""
    destination = Path(destination).expanduser()
    contents = bundle(config=config, queue=queue, names=names)
    try:
        destination.mkdir(parents=True, exist_ok=True)
        written = []
        for name in FILES:
            target = destination / name
            _write_atomic(target, contents[name])
            written.append(target)
    except OSError as exc:
        raise ExportError(f"Cannot write export to {destination}: {exc}") from exc
    return written


def _load_config(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise ExportError(f"Cannot read settings {path}: {exc}") from exc
    return payload if isinstance(payload, dict) else {}


def main(argv: list[str] | None = None) -> int:
    import argparse  # first use (#9302)
    parser = argparse.ArgumentParser(
        prog="smoothcast export",
        description="Write queue, history, rooms and preferences as plain files (no secrets).")
    parser.add_argument("--to", required=True, type=Path, metavar="DIR",
                        help="folder to write " + ", ".join(FILES))
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    config_file = cache_policy.config_path()
    try:
        config = _load_config(config_file)
        checkpoint, doubtful = _saved_queue(config_file)
        if checkpoint.error:
            print(f"Room queue skipped: {checkpoint.error}", file=sys.stderr)
        if doubtful:
            print(QUEUE_DOUBT, file=sys.stderr)
        written = export(args.to, config=config, queue=checkpoint.items,
                         names=dict(checkpoint.display_names))
    except ExportError as exc:
        print(f"Export failed: {exc}", file=sys.stderr)
        return 1
    print(f"Exported {len(checkpoint.items)} queued item(s) to {args.to}:")
    for path in written:
        print(f"  {path.name}")
    return 0
