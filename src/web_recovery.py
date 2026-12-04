"""GUI-free one-click failure recovery shared by the desktop toast and the web room (#3062).

Pure rules: whether a recovery offered after a failed cast is still safe to run,
and the small public view the room page renders. Nothing here touches a widget,
a receiver or the network; the host still re-enters its normal cast path, so all
preflight, ownership and replace rules apply.
"""
from __future__ import annotations

from dataclasses import dataclass

import retry_component

PLAYBACK_CHANGED = "Playback changed; not retrying automatically"
RECEIVER_CHANGED = "Receiver changed or could not be identified; choose a receiver and cast again"
STALE = "That recovery option is no longer available"


@dataclass(frozen=True)
class Pending:
    """The one recovery offered for the latest failure (no media path is ever published)."""
    token: int
    path: object
    position: float
    kind: str
    device: str
    selection: str
    identity: object
    label: str
    reason: str


def refusal(pending: Pending, *, closing, current_token, busy, external, session_active,
            current_selection, current_identity) -> str | None:
    """Why the offer must not run now, or None when it is still safe."""
    if retry_component.playback_changed(
            closing=closing, token=pending.token, current_token=current_token, busy=busy,
            external=external, session_active=session_active):
        return PLAYBACK_CHANGED
    if retry_component.receiver_changed(
            selection=pending.selection, current_selection=current_selection,
            identity=pending.identity,
            current_identity=current_identity if pending.identity is not None else None,
            kind=pending.kind):
        return RECEIVER_CHANGED
    return None


def public_offer(pending: Pending | None, blocked: str | None) -> dict | None:
    """The room-page view of the offer, or None when nothing safe is on offer."""
    if pending is None or blocked is not None:
        return None
    return {"token": pending.token, "kind": pending.kind, "label": pending.label,
            "reason": pending.reason if pending.kind != "retry" else "", "device": pending.device}
