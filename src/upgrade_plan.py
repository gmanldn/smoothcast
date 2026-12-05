"""Pure rolling-upgrade admission plan (#1245 slice 1).

GTK-free and I/O-free. Given one committed voter configuration, node health,
current ownership and staged verified SHAs, decide whether a single node may be
drained and activated now without losing quorum, a sole serving source, the
active playback owner or a committed writer. It never performs the step and
never asserts readiness; an unsafe step is refused with a stable code.

``safe_override`` is an explicit owner acknowledgement for a genuinely safe
brief singleton maintenance window. It never bypasses ownership, source,
receiver, multi-voter quorum or verification fences.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
import math
from typing import Literal

Code = Literal[
    "allowed", "unknown_node", "node_unhealthy", "sha_not_verified",
    "quorum_at_risk", "active_receiver_owned", "sole_source",
    "writer_needs_transfer", "schema_regression", "invalid_mesh_view", "drain_in_progress",
    "service_unchanged", "service_not_isolated", "service_incompatible",
    "casting_not_idle", "continuity_unproven", "buffer_unproven", "invalid_service_view",
    "handoff_not_ready", "handoff_identity_changed", "handoff_expired",
]
_MESSAGES = {
    "allowed": "The node may be drained and activated.",
    "service_unchanged": "This service does not need restarting.",
    "service_not_isolated": "The service has no proven independent restart boundary.",
    "service_incompatible": "Mixed-generation compatibility has not been verified.",
    "casting_not_idle": "Casting is active, loading or not positively idle; keep its process running.",
    "continuity_unproven": "Playback, browser, room authority or transfer continuity is not proven.",
    "buffer_unproven": "Fresh contiguous playable buffer does not cover the handoff budget.",
    "invalid_service_view": "Service upgrade evidence is missing or malformed.",
    "handoff_not_ready": "The casting owner has not acknowledged preparation.",
    "handoff_identity_changed": "The prepared update or media session changed; prepare again.",
    "handoff_expired": "The casting reservation cannot cover the complete handoff budget.",
    "invalid_mesh_view": "The mesh membership view is invalid; refresh before updating.",
    "unknown_node": "That node is not part of this mesh view.",
    "drain_in_progress": "Wait for the current node to rejoin before updating another.",
    "node_unhealthy": "Wait for the node to become healthy before updating it.",
    "sha_not_verified": "The staged build has not been verified for this node.",
    "quorum_at_risk": "Updating this node now would leave no committed majority.",
    "active_receiver_owned": "This node owns the active receiver; hand playback over first.",
    "sole_source": "This node is the only source for an active transfer.",
    "writer_needs_transfer": "Transfer leadership to a healthy voter before updating the writer node.",
    "schema_regression": "The staged build uses an older on-disk schema than the running build.",
}


@dataclass(frozen=True)
class NodeState:
    """One node's upgrade-relevant state; every field is observed, never assumed."""

    node_id: str
    healthy: bool
    staged_sha: str | None
    voter: bool
    writer: bool = False
    owns_active_receiver: bool = False
    sole_source: bool = False
    log_index: int = 0
    draining: bool = False


def _valid_view(nodes: tuple[NodeState, ...]) -> bool:
    ids: set[str] = set()
    for node in nodes:
        if (not isinstance(node, NodeState) or not isinstance(node.node_id, str)
                or not node.node_id or node.node_id in ids
                or any(type(flag) is not bool for flag in (
                    node.healthy, node.voter, node.writer,
                    node.owns_active_receiver, node.sole_source, node.draining))
                or type(node.log_index) is not int or node.log_index < 0):
            return False
        ids.add(node.node_id)
    return sum(node.writer for node in nodes) <= 1


def _valid_sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


@dataclass(frozen=True)
class Successor:
    node_id: str
    log_index: int


def choose_successor(nodes: tuple[NodeState, ...], *, writer_id: str,
                     committed_index: int) -> Successor | None:
    """Pick the most caught-up healthy voter to take over from the writer.

    A successor must be a healthy voter, distinct from the writer, with a log
    index at least ``committed_index`` so no committed entry is lost. Ties
    break on ``node_id`` so every node agrees. Returns None when no eligible
    voter exists; this never transfers leadership itself.
    """
    if not _valid_view(nodes) or type(committed_index) is not int or committed_index < 0:
        return None
    eligible = [node for node in nodes
                if node.voter and node.healthy and not node.draining and node.node_id != writer_id
                and node.log_index >= committed_index]
    if not eligible:
        return None
    best = min(eligible, key=lambda node: (-node.log_index, node.node_id))
    return Successor(best.node_id, best.log_index)


