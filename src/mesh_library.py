"""Glue for house-wide library search (issues #411, #412).

``PeerFetcher`` talks to peers' ``/mesh/library/*`` routes over plain HTTP on
the trusted LAN; ``MeshLibrary`` keeps replicas current from live peer
discovery and exposes federated search to the portal.
"""
from __future__ import annotations

import functools
import zlib
from http.client import HTTPConnection
import json
from pathlib import Path
import threading
import time
from typing import Callable
from urllib.parse import urlencode, urlsplit

import cache_policy
import egress
import federated_search
import house_fetch
import lan_budget
import library_browse
import mesh_files
import mesh_subtitles
import paths
import pending_copies
import replica_manager
import replica_store
from sqlite_observe import metrics as db_metrics
import search_engine
import base64

TIMEOUT = 2.0
MAX_BODY = 16 * 1024 * 1024
MAX_DECOMPRESSED_BODY = 16 * 1024 * 1024


def _decompress_gzip_bounded(payload: bytes) -> bytes:
    """Expand concatenated gzip members without exceeding the metadata budget."""
    output = bytearray()
    pending = payload
    decoder = zlib.decompressobj(wbits=zlib.MAX_WBITS + 16)

    while True:
        budget = MAX_DECOMPRESSED_BODY + 1 - len(output)
        if budget <= 0:
            raise OSError("decompressed response too large")
        try:
            output.extend(decoder.decompress(pending, budget))
        except zlib.error as exc:
            raise OSError("invalid gzip response") from exc
        if len(output) > MAX_DECOMPRESSED_BODY:
            raise OSError("decompressed response too large")
        if decoder.unconsumed_tail:
            pending = decoder.unconsumed_tail
            continue
        if not decoder.eof:
            raise OSError("incomplete gzip response")
        pending = decoder.unused_data
        if not pending:
            return bytes(output)
        decoder = zlib.decompressobj(wbits=zlib.MAX_WBITS + 16)


class PeerFetcher:
    """Resolve peer ids to LAN URLs and fetch their library pages."""

    def __init__(self) -> None:
        self._urls: dict[str, str] = {}
        self._lock = threading.Lock()

    def set_peers(self, peers: list[dict]) -> None:
        with self._lock:
            self._urls = {p["id"]: p["url"] for p in peers
                          if isinstance(p, dict) and p.get("compatible", True)
                          and isinstance(p.get("id"), str) and isinstance(p.get("url"), str)}

    def url_of(self, origin_id: str) -> str | None:
        with self._lock:
            return self._urls.get(origin_id)

    def has_address(self, address: str) -> bool:
        """Whether one of the mesh's computers is at this address now."""
        with self._lock:
            return address.removeprefix("::ffff:") in {urlsplit(url).hostname for url in self._urls.values()}

    def __call__(self, origin_id: str, path: str, params: dict) -> tuple[int, dict]:
        with self._lock:
            url = self._urls.get(origin_id)
        if url is None:
            raise OSError("unknown peer")
        parts = urlsplit(url)
        host = parts.hostname or ""
        egress.check_url(url, schemes=("http",), allow_lan=True, allow_loopback=True,
                         allow_public=False)  # EgressDenied is an OSError: not on the home LAN
        conn = HTTPConnection(host, parts.port or 80, timeout=TIMEOUT)
        try:
            conn.request("GET", f"{path}?{urlencode(params)}",
                         headers={"Host": f"{host}:{parts.port}",
                                  "Accept-Encoding": "gzip"})
            reply = conn.getresponse()
            raw = reply.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise OSError("response too large")
            if reply.getheader("Content-Encoding") == "gzip":
                raw = _decompress_gzip_bounded(raw)
            data = json.loads(raw.decode("utf-8")) if raw else {}
            return reply.status, data if isinstance(data, dict) else {}
        except (ValueError, EOFError, RecursionError) as exc:  # deep nesting overflows the parser
            raise OSError(str(exc)) from exc
        finally:
            conn.close()


def _held_with(path: str, keep: set[str] | Callable[[], set[str] | None] | None) -> set[str] | None:
    """What is in use now, always counting the copy just made; None when that is unknown."""
    known = keep() if callable(keep) else keep or set()
    return None if known is None else {path, *known}


