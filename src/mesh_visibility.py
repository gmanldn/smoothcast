"""Target visibility: what every node sees and can reach (ticket #400, "M7").

Each node publishes the targets it currently sees (Cast, DLNA, SmoothCast,
browser screens) plus bounded reachability edges; every node derives a
``VisibilityMatrix`` (target x node, with freshness) from the replicated view.

**Observation never acts.** This module only *reads* what discovery already
found and, optionally, opens a bare TCP connection to a control port. It never
calls anything that launches, loads, stops or otherwise controls a receiver
(enforced by a static test). Peer-reported facts are *candidates*: the play path
verifies reachability and capability itself before any command (#355/#356).

Ages travel as relative milliseconds, quantised so an unchanged target does not
bump the record revision every refresh. GTK-free. Design: docs/MESH_DESIGN.md.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass
import random
import socket
from typing import Any

import mesh_model as mm
from mesh_ports import Clock, TimerHandle
from mesh_state import MeshView

READY_S = 30.0               # seen this recently -> ready
EXPIRE_S = 180.0             # not seen for this long -> removed from our record
AGE_QUANTUM_MS = 15_000
PROBE_INTERVAL_S = 15.0
REFRESH_S = 10.0
PROBE_CONCURRENCY = 2
PROBE_TIMEOUT_S = 2.0
EDGE_QUANTUM_MS = 5_000
TARGET_FRESH_MS = 15_000


@dataclass(frozen=True)
class Discovered:
    """One target as reported by the existing Cast/DLNA/screen discovery."""

    id: str
    kind: str
    name: str
    last_seen: float                  # on the injected clock's monotonic scale
    model: str = ""
    formats: tuple[str, ...] = ()
    owner: str = ""                   # advisory: a node currently using it
    busy: bool = False
    probe: tuple[str, int] | None = None   # (address, control port) for reachability


ProbeResult = tuple[bool, int | None, str]            # ok, rtt_ms, failure reason
ProbeOutcome = ProbeResult | None  # None: no usable observation, not a failed connection
# A raised exception means admission failed; a prober that starts work must not raise.
Prober = Callable[[Discovered, Callable[[ProbeOutcome], None]], Future | None]


@dataclass
class _ProbeAttempt:
    item: Discovered
    future: Future | None = None


def probe_future_result(future: Future) -> ProbeOutcome:
    """Only called after terminal completion; cancellation is not reachability evidence."""
    try:
        return future.result()
    except Exception:  # noqa: BLE001 - failed or cancelled task has no usable observation
        return None


def connect_probe(address: str, port: int, timeout: float = PROBE_TIMEOUT_S) -> ProbeResult:
    """Blocking TCP connect and close: the only network action observation takes.

    Run it off the mesh loop (a worker); tests inject a fake instead.
    """
    import time
    started = time.monotonic()
    try:
        with socket.create_connection((address, port), timeout=timeout):
            pass
    except TimeoutError:
        return False, None, "timeout"
    except ConnectionRefusedError:
        return False, None, "refused"
    except OSError:
        return False, None, "no_route"
    return True, round((time.monotonic() - started) * 1000), ""


class LocalObserver:
    """Builds this node's ``targets``/``edges`` sections and publishes changes."""

    def __init__(self, *, clock: Clock, rng: random.Random,
                 source: Callable[[], Iterable[Discovered]],
                 publish: Callable[..., Any],
                 node_edges: Callable[[], Iterable[tuple[str, float]]] = lambda: (),
                 prober: Prober | None = None,
                 coalesce_s: float = 0.1) -> None:
        """*publish* is ``Replicator.update``; *node_edges* yields (node_id, age_s)."""
        self._clock = clock
        self._rng = rng
        self._source = source
        self._publish = publish
        self._node_edges = node_edges
        self._prober = prober
        self._coalesce = coalesce_s
        self._timer: TimerHandle | None = None
        self._probe_timer: TimerHandle | None = None
        self._tick_timer: TimerHandle | None = None
        self._edges: dict[str, mm.EdgeObservation] = {}
        self._probe_endpoints: dict[str, tuple[tuple[str, int], object]] = {}
        self._probing: dict[object, _ProbeAttempt] = {}
        self._probe_after = ""
        self._unreachable: set[str] = set()
        self._last: tuple[Any, ...] = ()
        self.refreshes = 0
        self.source_calls = 0
        self.probes_started = 0
        self._started = False
        self._closed = False

    def start(self) -> None:
        if self._started or self._closed:
            return
        self._started = True
        self.refresh()
        self._tick_timer = self._admit(self._tick_delay(), self._tick)
        if self._prober is not None and self._probe_timer is None:
            self._probe_timer = self._admit(
                PROBE_INTERVAL_S * (0.5 + self._rng.random()), self._probe_round)

    def _admit(self, delay: float, callback: Callable[[], None]) -> TimerHandle | None:
        timer = self._clock.call_later(delay, callback)
        # The production clock returns an already-cancelled handle on refusal.
        # Do not mistake that handle for future work.
        return None if getattr(timer, "cancelled", False) else timer

    def _tick_delay(self) -> float:
        return REFRESH_S * (0.8 + 0.4 * self._rng.random())

    def _tick(self) -> None:
        """Periodic refresh: ages cross the ready/stale/expiry thresholds on their own."""
        if self._tick_timer is not None:
            self._tick_timer.cancel()
            self._tick_timer = None
        if self._closed:
            return
        try:
            self.refresh()
        finally:
            # A failed refresh is retryable on the existing cadence.
            if not self._closed:
                self._tick_timer = self._admit(self._tick_delay(), self._tick)
                # Recover refused probe admission without another retry loop.
                if self._prober is not None and self._probe_timer is None:
                    self._probe_timer = self._admit(PROBE_INTERVAL_S, self._probe_round)

    def close(self) -> None:
        self._closed = True
        for timer in (self._timer, self._probe_timer, self._tick_timer):
            if timer is not None:
                timer.cancel()
        self._timer = self._probe_timer = self._tick_timer = None

    def changed(self) -> None:
        """Discovery saw an arrival/departure: refresh soon (bursts coalesce)."""
        if self._closed or self._timer is not None:
            return
        self._timer = self._admit(self._coalesce, self._coalesced)

    # -- building the record sections --------------------------------------
    def observations(self) -> tuple[mm.TargetObservation, ...]:
        now = self._clock.monotonic()
        self.source_calls += 1
        found: dict[str, mm.TargetObservation] = {}
        for item in self._inventory(now).values():
            age = max(0.0, now - item.last_seen)
            if item.id in self._unreachable:
                state = "unreachable"
            elif age > READY_S:
                state = "stale"
            elif item.busy:
                state = "busy"
            else:
                state = "ready"
            age_ms = 0 if state in {"ready", "busy"} else int(age * 1000) // AGE_QUANTUM_MS * AGE_QUANTUM_MS
            try:
                found[item.id] = mm.TargetObservation(
                    id=item.id, kind=item.kind,
                    name=mm.clean_text(item.name, mm.MAX_NAME, fallback="Unnamed"),
                    state=state, model=mm.clean_text(item.model, mm.MAX_MODEL),
                    formats=tuple(f for f in item.formats[:mm.MAX_FORMATS]
                                  if isinstance(f, str)),
                    age_ms=age_ms, owner=item.owner)
            except Exception:  # noqa: BLE001 - skip an unreadable record
                continue
        return tuple(sorted(found.values(), key=lambda t: t.id))[:mm.MAX_TARGETS]

    def edges(self) -> tuple[mm.EdgeObservation, ...]:
        out = dict(self._edges)
        for node_id, age_s in self._node_edges():
            quant = int(age_s * 1000) // EDGE_QUANTUM_MS * EDGE_QUANTUM_MS
            out["node:" + node_id] = mm.EdgeObservation("node", node_id, quant)
        return tuple(sorted(out.values(), key=lambda e: (e.peer_kind, e.peer)))[:mm.MAX_EDGES]

    def _coalesced(self) -> None:
        self.refresh()

    def refresh(self) -> bool:
        """Recompute sections; publish only if something meaningful changed."""
        if self._timer is not None:
            # A direct or periodic refresh subsumes the queued refresh.
            self._timer.cancel()
            self._timer = None
        if self._closed:
            return False
        targets, edges = self.observations(), self.edges()
        signature = (targets, edges)
        if signature == self._last:
            return False
        self._publish(targets=targets, edges=edges)
        self._last = signature
        self.refreshes += 1
        return True

    # -- passive reachability probes ------------------------------------------
    def _inventory(self, now: float) -> dict[str, Discovered]:
        items = {item.id: item for item in self._source() if now - item.last_seen <= EXPIRE_S}
        endpoints = {key: item.probe for key, item in items.items() if item.probe is not None}
        for key, (address, _) in list(self._probe_endpoints.items()):
            if endpoints.get(key) != address:
                del self._probe_endpoints[key]
                self._edges.pop(key, None)
                self._unreachable.discard(key)
        for key, address in endpoints.items():
            if key not in self._probe_endpoints:
                self._probe_endpoints[key] = (address, object())
        return items

    def _probe_round(self) -> None:
        if self._probe_timer is not None:
            # Manual refresh replaces the existing cadence, not a second
            # independent recurring chain.
            self._probe_timer.cancel()
            self._probe_timer = None
        if self._closed or self._prober is None:
            return
        try:
            # A bounded completion callback can be refused by the loop, or a
            # worker can expire before starting. Reap terminal futures on the
            # existing probe cadence, never release a slot for still-running I/O.
            for generation, attempt in tuple(self._probing.items()):
                if attempt.future is not None and attempt.future.done():
                    self._probed(attempt.item, generation, attempt,
                                 probe_future_result(attempt.future))
            slots = PROBE_CONCURRENCY - len(self._probing)
            if slots > 0:
                items = self._inventory(self._clock.monotonic())
                eligible = {key: generation for key, (_, generation) in self._probe_endpoints.items()
                            if generation not in self._probing}
                ids = sorted(eligible)
                # Resume after the last dispatched ID even if discovery reordered
                # the inventory or that receiver has since disappeared.
                start = bisect_right(ids, self._probe_after)
                for receiver_id in (ids[start:] + ids[:start])[:slots]:
                    self._probe_after = receiver_id
                    generation = eligible[receiver_id]
                    item = items[receiver_id]
                    attempt = _ProbeAttempt(item)
                    self._probing[generation] = attempt
                    self.probes_started += 1
                    try:
                        attempt.future = self._prober(item, self._probe_callback(item, generation, attempt))
                    except Exception:  # noqa: BLE001 - recorded as unprobed, then re-raised unchanged
                        # A submission exception is not receiver reachability evidence.
                        self._probed(item, generation, attempt, None)
                        raise
        finally:
            # Preserve the existing cadence even when admission raises.
            if not self._closed:
                self._probe_timer = self._admit(
                    PROBE_INTERVAL_S * (0.8 + 0.4 * self._rng.random()), self._probe_round)
                # The surviving cadence can repair the other after admission pressure.
                if self._started and self._tick_timer is None:
                    self._tick_timer = self._admit(self._tick_delay(), self._tick)

    def _probe_callback(self, item: Discovered, generation: object,
                        attempt: _ProbeAttempt) -> Callable[[ProbeOutcome], None]:
        def done(result: ProbeOutcome) -> None:
            self._probed(item, generation, attempt, result)
        return done

    def _probed(self, item: Discovered, generation: object, attempt: _ProbeAttempt,
                result: ProbeOutcome) -> None:
        # A duplicate delivery from a prior round cannot free a newer attempt
        # against the same endpoint, nor overwrite its reachability evidence.
        if self._probing.get(generation) is not attempt:
            return
        del self._probing[generation]
        if self._closed or result is None:
            return
        # The earlier socket still counts toward concurrency while in flight,
        # but its completion must not change a replacement endpoint's state.
        self._inventory(self._clock.monotonic())
        if self._probe_endpoints.get(item.id) != (item.probe, generation):
            self.changed()
            return
        ok, rtt, reason = result
        if ok:
            self._unreachable.discard(item.id)
            edge = mm.EdgeObservation("target", item.id, 0, min(rtt, 600_000) if rtt is not None else None)
        else:
            self._unreachable.add(item.id)
            prior = self._edges.get(item.id)
            edge = mm.EdgeObservation(
                "target", item.id, prior.last_ok_ms if prior else None, None,
                reason if reason in mm.EDGE_REASONS else "other")
        if len(self._edges) < mm.MAX_EDGES or item.id in self._edges:
            self._edges[item.id] = edge
        self.changed()


