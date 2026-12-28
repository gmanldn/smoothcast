"""House-wide search: local index + peer replicas + live fan-out (issue #412).

Cached results (local and replicas) are returned immediately; origins whose
replica is missing or past its soft TTL are asked live with a short deadline
and their late hits stream in. See docs/MESH_SEARCH.md section 4.
"""
from __future__ import annotations

import base64
import binascii
from concurrent.futures import FIRST_COMPLETED, Future, wait
import threading
import time
from typing import Callable, Iterator

import library_replication
import search_engine
import task_runtime

FANOUT_DEADLINE = 0.3
MAX_MERGE = 300
MAX_FANOUT_TASKS = 16  # one full replica roster across concurrent queries


def _copy(origin: str, info: dict) -> dict:
    state = info.get("state", "stale")
    online = origin == "local" or state in ("fresh", "stale")
    copy = {"origin": origin, "origin_name": info.get("name", ""), "online": online}
    if not online and info.get("last_seen_at"):
        copy["last_seen"] = info["last_seen_at"]
    return copy


def merge(local_rows: list[dict], replica_rows: list[dict], origins: dict[str, dict]) -> list[dict]:
    """Dedupe by content_key, collect every copy, rank online results first."""
    merged: dict[str, dict] = {}
    rank = 0
    for origin, rows in (("local", local_rows), ("", replica_rows)):
        for row in rows:
            rank += 1
            source = origin or row.get("origin_id", "")
            info = {"name": "This computer", "state": "fresh"} if source == "local" else \
                origins.get(source, {"name": "", "state": "offline"})
            entry = merged.get(row["content_key"])
            if entry is None:
                entry = merged[row["content_key"]] = {**row, "copies": [], "_rank": rank}
            if all(c["origin"] != source for c in entry["copies"]):
                entry["copies"].append(_copy(source, info))
            entry["_rank"] = min(entry["_rank"], rank)
    out = []
    for entry in merged.values():
        entry["copies"].sort(key=lambda c: (not c["online"], c["origin"] != "local", c["origin"]))
        entry["_online"] = any(c["online"] for c in entry["copies"])
        out.append(entry)
    out.sort(key=lambda e: (not e["_online"], e["_rank"], str(e.get("sort_title") or ""), e["content_key"]))
    for entry in out:
        entry.pop("_rank", None)
        entry.pop("_online", None)
    return out