class MeshLibrary:
    def __init__(self, indexer, *, store: replica_store.ReplicaStore | None = None,
                 fetcher: PeerFetcher | None = None,
                 busy: Callable[[], bool] = lambda: False,
                 clock: Callable[[], float] = time.time,
                 budget: lan_budget.SharedBudget | None = None) -> None:
        self.indexer = indexer
        self.store = store or replica_store.ReplicaStore()
        self.fetcher = fetcher or PeerFetcher()
        # Optional shared per-interface budget; None leaves background copies
        # unpaced (the pre-#1243 behaviour) until a caller supplies one.
        self._budget = budget
        self.manager = replica_manager.ReplicaManager(
            self.store, self.fetcher, clock=clock, busy=busy)
        self.search_service = federated_search.FederatedSearch(
            self._local_rows, self._replica_rows, self._origins, self.fetcher)
        self.files = mesh_files.MeshFiles(indexer.resolve_path, self._peers_with, self.fetcher.url_of)
        self.subtitles = mesh_subtitles.SharedSubtitles(indexer.resolve_path, self.fetcher.has_address)
        self._poll_times: dict[str, float] = {}
        self._clock = clock
        self._cache_over = False  # said once in the log until the cache fits again
        self._lock = self.store.lock

    # -- sources for federated search ------------------------------------
    def _local_rows(self, text: str, limit: int) -> list[dict]:
        with self.indexer._lock:
            rows, _p = search_engine.run(self.indexer._conn, text, limit)
        return rows

    def _replica_rows(self, text: str, limit: int) -> list[dict]:
        with db_metrics.operation("replica_search", self._lock):
            rows, _p = search_engine.run(self.store.conn, text, limit,
                                         source=search_engine.REPLICA)
        return rows

    def _origins(self) -> dict[str, dict]:
        with self._lock:
            return {o["origin_id"]: o for o in self.store.origins()}

    def playlist(self, text: object, hint: str = "") -> dict:
        """A visitor's playlist file matched to this computer's shared folders (#8199)."""
        import playlist_match
        shared = [f.id for f in self.indexer._folders if f.shared]
        with self.indexer._lock:
            return playlist_match.match(self.indexer._conn, shared, text, hint)

    def recent(self, now: float | None = None) -> dict:
        """Recently added on this computer, from its shared folders only (#9329)."""
        import library_recent
        shared = [f.id for f in self.indexer._folders if f.shared]
        with self.indexer._lock:
            found = library_recent.rows(self.indexer._conn, shared, time.time() if now is None else now)
        return {"days": library_recent.DAYS, "items": library_recent.items(found)}

    # -- browsing "Libraries on the network" ------------------------------
    def libraries(self) -> dict:
        shared = [f for f in self.indexer._folders if f.shared]
        with self.indexer._lock:
            counts = dict(self.indexer._conn.execute(
                "SELECT folder_id, COUNT(*) FROM entries GROUP BY folder_id").fetchall())
        origins = [{"id": "local", "name": "This computer", "online": True,
                    "folders": [{"label": f.label, "kind": f.kind, "count": counts.get(f.id, 0)}
                                for f in shared]}]
        with self._lock:
            for origin in self.store.origins():
                folders = library_browse.folder_summaries(
                    self.store.conn, "rentries", "origin_id = ?", [origin["origin_id"]], "folder_label")
                origins.append({"id": origin["origin_id"], "name": origin["name"] or "Another computer",
                                "online": origin["state"] in ("fresh", "stale"), "folders": folders})
        return {"origins": origins}

    def browse(self, origin: str, folder: str, path: str = "", cursor: str | None = None,
               limit: int = library_browse.PAGE) -> dict | None:
        """One level of a shared folder, or None if the origin/folder is unknown."""
        limit = max(1, min(int(limit), library_browse.PAGE))
        position: tuple[str, int | str] | None = None
        if cursor:
            try:
                text = base64.urlsafe_b64decode(cursor.encode()).decode()
            except (ValueError, UnicodeError):
                text = ""
            # The cursor is client-controlled: "d<digits>" (directory offset, SQLite range)
            # or "f<name>" (the last file served); anything else restarts at the top.
            if text[:1] == "d" and text[1:].isascii() and text[1:].isdigit() and len(text) <= 10:
                position = ("d", int(text[1:]))
            elif text[:1] == "f" and len(text) <= library_browse.MAX_PATH + 1 and "\x00" not in text:
                position = ("f", text[1:])
        if origin == "local":
            match = next((f for f in self.indexer._folders if f.shared and f.label == folder), None)
            if match is None:
                return None
            conn, lock = self.indexer._conn, self.indexer._lock
            table, scope, args = "entries", "folder_id = ?", [match.id]
            pinned = "+folder_id = ?"
            source = search_engine.LOCAL
            copies = [{"origin": "local", "origin_name": "This computer", "online": True}]
        else:
            info = self._origins().get(origin)
            if info is None:
                return None
            conn, lock = self.store.conn, self._lock
            table, scope, args = "rentries", "origin_id = ? AND folder_label = ?", [origin, folder]
            pinned = "origin_id = ? AND +folder_label = ?"
            source = search_engine.REPLICA
            copies = [federated_search._copy(origin, info)]
        with lock:
            dirs, keys, more = library_browse.page(conn, table, scope, args, path, position, limit)
            # Unary plus: fetch the page's keys by primary key, never by walking the folder.
            rows = library_browse.rows_for(conn, source, pinned, args, keys)
        items = [search_engine._item({**row, "copies": copies}) for row in rows]
        nxt = base64.urlsafe_b64encode(f"{more[0]}{more[1]}".encode()).decode() if more else None
        return {"origin": origin, "folder": folder, "path": library_browse.clean_path(path).rstrip("/"),
                "dirs": dirs, "items": items, "next": nxt}

    # -- the Media pane's pooled listing (#2093) ---------------------------
    POOL_PAGE = 120
    POOL_MAX_OFFSET = 20000
    _POOL_COLS = "content_key, kind, title, sort_title, artist, album, show, duration, size"

    def pool(self, kind: str | None = None, offset: int = 0, limit: int = POOL_PAGE,
             text: str = "") -> dict:
        """Every shared file known on this computer or a peer replica, by title.

        One row per content key with every copy that holds it, online or not.
        Read-only and bounded; titles and relative facts only, never a path.
        """
        limit = max(1, min(int(limit), self.POOL_PAGE))
        offset = max(0, min(int(offset), self.POOL_MAX_OFFSET))
        want = offset + limit + 1
        where, args = [], []
        if kind in ("video", "music"):
            where.append("kind = ?")
            args.append(kind)
        needle = " ".join(str(text or "").split())[:80]
        if needle:
            where.append("title LIKE ? ESCAPE '\\'")
            args.append("%" + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        shared = [f for f in self.indexer._folders if f.shared]
        merged: dict[str, dict] = {}
        counts: dict[str, int] = {}

        def add(row, copy) -> None:
            key = row[0]
            item = merged.get(key)
            if item is None:
                item = merged[key] = {
                    "id": key, "kind": row[1], "title": row[2], "sort": row[3] or "",
                    "artist": row[4], "album": row[5], "show": row[6],
                    "duration": row[7], "size": row[8], "copies": []}
            item["copies"].append(copy)

        if shared:
            marks = ",".join("?" * len(shared))
            scope = [f"folder_id IN ({marks})", *where]
            scope_args = [f.id for f in shared] + args
            with self.indexer._lock:
                rows = self.indexer._conn.execute(
                    f"SELECT {self._POOL_COLS} FROM entries WHERE {' AND '.join(scope)} "
                    "ORDER BY sort_title LIMIT ?", [*scope_args, want]).fetchall()
                for found_kind, count in self.indexer._conn.execute(
                        f"SELECT kind, COUNT(*) FROM entries WHERE folder_id IN ({marks}) GROUP BY kind",
                        [f.id for f in shared]).fetchall():
                    counts[found_kind] = counts.get(found_kind, 0) + count
            for row in rows:
                add(row, {"origin": "local", "origin_name": "This computer", "online": True})
        origins = self._origins()
        with self._lock:
            rows = self.store.conn.execute(
                f"SELECT origin_id, {self._POOL_COLS} FROM rentries"
                + (f" WHERE {' AND '.join(where)}" if where else "")
                + " ORDER BY sort_title LIMIT ?", [*args, want]).fetchall()
            for found_kind, count in self.store.conn.execute(
                    "SELECT kind, COUNT(*) FROM rentries GROUP BY kind").fetchall():
                counts[found_kind] = counts.get(found_kind, 0) + count
        for row in rows:
            info = origins.get(row[0])
            if info is not None:
                add(row[1:], federated_search._copy(row[0], info))
        ordered = sorted(merged.values(), key=lambda item: (item["sort"].casefold(), item["id"]))
        page = ordered[offset:offset + limit]
        for item in page:
            del item["sort"]
        return {"items": page, "counts": counts,
                "next": offset + limit if len(ordered) > offset + limit else None}

    def known_copy(self, key: str) -> dict | None:
        """Title and holder of a replicated item, whether or not its computer is online."""
        with db_metrics.operation("replica_holders", self._lock):
            row = self.store.conn.execute(
                # Drive the existing composite PK from the bounded origin roster.
                # CROSS JOIN prevents SQLite choosing a full replica-table scan.
                "SELECT r.title, r.origin_id, o.name FROM origins o CROSS JOIN rentries r "
                "ON o.origin_id = r.origin_id WHERE r.content_key = ? "
                "ORDER BY o.last_seen_at DESC LIMIT 1", (key,)).fetchone()
        if row is None:
            return None
        return {"title": row[0], "origin": row[1], "origin_name": row[2] or "Another computer"}

    @property
    def cache_dir(self) -> Path:
        return paths.legacy_cache_dir() / "house"

    def remote_sources(self, key: str) -> list[dict]:
        """Every online peer that holds ``key``, best first (for failover)."""
        found = []
        for origin in self._peers_with(key):
            url = self.fetcher.url_of(origin)
            if not url:
                continue
            with self._lock:
                row = self.store.conn.execute(
                    "SELECT title, rel_path, duration FROM rentries WHERE origin_id=? AND content_key=?",
                    (origin, key)).fetchone()
                info = self.store.origin(origin) or {}
            if row:
                found.append({"origin": origin, "name": info.get("name", "") or "another computer",
                              "url": url, "title": row[0], "suffix": Path(row[1] or "").suffix,
                              "duration": row[2]})
        return found

    def computer_name(self, origin: str) -> str:
        """The name a person knows that computer by, or "" when it has none."""
        with self._lock:
            return (self.store.origin(origin) or {}).get("name") or ""

    def computers_with(self, key: str) -> list[str]:
        """Where the online computers are that hold this film, best first."""
        return [url for origin in self._peers_with(key) if (url := self.fetcher.url_of(origin))]

    def remote_source(self, key: str) -> dict | None:
        sources = self.remote_sources(key)
        return sources[0] if sources else None

    def fetch_remote(self, key: str, source: dict, cancelled: Callable[[], bool] = lambda: False,
                     budget_gb: float | None = None,
                     keep: set[str] | Callable[[], set[str] | None] | None = None,
                     progress: Callable[[int | None, int | None, str], None] | None = None,
                     *, destination_suffix: str | None = None) -> Path:
        """Copy the file into the house cache (verified), trying other computers on failure.

        When a shared :class:`lan_budget.SharedBudget` was supplied, each socket
        read is admitted against the interface credit so a bulk copy cannot
        starve control or playback on a saturated link.
        """
        candidates = [source] + [s for s in self.remote_sources(key) if s["origin"] != source["origin"]]
        failure: house_fetch.FetchError | None = None
        admit = self._budget.admit if self._budget is not None else None
        arriving = pending_copies.keep_alive(self.cache_dir, key)

        def received(have: int, total: int) -> None:
            arriving()
            if progress is not None:
                progress(have, total, name)

        for candidate in candidates:
            try:
                name = candidate.get("name") or "another computer"
                if progress is not None:
                    progress(None, None, name)
                path = house_fetch.fetch(candidate["url"], key, self.cache_dir,
                                         suffix=destination_suffix if destination_suffix is not None else candidate["suffix"],
                                         cancelled=cancelled,
                                         admit_read=admit,
                                         progress=received)
            except house_fetch.FetchError as exc:
                if cancelled():
                    raise
                failure = exc
                continue
            # The Mesh cache size setting bounds the folder unless a caller overrides it.
            budget = (cache_policy.configured_mesh_cache_bytes() if budget_gb is None
                      else int(budget_gb * 1024 ** 3))
            house_fetch.evict(self.cache_dir, budget, keep=functools.partial(_held_with, str(path), keep),
                              over=self._note_over)
            return path
        raise failure or house_fetch.FetchError("No computer has that file right now.")

    def _note_over(self, over: bool) -> None:
        if over and not self._cache_over:
            import error_log
            error_log.log("The cache of copies from other computers is over its size limit. The rest was kept "
                          "because it is in use, or because SmoothCast could not tell whether it is.",
                          code="network.mesh_cleanup_failed")
        self._cache_over = over

    def _peers_with(self, key: str) -> list[str]:
        """Online peers whose replica holds this content key, best first."""
        with db_metrics.operation("replica_holders", self._lock):
            rows = self.store.conn.execute(
                "SELECT r.origin_id FROM origins o CROSS JOIN rentries r ON o.origin_id=r.origin_id "
                "WHERE r.content_key=? AND o.state IN ('fresh','stale') "
                "ORDER BY o.last_seen_at DESC", (key,)).fetchall()
        return [r[0] for r in rows]

    # -- peers ------------------------------------------------------------
    def observe_peers(self, peers: list[dict]) -> None:
        """Called with the live peer snapshot (about once a second)."""
        self.fetcher.set_peers(peers)
        now = self._clock()
        for peer in peers:
            pid = peer.get("id")
            if not isinstance(pid, str) or not peer.get("compatible", True):
                continue
            with self._lock:
                self.store.touch_origin(pid, str(peer.get("name", "")), now)
                # With the manager's 10 s tick this stays inside the 30 s one-library budget (#9317).
                due = now - self._poll_times.get(pid, 0.0) >= 10.0
                if due:
                    self._poll_times[pid] = now
            if due:
                try:
                    status, gen = self.fetcher(pid, "/mesh/library/generation", {})
                except OSError:
                    continue
                if status == 200:
                    self.manager.on_peer_seen(pid, str(peer.get("name", "")), gen)

    # -- service ----------------------------------------------------------
    def start(self) -> None:
        self.manager.start()

    def stop(self) -> None:
        self.manager.stop()
        self.search_service.close()
        with self._lock:
            try:
                self.store.close()
            except Exception:  # noqa: BLE001 - best-effort close
                pass
