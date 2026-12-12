"""Browse shared library folders as a tree (issue #413).

Pure SQL helpers over the local index and the peer replicas: group each
entry's *relative* path into directories and files one level at a time, paged
and bounded. Absolute paths never exist at this layer.
"""
from __future__ import annotations

import re
import sqlite3

import search_engine

PAGE = 100
MAX_PATH = 512
_BAD_SEGMENT = re.compile(r"(^|/)\.\.?(/|$)")


class BrowseError(ValueError):
    """The requested path is not a valid relative folder path."""


def clean_path(path: object) -> str:
    """Normalise a client path to ``''`` or ``'dir/sub/'``; refuse anything unsafe."""
    text = str(path or "").replace("\\", "/")
    if len(text) > MAX_PATH or text.startswith("/") or "\x00" in text or _BAD_SEGMENT.search(text):
        raise BrowseError("That folder path is not valid.")
    text = text.strip("/")
    return text + "/" if text else ""


_TOP = "\U0010ffff"      # sorts after any character a path can hold


def _bounds(prefix: str) -> tuple[str, str]:
    """Half-open ``rel_path`` range holding exactly the entries under ``prefix``.

    A range, not LIKE, so the ``(scope, rel_path)`` index can serve it.
    """
    return prefix, prefix + _TOP


def page(conn: sqlite3.Connection, table: str, scope_sql: str, scope_args: list,
         path: str, cursor: tuple[str, int | str] | None = None, limit: int = PAGE,
         ) -> tuple[list[dict], list[str], tuple[str, int | str] | None]:
    """One page of one folder level: (directories, content keys of files, next cursor).

    Directories come first (``("d", offset)`` cursor), then files in path order
    (``("f", last_name)`` keyset cursor). A file page reads the index from just
    past the last name served, so its work does not grow with the folder (#6301).
    """
    prefix = clean_path(path)
    low, high = _bounds(prefix)
    rest = f"substr(rel_path, {len(prefix) + 1})"
    dirs: list[dict] = []
    room = limit
    after = ""
    if cursor is None or cursor[0] == "d":
        offset = int(cursor[1]) if cursor else 0
        rows = conn.execute(
            f"SELECT seg, COUNT(*) FROM (SELECT substr({rest}, 1, instr({rest}, '/') - 1) AS seg"
            f" FROM {table} WHERE {scope_sql} AND rel_path >= ? AND rel_path < ?"
            f" AND instr({rest}, '/') > 1) GROUP BY seg ORDER BY seg LIMIT ? OFFSET ?",
            [*scope_args, low, high, limit + 1, offset]).fetchall()
        dirs = [{"name": seg, "count": count} for seg, count in rows[:limit]]
        if len(rows) > limit:
            return dirs, [], ("d", offset + limit)
        room = limit - len(dirs)
    else:
        after = str(cursor[1])
    start, comparison = (prefix + after, ">") if after else (low, ">=")
    rows = conn.execute(
        f"SELECT {rest}, content_key FROM {table} WHERE {scope_sql} AND rel_path {comparison} ?"
        f" AND rel_path < ? AND instr({rest}, '/') = 0 AND {rest} != '' ORDER BY rel_path LIMIT ?",
        [*scope_args, start, high, room + 1]).fetchall()
    served = rows[:room]
    more = ("f", served[-1][0]) if len(rows) > room and served else (("f", "") if len(rows) > room else None)
    return dirs, [key for _name, key in served], more


def rows_for(conn: sqlite3.Connection, source: search_engine.Source, scope_sql: str,
             scope_args: list, keys: list[str]) -> list[dict]:
    if not keys:
        return []
    marks = ",".join("?" * len(keys))
    cur = conn.execute(
        f"SELECT {source.select} FROM {source.table} e WHERE {scope_sql}"
        f" AND e.content_key IN ({marks}) ORDER BY e.sort_title", [*scope_args, *keys])
    return [dict(zip(source.cols, row)) for row in cur.fetchall()]


def folder_summaries(conn: sqlite3.Connection, table: str, where: str, args: list,
                     label_col: str) -> list[dict]:
    rows = conn.execute(
        f"SELECT {label_col}, COUNT(*) FROM {table} WHERE {where} GROUP BY {label_col} "
        f"ORDER BY {label_col}", args).fetchall()
    return [{"label": label, "count": count} for label, count in rows if label]