class FederatedSearch:
    def __init__(self, local: Callable[[str, int], list[dict]],
                 replicas: Callable[[str, int], list[dict]],
                 origins: Callable[[], dict[str, dict]],
                 fetch: Callable[[str, str, dict], tuple[int, dict]], *,
                 clock: Callable[[], float] = time.monotonic,
                 deadline: float = FANOUT_DEADLINE) -> None:
        self.local, self.replicas, self.origins = local, replicas, origins
        self.fetch, self.clock, self.deadline = fetch, clock, deadline
        self._runtime = task_runtime.shared()
        self._active: dict[task_runtime.Scope, set[Future]] = {}
        self._lock = threading.Lock()
        self._closed = False
        self._fanout_slots = threading.BoundedSemaphore(MAX_FANOUT_TASKS)

    def close(self) -> None:
        """Cancel this service's pending live queries without stopping shared work."""
        with self._lock:
            self._closed = True
            active = tuple(self._active.items())
        for scope, _futures in active:
            scope.cancel()

    def _submit(self, targets: list[str], text: str, limit: int,
                timeout: float) -> tuple[task_runtime.Scope | None, dict[Future, str]]:
        with self._lock:
            if self._closed:
                return None, {}
            scope = self._runtime.scope(deadline=max(0.01, timeout))
            futures: dict[Future, str] = {}
            self._active[scope] = set()
            for origin_id in targets:
                if not self._fanout_slots.acquire(blocking=False):
                    break

                def work(_scope: task_runtime.Scope, oid: str = origin_id) -> list[dict] | None:
                    return self._ask(oid, text, limit)

                try:
                    future = self._runtime.submit("mesh_search", scope, work)
                except BaseException:  # noqa: BLE001 - release slot then re-raise
                    self._fanout_slots.release()
                    scope.cancel()
                    self._active.pop(scope, None)
                    raise
                if future is None:
                    self._fanout_slots.release()
                    continue
                futures[future] = origin_id
                self._active[scope].add(future)
                # The slot covers queued work as well as running I/O. Do not
                # release it when a caller's deadline expires.
                future.add_done_callback(lambda _future: self._fanout_slots.release())
            return scope, futures

    def _finish(self, scope: task_runtime.Scope | None,
                futures: dict[Future, str]) -> None:
        # Cancelling a queued Future marks it done before the executor
        # removes its work item. Cancel the scope instead, so admission stays
        # held until the runtime actually dequeues and skips expired work.
        if scope is not None:
            scope.cancel()
            with self._lock:
                self._active.pop(scope, None)

    def _targets(self, origins: dict[str, dict]) -> list[str]:
        return [oid for oid, info in origins.items()
                if info.get("state") != "offline"
                and (info.get("state") == "stale" or info.get("last_synced_at") is None)]

    def _cached(self, text: str, limit: int) -> tuple[list[dict], dict[str, dict]]:
        origins = self.origins()
        rows = merge(self.local(text, MAX_MERGE), self.replicas(text, MAX_MERGE), origins)
        return rows, origins

    def _ask(self, origin_id: str, text: str, limit: int) -> list[dict] | None:
        # Enforce the same page limit at the peer boundary, before validating
        # or merging replies. A peer may ignore the requested limit.
        try:
            limit = max(1, min(int(limit), 100))
        except (TypeError, ValueError, OverflowError):
            limit = 50
        status, body = self.fetch(origin_id, "/mesh/library/search", {"q": text, "limit": limit})
        if status != 200 or not isinstance(body, dict):
            return None
        entries = body.get("entries")
        return [{**e, "origin_id": origin_id} for e in entries[:limit]
                if library_replication.validate_entry(e)] \
            if isinstance(entries, list) else None

    def _page(self, rows: list[dict], limit: int, cursor: str | None, pending: list[str],
              partial: bool, text: str) -> dict:
        try:
            limit = max(1, min(int(limit), 100))
        except (TypeError, ValueError, OverflowError):
            limit = 50
        # The cursor is an untrusted HTTP parameter. Reject negative indices,
        # noncanonical encodings, arbitrarily long integers and offsets beyond
        # the current result set; Python's negative slices repeat old items.
        offset = 0
        if isinstance(cursor, str) and 0 < len(cursor) <= 16:
            try:
                raw = base64.b64decode(cursor, altchars=b"-_", validate=True)
                if (0 < len(raw) <= 5 and raw.isascii() and raw.isdigit()
                        and (raw == b"0" or not raw.startswith(b"0"))
                        and base64.urlsafe_b64encode(raw).decode() == cursor):
                    candidate = int(raw)
                    if candidate <= len(rows):
                        offset = candidate
            except (ValueError, UnicodeError, binascii.Error):
                pass
        page = rows[offset:offset + limit]
        more = len(rows) > offset + limit
        nxt = base64.urlsafe_b64encode(str(offset + limit).encode()).decode() if more else None
        return {"q": text[:200], "partial": partial or bool(pending), "pending_origins": pending,
                "groups": search_engine.group(page), "next": nxt}

    def search(self, text: str, limit: int = 50, cursor: str | None = None) -> dict:
        """Cached results plus whatever fan-out answers inside the deadline."""
        rows, origins = self._cached(text, limit)
        targets = self._targets(origins)
        pending: list[str] = []
        if targets:
            scope, futures = self._submit(targets, text, limit, self.deadline)
            try:
                done, not_done = wait(futures, timeout=self.deadline)
                extra: list[dict] = []
                checked = set()
                for future, origin in futures.items():
                    if future not in done:
                        continue
                    try:
                        answer = future.result()
                        if answer is not None:
                            extra += answer
                            checked.add(origin)
                    except Exception:  # noqa: BLE001 - a failed peer contributes nothing
                        pass
                # Admission refusal, cancellation, timeout and failed replies
                # are incomplete coverage, not a successful empty result.
                pending = [origin for origin in targets if origin not in checked]
                if extra:
                    rows = merge([r for r in rows if any(c["origin"] == "local" for c in r["copies"])],
                                 [*self._flatten(rows), *extra], origins)
            finally:
                self._finish(scope, futures)
        return self._page(rows, limit, cursor, pending, False, text)

    @staticmethod
    def _flatten(rows: list[dict]) -> list[dict]:
        """Replica-side rows of merged results, one per remote copy."""
        out = []
        for row in rows:
            for copy in row["copies"]:
                if copy["origin"] != "local":
                    out.append({**{k: v for k, v in row.items() if k != "copies"},
                                "origin_id": copy["origin"]})
        return out

    def stream(self, text: str, limit: int = 50) -> Iterator[tuple[str, dict]]:
        """Yield ('results'|'more'|'done', payload): cached first, then late origins."""
        rows, origins = self._cached(text, limit)
        targets = self._targets(origins)
        yield "results", self._page(rows, limit, None, list(targets), False, text)
        unresolved = set(targets)
        if targets:
            stream_deadline = max(self.deadline * 6, 1.5)
            scope, futures = self._submit(targets, text, limit, stream_deadline)
            try:
                end = self.clock() + stream_deadline
                remaining = dict(futures)
                while remaining and self.clock() < end:
                    done, _ = wait(remaining, timeout=0.05, return_when=FIRST_COMPLETED)
                    for future in done:
                        oid = remaining.pop(future)
                        try:
                            extra = future.result()
                        except Exception:  # noqa: BLE001 - a failed peer contributes nothing
                            extra = None
                        if extra is not None:
                            unresolved.discard(oid)
                        if extra:
                            rows = merge([r for r in rows if any(c["origin"] == "local" for c in r["copies"])],
                                         [*self._flatten(rows), *extra], origins)
                            yield "more", {**self._page(rows, limit, None, list(remaining.values()),
                                                        False, text), "origin": oid}
            finally:
                self._finish(scope, futures)
        yield "done", {"q": text[:200], "partial": bool(unresolved),
                       "unavailable_origins": [oid for oid in targets if oid in unresolved]}