# ---------------------------------------------------------------------------
# Aggregation over the replicated view


@dataclass(frozen=True)
class Seen:
    node_id: str
    state: str
    age_ms: int
    rtt_ms: int | None = None
    reason: str = ""


def ready_observation_is_fresh(seen: Seen) -> bool:
    """Whether a ready target observation is fresh enough to be selected.

    Route planning and the target picker must apply the same observation-age
    cutoff; capacities have their own independent freshness rule.
    """
    return (seen.state == "ready" and type(seen.age_ms) is int
            and 0 <= seen.age_ms <= TARGET_FRESH_MS)


@dataclass(frozen=True)
class TargetEntry:
    id: str
    name: str
    kinds: tuple[str, ...]
    models: tuple[str, ...]
    formats: tuple[str, ...]
    seen_by: tuple[Seen, ...]
    state: str                          # best state across observers
    owner_hint: str = ""

    def ready_nodes(self) -> list[str]:
        return [s.node_id for s in self.seen_by if s.state == "ready"]


_RANK = {"ready": 0, "busy": 1, "stale": 2, "unreachable": 3}


class VisibilityMatrix:
    """Target x node matrix derived from one ``MeshView`` (pure, deterministic)."""

    def __init__(self, view: MeshView) -> None:
        self.view = view
        edges: dict[tuple[str, str], mm.EdgeObservation] = {}
        for record in view.nodes:
            for edge in record.edges:
                if edge.peer_kind == "target":
                    edges[(record.node_id, edge.peer)] = edge
        grouped: dict[str, list[tuple[str, mm.TargetObservation]]] = {}
        for node_id, target in view.targets():
            grouped.setdefault(target.id, []).append((node_id, target))
        self.entries: dict[str, TargetEntry] = {}
        for target_id, rows in grouped.items():
            seen = tuple(sorted(
                (Seen(n, t.state, t.age_ms, getattr(edges.get((n, target_id)), "rtt_ms", None),
                      getattr(edges.get((n, target_id)), "reason", ""))
                 for n, t in rows),
                key=lambda s: (_RANK[s.state], s.rtt_ms is None, s.rtt_ms or 0, s.node_id)))
            names = Counter(t.name for _n, t in rows)
            best_name = sorted(names.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            owners = sorted({t.owner for _n, t in rows
                             if t.owner and t.state in {"ready", "busy"}})
            self.entries[target_id] = TargetEntry(
                id=target_id, name=best_name,
                kinds=tuple(sorted({t.kind for _n, t in rows})),
                models=tuple(sorted({t.model for _n, t in rows if t.model})),
                formats=tuple(sorted({f for _n, t in rows for f in t.formats})),
                seen_by=seen, state=seen[0].state, owner_hint=owners[0] if owners else "")

    def targets(self) -> list[TargetEntry]:
        return sorted(self.entries.values(), key=lambda e: (_RANK[e.state], e.name, e.id))

    def get(self, target_id: str) -> TargetEntry | None:
        return self.entries.get(target_id)

    def node_can_see(self, node_id: str) -> list[str]:
        return sorted(e.id for e in self.entries.values()
                      if any(s.node_id == node_id for s in e.seen_by))


@dataclass(frozen=True)
class RouteCandidate:
    node_id: str
    state: str
    rtt_ms: int | None


@dataclass(frozen=True)
class RouteOptions:
    candidates: tuple[RouteCandidate, ...]
    excluded: tuple[tuple[str, str], ...]       # (node_id, human reason)
    reason: str = ""                            # why nothing works, if empty list


def candidate_routes(matrix: VisibilityMatrix, target_id: str,
                     *, source_node: str | None = None) -> RouteOptions:
    """Nodes that can plausibly drive *target_id*, best first, with exclusions.

    Verification happens at play time; this only orders hypotheses.
    """
    entry = matrix.get(target_id)
    if entry is None:
        return RouteOptions((), (), "No node currently sees that target")
    candidates: list[RouteCandidate] = []
    excluded: list[tuple[str, str]] = []
    for seen in entry.seen_by:
        if ready_observation_is_fresh(seen):
            candidates.append(RouteCandidate(seen.node_id, seen.state, seen.rtt_ms))
        elif seen.state == "ready":
            excluded.append((seen.node_id, "Not seen recently"))
        elif seen.state == "busy":
            excluded.append((seen.node_id, "The receiver reports it is busy"))
        elif seen.state == "stale":
            excluded.append((seen.node_id, "Not seen recently"))
        else:
            excluded.append((seen.node_id, f"Unreachable ({seen.reason or 'probe failed'})"))
    if source_node is not None:
        candidates.sort(key=lambda c: (c.node_id != source_node, c.rtt_ms is None,
                                       c.rtt_ms or 0, c.node_id))
    reason = ""
    if not candidates:
        reason = ("The receiver is busy" if any(s.state == "busy" for s in entry.seen_by)
                  else "No node can reach that target right now")
    return RouteOptions(tuple(candidates), tuple(excluded), reason)


__all__ = [
    "Discovered", "LocalObserver", "RouteCandidate", "RouteOptions", "Seen", "TargetEntry",
    "VisibilityMatrix", "candidate_routes", "connect_probe", "ready_observation_is_fresh",
]
