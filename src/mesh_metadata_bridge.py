"""Fill gaps in the public catalogue cache from other computers in the mesh (#10786).

A computer asks only about works it has already identified itself, by public catalogue
identity and missing field names. The reply carries ``external_metadata_exchange`` offers:
public facts with their original evidence. No title, file, room, person, receiver, address
or time of use is asked for or sent. Trust is the same as the other mesh bridges: current
member, boot id, numeric source address and a negotiated capability. This is the trusted
home network, not cryptography, so every offer is checked and can only fill a gap.

All state belongs to the mesh loop; SQLite and settings are read on the shared disk workers.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import re

import mesh_membership as membership
import peer_protocol as protocol
import task_runtime

HINT = "public-metadata-v1"
CAPABILITY = "mesh.metadata.public.v1"
RPC_KIND = "public_metadata"
VERSION = 1
TIMEOUT = 3.0
TICK_SECONDS = 5.0
FIRST_SECONDS = 20.0       # a computer that just appeared is left to settle first
BATCH_SECONDS = 20.0       # between two requests to one computer while works remain
SWEEP_SECONDS = 600.0      # after the whole cache was offered for completion
POLL_SECONDS = 1.0
MAX_POLLS = 5
ROUND_SECONDS = 30.0       # one exchange, disk work included; then it counts as failed
FAILURE_SECONDS = 60.0     # doubles up to FAILURE_MAX_SECONDS, for that computer only
FAILURE_MAX_SECONDS = 3600.0
ANSWER_GAP_SECONDS = 5.0   # one new request per computer in this time
MAX_ROUNDS = 2
MAX_ANSWERS = 2
MAX_WORKS = 8
MAX_IDENTITY = 96
# The catalogue identities of ``catalogue_fields.canonical_identity``, and nothing else.
_IDENTITY = re.compile(r"(?:apple:(?:movie|song):[0-9]{1,16}|tvmaze:show:[0-9]{1,16}"
                       r"|tvmaze:episode:[0-9]{1,16}:s[0-9]{2}e[0-9]{3}|imdb:title:tt[0-9]{7,10})\Z")
# Running time is not exchanged: it also feeds duration estimates, which stay local.
FIELDS = frozenset({"description", "genres", "artist", "album", "artwork"})


def parse_want(message: object) -> tuple | None:
    """The bounded, closed-schema request; None for anything else."""
    if (not isinstance(message, dict) or message.keys() != {"v", "want"}
            or type(message["v"]) is not int or message["v"] != VERSION):
        return None
    want = message["want"]
    if not isinstance(want, list) or not 1 <= len(want) <= MAX_WORKS:
        return None
    out = []
    for row in want:
        if not isinstance(row, list) or len(row) != 2:
            return None
        identity, fields = row
        if (not isinstance(identity, str) or len(identity) > MAX_IDENTITY or not _IDENTITY.match(identity)
                or not isinstance(fields, list) or not 1 <= len(fields) <= len(FIELDS)
                or any(not isinstance(name, str) or name not in FIELDS for name in fields)):
            return None
        out.append((identity, tuple(sorted(set(fields)))))
    return tuple(out) if len({identity for identity, _fields in out}) == len(out) else None


def read_offers(reply: object, want: tuple) -> dict[str, bytes] | None:
    """Offer bytes by requested identity; None when the reply is not one this request can have."""
    offers = reply.get("offers") if isinstance(reply, dict) else None
    if not isinstance(offers, list) or len(offers) > len(want):
        return None
    asked, out = {identity for identity, _fields in want}, {}
    for row in offers:
        if (not isinstance(row, list) or len(row) != 2 or not all(isinstance(item, str) for item in row)
                or row[0] not in asked or row[0] in out):
            return None
        try:
            out[row[0]] = row[1].encode("utf-8")
        except UnicodeEncodeError:
            return None
    return out


@dataclass(eq=False)
class _Round:
    expires: float
    want: tuple = ()
    cursor: str = ""
    polls: int = 0


@dataclass(eq=False)
class _Peer:
    boot: str
    endpoint: str
    due: float
    cursor: str = ""
    failures: int = 0
    round: _Round | None = None


@dataclass(eq=False)
class _Answer:
    boot: str
    want: tuple
    started: float
    done: bool = False
    taken: bool = False
    reply: dict = field(default_factory=lambda: {"state": "declined"})


class MetadataBridge:
    def __init__(self, *, clock, rpc, members, record, own, version: str,
                 call_soon: Callable[[Callable[[], None]], bool | None],
                 cache: Callable[[], object | None], consent: Callable[[], bool],
                 disabled=lambda _node: frozenset()) -> None:
        self.clock, self.rpc, self.members, self.record, self.own = clock, rpc, members, record, own
        self.call_soon, self.cache, self.consent, self.disabled = call_soon, cache, consent, disabled
        self.hello = protocol.local_handshake(version, caps=(CAPABILITY,))
        self._peers: dict[str, _Peer] = {}
        self._answers: dict[str, _Answer] = {}
        self._timer = None
        self._closed = False
        self._runtime = task_runtime.shared()
        self._scope = self._runtime.scope()
        rpc.register(RPC_KIND, self._answer, protected=True)

    def start(self) -> None:
        if not self._closed and self._timer is None:
            self._tick()

    def close(self) -> None:
        self._closed = True
        self._scope.cancel()
        if self._timer is not None:
            self._timer.cancel()
        self._peers.clear()
        self._answers.clear()

    # -- shared checks ------------------------------------------------------------
    def _agrees(self, hello: object, node: str) -> bool:
        try:
            remote = protocol.parse_handshake(hello)
            return protocol.negotiate(self.hello, remote, disabled=self.disabled(node)).supports(CAPABILITY)
        except protocol.PeerCompatibilityError:
            return False

    def _envelope(self) -> dict:
        own = self.own()
        return {"hello": self.hello.wire(), "node": own.node_id, "boot": own.boot_id}

    def _work(self, fn: Callable[[], object], done: Callable[[object], None]) -> None:
        """Run *fn* on a disk worker, then *done(result)* on the loop; None means it failed.

        Nothing is delivered when the loop refuses the callback: the round or answer expires.
        """
        def run(_scope) -> object:
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001 - one failed exchange must not touch the mesh
                self._runtime.errors.append(("mesh-metadata", exc))
                return None

        def finished(future) -> None:
            result = None if future.cancelled() else future.result()
            self.call_soon(lambda: None if self._closed else done(result))

        future = self._runtime.submit("disk", self._scope, run)
        if future is None:
            done(None)
        else:
            future.add_done_callback(finished)

    def _ready_cache(self):
        """The cache when the owner allows catalogue facts, else None (worker only)."""
        return self.cache() if self.consent() else None

    # -- answering ----------------------------------------------------------------
    def _answer(self, source: str, body: object) -> dict | None:
        if self._closed or not isinstance(body, dict):
            return None
        own = self.own()
        if body.get("target") != own.node_id or body.get("target_boot") != own.boot_id:
            return None
        peer = next((m for m in self.members() if m.node_id == body.get("node")
                     and m.boot_id == body.get("boot") and m.address == source
                     and m.status == membership.ALIVE), None)
        if peer is None or not self._agrees(body.get("hello"), peer.node_id):
            return None
        want = parse_want(body.get("msg"))
        if want is None:
            return None
        return {**self._envelope(), "reply": self._answer_state(peer, want)}

    def _answer_state(self, peer, want: tuple) -> dict:
        now = self.clock.monotonic()
        job = self._answers.get(peer.node_id)
        if job is not None and (job.boot, job.want) == (peer.boot_id, want) and not job.taken:
            if not job.done:
                return {"state": "pending"}
            job.taken = True
            return job.reply
        running = sum(not item.done for item in self._answers.values())
        if running >= MAX_ANSWERS or (job is not None and (
                not job.done or now - job.started < ANSWER_GAP_SECONDS)):
            return {"state": "busy"}
        job = self._answers[peer.node_id] = _Answer(peer.boot_id, want, now)

        def done(offers) -> None:
            if offers is not None:
                job.reply = {"state": "ready", "offers": offers}
            job.done = True

        self._work(lambda: self._offers(want), done)
        return {"state": "pending"}

    def _offers(self, want: tuple) -> list | None:
        import external_metadata_exchange as exchange
        cache = self._ready_cache()
        if cache is None:
            return None
        offers = []
        for identity, fields in want:
            record = cache.get_identity(identity)
            body = None if record is None else exchange.build_offer(
                record, identity, authorised=True, eligible_fields=frozenset(fields), now=cache.clock())
            if body is not None:
                offers.append([identity, body.decode("utf-8")])
        return offers

    # -- asking -------------------------------------------------------------------
    def _eligible(self) -> dict:
        out = {}
        for peer in self.members():
            record = self.record(peer.node_id)
            if (peer.status == membership.ALIVE and record is not None and record.boot_id == peer.boot_id
                    and HINT in record.capabilities and CAPABILITY not in self.disabled(peer.node_id)):
                out[peer.node_id] = peer
        return out

    def _tick(self) -> None:
        if self._closed:
            return
        now = self.clock.monotonic()
        eligible = self._eligible()
        for node, row in tuple(self._peers.items()):
            peer = eligible.get(node)
            if peer is None or (peer.boot_id, peer.endpoint) != (row.boot, row.endpoint):
                del self._peers[node]
            elif row.round is not None and now >= row.round.expires:
                self._finish(row, row.round, ok=False)
        for node, peer in eligible.items():
            if node not in self._peers:
                self._peers[node] = _Peer(peer.boot_id, peer.endpoint, now + FIRST_SECONDS)
        for node, job in tuple(self._answers.items()):
            if now - job.started >= ROUND_SECONDS:
                del self._answers[node]
        free = MAX_ROUNDS - sum(row.round is not None for row in self._peers.values())
        due = sorted((row.due, node) for node, row in self._peers.items()
                     if row.round is None and row.due <= now)
        for _due, node in due[:max(0, free)]:
            self._begin(node, self._peers[node], now)
        self._timer = self.clock.call_later(TICK_SECONDS, self._tick)

    def _current(self, node: str, row: _Peer, turn: _Round) -> bool:
        """This exchange still belongs to the same live computer, boot and address."""
        peer = self._eligible().get(node)
        return (not self._closed and self._peers.get(node) is row and row.round is turn
                and peer is not None and (peer.boot_id, peer.endpoint) == (row.boot, row.endpoint))

    def _finish(self, row: _Peer, turn: _Round, *, ok: bool) -> None:
        if row.round is not turn:
            return
        now = self.clock.monotonic()
        row.round = None
        if ok:
            row.failures = 0
            row.due = now + (BATCH_SECONDS if row.cursor else SWEEP_SECONDS)
        else:
            row.due = now + min(FAILURE_MAX_SECONDS, FAILURE_SECONDS * 2 ** min(row.failures, 10))
            row.failures += 1

    def _begin(self, node: str, row: _Peer, now: float) -> None:
        turn = row.round = _Round(now + ROUND_SECONDS)
        after = row.cursor

        def wanted():
            cache = self._ready_cache()
            return ([], "") if cache is None else cache.incomplete(after, limit=MAX_WORKS)

        def done(result) -> None:
            if not self._current(node, row, turn):
                return
            if result is None:
                self._finish(row, turn, ok=False)
                return
            works, row.cursor = result
            turn.want = tuple((identity, tuple(sorted(fields))) for identity, fields in works)
            if turn.want:
                self._ask(node, row, turn)
            else:
                self._finish(row, turn, ok=True)

        self._work(wanted, done)

    def _ask(self, node: str, row: _Peer, turn: _Round) -> None:
        if not self._current(node, row, turn):
            return
        turn.polls += 1
        body = {**self._envelope(), "target": node, "target_boot": row.boot,
                "msg": {"v": VERSION, "want": [[identity, list(fields)] for identity, fields in turn.want]}}
        self.rpc.call(row.endpoint, RPC_KIND, body,
                      lambda value, _error: self._replied(node, row, turn, value), timeout=TIMEOUT)

    def _replied(self, node: str, row: _Peer, turn: _Round, value: object) -> None:
        if not self._current(node, row, turn):
            return
        reply = value.get("reply") if (
            isinstance(value, dict) and value.get("node") == node and value.get("boot") == row.boot
            and self._agrees(value.get("hello"), node)) else None
        state = reply.get("state") if isinstance(reply, dict) else None
        if state == "pending" and turn.polls < MAX_POLLS:
            self.clock.call_later(POLL_SECONDS, lambda: self._ask(node, row, turn))
            return
        offers = read_offers(reply, turn.want) if state == "ready" else None
        if offers is None:
            self._finish(row, turn, ok=False)
        elif not offers:
            self._finish(row, turn, ok=True)
        else:
            self._work(lambda: self._admit(offers, dict(turn.want), turn),
                       lambda good: self._finish(row, turn, ok=good is True))

    def _admit(self, offers: dict[str, bytes], want: dict, turn: _Round) -> bool:
        """Store the offers that pass; False when one did not, so that computer is asked less."""
        import external_metadata_exchange as exchange
        cache = self._ready_cache()
        good = True
        for identity, body in offers.items():
            if cache is None or self._scope.cancelled or self.clock.monotonic() >= turn.expires:
                break
            local = cache.get_identity(identity)
            if local is None:
                continue
            fields = exchange.parse_offer(body, identity, local, authorised=True, now=cache.clock())
            if fields is None or not fields.keys() <= set(want[identity]):
                good = False
                continue
            cache.fill_from_peer(identity, fields)
        return good
