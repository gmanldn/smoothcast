"""Local full-text search over the library index (issue #409).

FTS5 (diacritic-insensitive) with a trigram fallback for substrings and typos,
BM25 ranking with deterministic boosts, and grouped results.
"""
from __future__ import annotations

import base64
import binascii
import sqlite3
import time

import search_query

DEADLINE = 0.25
PROGRESS_OPS = 10000
COLS = ("content_key", "kind", "title", "sort_title", "year", "show", "season", "episode",
        "artist", "album", "duration", "disc", "track", "folder_id")
REPLICA_COLS = (*COLS[:-1], "origin_id", "folder_label", "rel_path")


class Source:
    """Which tables a query runs against (local index or peer replicas)."""

    def __init__(self, table: str, fts: str, tri: str, cols: tuple[str, ...]) -> None:
        self.table, self.fts, self.tri, self.cols = table, fts, tri, cols
        self.select = ", ".join(f"e.{c}" for c in cols)


LOCAL = Source("entries", "entries_fts", "entries_tri", COLS)
REPLICA = Source("rentries", "rentries_fts", "rentries_tri", REPLICA_COLS)
SELECT = LOCAL.select

_TEXT = ("title", "show", "artist", "album", "album_artist", "genre")


def _fold(expr: str) -> str:
    """SQL twin of search_query's letter folding (Æ->ae, Ł->l ...): FTS5 cannot decompose these."""
    for src, dst in search_query.FOLDS:
        for ch in {src, src.upper()}:
            expr = f"replace({expr},'{ch}','{dst}')"
    return expr


def _schema() -> str:
    cols = ", ".join(_TEXT)
    view = ", ".join(f"{_fold(c)} AS {c}" for c in _TEXT)

    def values(row: str) -> str:
        return ",".join(_fold(f"{row}.{c}") for c in _TEXT)
    return f"""
PRAGMA recursive_triggers=ON;
CREATE VIEW IF NOT EXISTS entries_fold AS
  SELECT rowid AS id, {view}, {_fold('sort_title')} AS sort_title FROM entries;
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
    {cols}, content='entries_fold', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS entries_tri USING fts5(
    sort_title, content='entries_fold', content_rowid='id', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
  INSERT INTO entries_fts(rowid,{cols}) VALUES(new.rowid,{values('new')});
  INSERT INTO entries_tri(rowid,sort_title) VALUES(new.rowid,{_fold('new.sort_title')});
END;
CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
  INSERT INTO entries_fts(entries_fts,rowid,{cols}) VALUES('delete',old.rowid,{values('old')});
  INSERT INTO entries_tri(entries_tri,rowid,sort_title)
    VALUES('delete',old.rowid,{_fold('old.sort_title')});
END;
"""


INDEXES = "CREATE INDEX IF NOT EXISTS entries_kind_year ON entries(kind, year, sort_title);"


def ensure_schema(conn: sqlite3.Connection) -> None:
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name='entries_fts'").fetchone()
    fresh = row is None or "entries_fold" not in row[0]
    if row is not None and fresh:  # pre-folding index: rebuild it from the folded view
        conn.executescript("DROP TRIGGER IF EXISTS entries_ai; DROP TRIGGER IF EXISTS entries_ad;"
                           "DROP TABLE entries_fts; DROP TABLE IF EXISTS entries_tri;")
    conn.executescript(_schema() + INDEXES)
    if fresh:
        conn.execute("INSERT INTO entries_fts(entries_fts) VALUES('rebuild')")
        conn.execute("INSERT INTO entries_tri(entries_tri) VALUES('rebuild')")
    conn.commit()


def _filter_sql(filters: dict[str, str]) -> tuple[str, list]:
    clauses: list[str] = []
    args: list = []
    kind = filters.get("kind")
    if kind in ("music", "video", "photo", "book", "audiobook"):
        # Recognise explicit book formats even on indexes with no such rows.
        # An unsupported local document index must not turn a filter into All.
        clauses.append("e.kind=?")
        args.append(kind)
    elif kind == "film":
        clauses.append("e.kind='video' AND e.show IS NULL")
    elif kind == "show":
        clauses.append("e.kind='video' AND e.show IS NOT NULL")
    show = filters.get("show")
    if show:
        # One show's episodes, by the exact name the Shows group listed (#9328).
        clauses.append("e.show IS NOT NULL AND replace(e.show, '\"', '') = ?")
        args.append(show)
    years = search_query.year_range(filters.get("year", ""))
    if years:
        clauses.append("e.year BETWEEN ? AND ?")
        args += list(years)
    return ("".join(f" AND ({c})" for c in clauses), args)


