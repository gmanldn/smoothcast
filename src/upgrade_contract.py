"""Shared pure admission vocabulary for mesh and service rolling upgrades."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

Code = Literal[
    "allowed", "unknown_node", "node_unhealthy", "sha_not_verified",
    "quorum_at_risk", "active_receiver_owned", "sole_source",
    "writer_needs_transfer", "schema_regression", "invalid_mesh_view", "drain_in_progress",
]
_MESSAGES = {
    "allowed": "The node may be drained and activated.",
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


def _valid_sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


@dataclass(frozen=True)
class Admission:
    allowed: bool
    code: Code
    message: str