@dataclass(frozen=True)
class Admission:
    allowed: bool
    code: Code
    message: str


def _result(code: Code, *, allowed: bool = False) -> Admission:
    return Admission(allowed, code, _MESSAGES[code])


def admit_step(nodes: tuple[NodeState, ...], target_id: str, *,
               expected_sha: str | None, safe_override: bool = False) -> Admission:
    """Refuse any step that would remove quorum, a sole source or the writer.

    The remaining healthy voters must form a strict majority of the committed
    configuration, including for non-voter updates. Only a singleton voter
    maintenance window may explicitly waive that constraint. An observed drain
    blocks another admission until it finishes. This is a pure snapshot check:
    runtime activation still needs a durable, authority-fenced reservation.
    """
    if not _valid_view(nodes):
        return _result("invalid_mesh_view")
    target = next((node for node in nodes if node.node_id == target_id), None)
    if target is None:
        return _result("unknown_node")
    if not target.healthy:
        return _result("node_unhealthy")
    if not _valid_sha(expected_sha) or target.staged_sha != expected_sha:
        return _result("sha_not_verified")

    if any(node.draining for node in nodes):
        return _result("drain_in_progress")
    total = sum(1 for node in nodes if node.voter)
    remaining = sum(1 for node in nodes
                    if node.voter and node.node_id != target_id and node.healthy)
    # Even a non-voter needs an authoritative majority to coordinate its
    # activation. The singleton exception is only for that voter itself.
    if remaining <= total // 2 and not (
            safe_override is True and total == 1 and target.voter):
        return _result("quorum_at_risk")

    if target.owns_active_receiver:
        return _result("active_receiver_owned")
    if target.sole_source:
        return _result("sole_source")
    if target.writer:
        # The current committed writer transfers leadership first (a later
        # slice); admitting it here would risk two writers during the step.
        return _result("writer_needs_transfer")

    return _result("allowed", allowed=True)


@dataclass(frozen=True)
class StagedBuild:
    """A staged immutable build: its exact SHA and on-disk schema version."""

    sha: str
    schema: int


def verify_staged(build: StagedBuild | None, *, expected_sha: str,
                  committed_schema: int) -> Admission:
    """Confirm a staged build before activation: exact SHA, then schema.

    The staged build must match the exact qualified SHA and must not use an
    older on-disk schema than the running build (which could not read forward
    data). An equal or newer schema is allowed; migration happens on activation.
    """
    if (not _valid_sha(expected_sha)
            or not isinstance(build, StagedBuild)
            or not isinstance(build.sha, str) or build.sha != expected_sha
            or type(build.schema) is not int or type(committed_schema) is not int
            or build.schema < 0 or committed_schema < 0):
        return _result("sha_not_verified")
    if build.schema < committed_schema:
        return _result("schema_regression")
    return _result("allowed", allowed=True)


# A service restart is distinct from the node drain above. Never call admit_step
# with a fictional idle node to authorise a partial service replacement.
@dataclass(frozen=True)
class ServiceStep:
    """Evidence for one affected service, supplied by the verified orchestrator.

    All booleans are positive proofs, not configuration wishes. casting_idle
    requires fenced absence of an active, loading, paused or buffering cast.
    continuity means media process/session, browser session, committed room
    authority and active transfers survive this exact replacement.
    Buffer seconds are contiguous playable *wall-clock* seconds, not encoder
    progress or disk bytes. A handoff budget includes recovery and margin.
    """
    candidate_sha: str
    role: Literal["casting", "control", "background"]
    changed: bool
    isolated: bool
    compatible: bool
    casting_idle: bool | None
    continuity: bool
    requires_buffer: bool
    buffered_s: float | None = None
    buffer_age_s: float | None = None
    handoff_budget_s: float | None = None