def _short_cjk(text: str) -> bool:
    compact = text.replace(" ", "")
    return 2 <= len(compact) < 3 and any(
        "\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7af"
        for ch in compact)


def run(conn: sqlite3.Connection, text: object, limit: int = 50, offset: int = 0,
        *, deadline: float = DEADLINE, clock=time.monotonic,
        source: Source = LOCAL) -> tuple[list[dict], bool]:
    """Return (rows ranked best first, partial)."""
    query = search_query.parse(text)
    extra, args = _filter_sql(query.filters)

    def _row(values) -> dict:
        return dict(zip(source.cols, values))
    select, table, fts, tri = source.select, source.table, source.fts, source.tri
    column_terms = []
    for column in ("artist", "album"):
        words = search_query.parse(query.filters.get(column, "")).terms
        if words:
            column_terms.append(f'{column} : "{" ".join(words)}"')
    stop = clock() + deadline
    conn.set_progress_handler(lambda: 1 if clock() > stop else 0, PROGRESS_OPS)
    rows: list[tuple[float, dict]] = []
    try:
        if query.terms or column_terms:
            match = " ".join([search_query.fts_expression(query.terms), *column_terms]).strip()
            for r in conn.execute(
                    f"SELECT {select}, bm25({fts},10,6,6,5,4,1) FROM {fts} "
                    f"JOIN {table} e ON e.rowid={fts}.rowid "
                    f"WHERE {fts} MATCH ?{extra} LIMIT 500", [match, *args]):
                rows.append((r[-1], _row(r[:-1])))
            # Typo tolerance only for loose text: an artist:/album: filter means exact intent.
            if (query.terms and not column_terms and len(rows) < 5
                    and len(query.text.replace(" ", "")) >= 3):
                have = {row["content_key"] for _s, row in rows}
                grams = sorted(search_query.trigrams(query.text))
                if grams:
                    expr = " OR ".join(f'"{g}"' for g in grams)
                    for r in conn.execute(
                            f"SELECT {select}, bm25({tri}) FROM {tri} "
                            f"JOIN {table} e ON e.rowid={tri}.rowid "
                            f"WHERE {tri} MATCH ?{extra} LIMIT 200", [expr, *args]):
                        row = _row(r[:-1])
                        if row["content_key"] in have:
                            continue
                        overlap = len(set(grams) & search_query.trigrams(row["sort_title"]))
                        if overlap / len(grams) >= 0.5:
                            rows.append((10.0 + r[-1], row))
            elif (query.terms and not column_terms and len(rows) < 5
                    and _short_cjk(query.text)):
                # Trigram needs 3 characters; CJK words are often two, mid-title.
                have = {row["content_key"] for _s, row in rows}
                like = "%" + query.text.replace(" ", "").replace("\\", "\\\\").replace(
                    "%", "\\%").replace("_", "\\_") + "%"
                for r in conn.execute(
                        f"SELECT {select} FROM {table} e WHERE e.sort_title LIKE ? "
                        f"ESCAPE '\\'{extra} LIMIT 200", [like, *args]):
                    row = _row(r)
                    if row["content_key"] not in have:
                        rows.append((10.0, row))
        elif query.filters.get("show"):
            # A show page reads in viewing order, and pages on from there.
            found = conn.execute(
                f"SELECT {select} FROM {table} e WHERE 1=1{extra} ORDER BY e.season IS NULL, e.season, "
                "e.episode IS NULL, e.episode, e.sort_title, e.content_key LIMIT ? OFFSET ?",
                [*args, limit + 1, offset]).fetchall()
            return [_row(r) for r in found], False
        elif query.filters:
            for r in conn.execute(
                    f"SELECT {select} FROM {table} e WHERE 1=1{extra} "
                    "ORDER BY e.sort_title LIMIT 500", args):
                rows.append((0.0, _row(r)))
        else:
            return [], False
    except sqlite3.OperationalError:
        return [], True
    finally:
        conn.set_progress_handler(None, 0)
    typed = query.text
    scored = []
    for score, row in rows:
        title = search_query.normalise(row["title"])
        if typed and title == typed:
            score -= 5
        elif typed and title.startswith(typed):
            score -= 3
        scored.append((score, row["sort_title"], row["content_key"], row))
    scored.sort(key=lambda t: t[:3])
    return [t[3] for t in scored][offset:offset + limit + 1], False


def _item(row: dict) -> dict:
    return {"id": row["content_key"], "title": row["title"], "kind": row["kind"],
            "year": row["year"], "artist": row["artist"], "album": row["album"],
            "duration": row["duration"], "show": row["show"],
            "season": row["season"], "episode": row["episode"],
            "disc": row.get("disc"), "track": row.get("track"),       # absent from an older computer's rows
            "copies": row.get("copies") or [{"origin": "local", "online": True}]}