def _finite_seconds(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def admit_service_step(step: ServiceStep, *, expected_sha: str) -> Admission:
    """Pure admission only; reserve, revalidate and acknowledge in the owner.

    A casting process NEVER bounces during playback, even with ample buffer.
    Independent compatible services can roll without waiting for casting idle.
    Unverified boundaries cannot authorise a service or whole-node restart.
    """
    if (not isinstance(step, ServiceStep)
            or not isinstance(step.role, str)
            or step.role not in ("casting", "control", "background")
            or any(type(flag) is not bool for flag in (
                step.changed, step.isolated, step.compatible, step.continuity,
                step.requires_buffer))
            or (step.casting_idle is not None and type(step.casting_idle) is not bool)):
        return _result("invalid_service_view")
    if not _valid_sha(expected_sha) or step.candidate_sha != expected_sha:
        return _result("sha_not_verified")
    if not step.changed:
        return _result("service_unchanged")
    if step.role == "casting" and step.casting_idle is not True:
        return _result("casting_not_idle")
    if not step.isolated:
        return _result("service_not_isolated")
    if not step.compatible:
        return _result("service_incompatible")
    if not step.continuity:
        return _result("continuity_unproven")
    if step.requires_buffer:
        values = (step.buffered_s, step.buffer_age_s, step.handoff_budget_s)
        if (not all(_finite_seconds(value) for value in values)
                or step.buffer_age_s > 2.0
                or step.handoff_budget_s <= 0
                or step.buffered_s - step.buffer_age_s <= step.handoff_budget_s):
            return _result("buffer_unproven")
    return Admission(True, "allowed", "The affected service may be replaced independently.")


@dataclass(frozen=True)
class MediaHandoff:
    """One local monotonic-clock readiness acknowledgement from the media owner.

    operation is a unique reservation nonce; media_epoch changes on LOAD,
    seek, ownership change or worker replacement. The caller obtains live
    identity under the same owner fence and consumes the reservation once.
    No process operation or buffering is performed by this pure model.
    """
    candidate_sha: str
    operation: str
    service: str
    media_epoch: str
    worker_instance: str


@dataclass(frozen=True)
class MediaReady:
    handoff: MediaHandoff
    ready: bool
    sampled_at: float
    expires_at: float
    buffered_s: float


def admit_prepared_service(step: ServiceStep, *, expected: MediaHandoff,
                           ack: MediaReady | None, now: float,
                           handoff_budget_s: float) -> Admission:
    """Require the current casting owner's explicit PREPARE acknowledgement.

    Budget covers replacement, reconnect, rollback and margin. All timestamps
    are in the same host monotonic clock domain. Revalidate immediately before
    activation, under the reservation fence; do not interpret as restart
    authority for the casting process or a whole node.
    """
    if (not isinstance(expected, MediaHandoff) or not _valid_sha(expected.candidate_sha)
            or any(not isinstance(value, str) or not value or len(value) > 256
                   for value in (expected.operation, expected.service,
                                 expected.media_epoch, expected.worker_instance))):
        return _result("handoff_identity_changed")
    if not isinstance(step, ServiceStep) or type(step.requires_buffer) is not bool:
        return _result("invalid_service_view")
    # Preserve every existing structural fence; buffering is now sourced
    # solely from the acknowledged reservation, not the caller's estimate.
    base = admit_service_step(replace(step, requires_buffer=False),
                              expected_sha=expected.candidate_sha)
    if not base.allowed:
        return base
    if not isinstance(ack, MediaReady) or ack.ready is not True:
        return _result("handoff_not_ready")
    if ack.handoff != expected:
        return _result("handoff_identity_changed")
    if (not all(_finite_seconds(value) for value in
                (now, ack.sampled_at, ack.expires_at, handoff_budget_s))
            or handoff_budget_s <= 0 or ack.sampled_at > now
            or ack.expires_at - now <= handoff_budget_s):
        return _result("handoff_expired")
    return admit_service_step(replace(step, requires_buffer=True,
                                     buffered_s=ack.buffered_s,
                                     buffer_age_s=now - ack.sampled_at,
                                     handoff_budget_s=handoff_budget_s),
                              expected_sha=expected.candidate_sha)


@dataclass(frozen=True)
class MediaReservation:
    """Owner-local state; serialize transitions with the live media mutation fence.

    Sequence numbers never reset during a worker instance. A new instance must
    have a new identity. Persist consumed operations before issuing a bounce;
    this pure state machine is not itself a durable journal or an IPC authority.
    """

    worker_instance: str
    serial: int = 0
    phase: Literal["idle", "preparing", "ready", "activating", "recovery"] = "idle"
    handoff: MediaHandoff | None = None
    previous_sha: str | None = None
    started_at: float = 0.0
    deadline: float = 0.0
    budget_s: float = 0.0
    last_sample: float = -1.0
    receipt: MediaReady | None = None

    def _clear(self) -> MediaReservation:
        return MediaReservation(self.worker_instance, self.serial)

    def prepare(self, request: MediaHandoff, *, previous_sha: str, live_epoch: str,
                now: float, ttl_s: float, budget_s: float) -> MediaReservation:
        """Accept only the next owner-scoped operation, with a fixed bounded budget."""
        if (self.phase != "idle" or not isinstance(request, MediaHandoff)
                or request.worker_instance != self.worker_instance
                or request.operation != str(self.serial + 1)
                or request.media_epoch != live_epoch
                or not all(isinstance(x, str) and 0 < len(x) <= 256 for x in
                           (request.worker_instance, request.media_epoch, request.service))
                or not _valid_sha(request.candidate_sha) or not _valid_sha(previous_sha)
                or previous_sha == request.candidate_sha
                or not all(_finite_seconds(x) for x in (now, ttl_s, budget_s))
                or not 0 < budget_s < ttl_s <= 120.0
                or not _finite_seconds(now + ttl_s) or now + ttl_s <= now):
            return self
        return MediaReservation(self.worker_instance, self.serial + 1, "preparing",
                                request, previous_sha, now, now + ttl_s, budget_s)

    def observe(self, *, now: float, live_epoch: str) -> MediaReservation:
        """Expire unconsumed holds; uncertain consumed holds require reconciliation."""
        if self.phase in ("idle", "recovery"):
            return self
        invalid = (not _finite_seconds(now) or now < self.started_at
                   or now < self.last_sample or now >= self.deadline
                   or live_epoch != self.handoff.media_epoch)
        if invalid:
            return replace(self, phase="recovery", receipt=None) if self.phase == "activating" else self._clear()
        if self.phase == "ready" and (now - self.last_sample > 2.0
                                      or self.receipt.expires_at - now <= self.budget_s
                                      or self.receipt.buffered_s - (now - self.last_sample) <= self.budget_s):
            return replace(self, phase="preparing", receipt=None)
        return self

    def acknowledge(self, ack: MediaReady, *, now: float, live_epoch: str) -> MediaReservation:
        """Newer evidence replaces older evidence, including a worker's NOT READY."""
        state = self.observe(now=now, live_epoch=live_epoch)
        if (state.phase not in ("preparing", "ready") or not isinstance(ack, MediaReady)
                or ack.handoff != state.handoff or not _finite_seconds(ack.sampled_at)
                or not state.started_at <= ack.sampled_at <= now
                or ack.sampled_at < state.last_sample):
            return state
        if ack.sampled_at == state.last_sample:
            # Conflicting evidence at the same clock tick cannot re-arm a hold.
            return state if ack == state.receipt else replace(state, phase="preparing", receipt=None)
        usable = (ack.ready is True and _finite_seconds(ack.expires_at)
                  and ack.expires_at <= state.deadline
                  and ack.expires_at - now > state.budget_s
                  and _finite_seconds(ack.buffered_s) and now - ack.sampled_at <= 2.0
                  and ack.buffered_s - (now - ack.sampled_at) > state.budget_s)
        return replace(state, phase="ready" if usable else "preparing",
                       last_sample=ack.sampled_at, receipt=ack if usable else None)

    def consume(self, request: MediaHandoff, step: ServiceStep, *, now: float,
                live_epoch: str) -> MediaReservation:
        """Only READY -> ACTIVATING authorises one attempt, after durable recording."""
        state = self.observe(now=now, live_epoch=live_epoch)
        if state.phase != "ready" or state.handoff != request:
            return state
        if not admit_prepared_service(step, expected=request, ack=state.receipt,
                                      now=now, handoff_budget_s=state.budget_s).allowed:
            return state
        return replace(state, phase="activating", receipt=None)

    def cancel(self, request: MediaHandoff) -> MediaReservation:
        if self.handoff != request or self.phase not in ("preparing", "ready"):
            return self
        return self._clear()

    def reconcile(self, request: MediaHandoff, *, loaded_sha: str | None,
                  continuity_verified: bool) -> MediaReservation:
        """Release only after exact candidate or rollback plus positive continuity proof."""
        if self.handoff != request or self.phase not in ("activating", "recovery"):
            return self
        if continuity_verified is True and loaded_sha in (request.candidate_sha, self.previous_sha):
            return self._clear()
        return replace(self, phase="recovery", receipt=None)