_BLANK = {c: None for c in (*REPLICA_COLS, "sort_title")}


def episode_order(item: dict) -> tuple:
    """Viewing order: season, then episode; specials (season 0) and unnumbered rows last."""
    season, episode = item.get("season"), item.get("episode")
    return (season is None, season == 0, season or 0, episode is None, episode or 0, str(item.get("title") or ""))


def track_order(item: dict) -> tuple:
    """Playing order on an album: disc, then track; untagged songs last, by title."""
    disc, track = item.get("disc"), item.get("track")
    return (disc or 1, track is None, track or 0, str(item.get("title") or "").casefold())


def group(rows: list[dict]) -> list[dict]:
    rows = [{**_BLANK, **row} for row in rows]  # peers may omit optional fields
    films, songs, other = [], [], []
    episodes: list[dict] = []
    shows: dict[str, dict] = {}
    artists: dict[str, int] = {}
    albums: dict[tuple, int] = {}
    for row in rows:
        if row["kind"] == "music":
            songs.append(_item(row))
            if row["artist"]:
                artists[row["artist"]] = artists.get(row["artist"], 0) + 1
            if row["album"]:
                key = (row["album"], row["artist"])
                albums[key] = albums.get(key, 0) + 1
        elif row["show"]:
            show = shows.setdefault(row["show"], {"id": "sh:" + row["show"].casefold(),
                                                   "name": row["show"], "count": 0, "episodes": []})
            show["count"] += 1
            episodes.append(_item(row))
            if len(show["episodes"]) < 3:
                show["episodes"].append(_item(row))
        elif row["kind"] == "video":
            films.append(_item(row))
        else:
            other.append(_item(row))
    groups = []
    if films:
        groups.append({"type": "films", "items": films})
    if shows:
        groups.append({"type": "shows", "items": list(shows.values())})
    if len(shows) == 1 and episodes:
        # One show in the results: list its episodes so each can be played or queued (#9328).
        episodes.sort(key=episode_order)
        groups.append({"type": "episodes", "show": next(iter(shows)), "items": episodes})
    if artists:
        groups.append({"type": "artists", "items": [
            {"id": "ar:" + a.casefold(), "name": a, "count": n}
            for a, n in sorted(artists.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]})
    if albums:
        groups.append({"type": "albums", "items": [
            {"id": "al:" + a.casefold(), "name": a, "artist": ar, "count": n}
            for (a, ar), n in sorted(albums.items(), key=lambda kv: (-kv[1], kv[0][0]))[:5]]})
    if songs:
        names = {str(s["album"]).casefold() for s in songs if s["album"]}
        if len(names) == 1 and all(s["album"] for s in songs):
            # Every song is from one album: list it in playing order so it can be queued whole (#9935).
            songs.sort(key=track_order)
            groups.append({"type": "songs", "album": songs[0]["album"], "items": songs})
        else:
            groups.append({"type": "songs", "items": songs})
    if other:
        groups.append({"type": "other", "items": other})
    return groups


def search(conn: sqlite3.Connection, text: object, limit: int = 50, cursor: str | None = None,
           **kwargs) -> dict:
    try:
        limit = max(1, min(int(limit), 100))
    except (TypeError, ValueError, OverflowError):
        limit = 50
    # The local fallback API receives the same untrusted cursor as federated
    # search. Do not accept signed/ambiguous offsets or unbounded integers.
    offset = 0
    if isinstance(cursor, str) and 0 < len(cursor) <= 16:
        try:
            raw = base64.b64decode(cursor, altchars=b"-_", validate=True)
            if (0 < len(raw) <= 6 and raw.isascii() and raw.isdigit()
                    and (raw == b"0" or not raw.startswith(b"0"))
                    and base64.urlsafe_b64encode(raw).decode() == cursor):
                candidate = int(raw)
                if candidate <= 200000:  # maximum indexed entries per node
                    offset = candidate
        except (ValueError, UnicodeError, binascii.Error):
            pass
    rows, partial = run(conn, text, limit, offset, **kwargs)
    # An expired cursor from a changed index must not strand a user on an
    # empty page; only retry when the search genuinely finished (not partial).
    if offset and not rows and not partial:
        offset = 0
        rows, partial = run(conn, text, limit, offset, **kwargs)
    more = len(rows) > limit
    page = rows[:limit]
    nxt = base64.urlsafe_b64encode(str(offset + limit).encode()).decode() if more else None
    return {"q": str(text)[:search_query.MAX_QUERY], "partial": partial,
            "groups": group(page), "next": nxt}
