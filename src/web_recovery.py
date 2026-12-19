"""GUI-free one-click failure recovery shared by the desktop toast and the web room (#3062).

Pure rules: whether a recovery offered after a failed cast is still safe to run,
and the small public view the room page renders; plus the offer/recover glue the
``RetryController`` delegates to (it reads host state only). Nothing here touches a widget,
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


def host_refusal(retry, pending: Pending) -> str | None:
    """``refusal`` read from the live host behind a ``RetryController`` (no widgets touched)."""
    w = retry.w
    return refusal(
        pending, closing=getattr(w, "_closing", False),
        current_token=getattr(w, "_cast_failure_id", 0), busy=w.busy,
        external=getattr(w, "external", False),
        session_active=w.session is not None and w.session.active(),
        current_selection=w._device(),
        current_identity=retry.receiver_identity() if pending.identity is not None else None)


def offer(retry) -> dict | None:
    """The controller's pending offer for the room page, or None when stale or unsafe."""
    pending = getattr(retry, "pending", None)
    return public_offer(pending, host_refusal(retry, pending) if pending else None)


def recover(retry, token) -> str | None:
    """Run the controller's offered recovery for ``token`` once; a refusal message or None."""
    pending = getattr(retry, "pending", None)
    if pending is None or token != pending.token:
        return STALE
    reason = host_refusal(retry, pending)
    if reason is None and pending.kind == "alternate_target" and not any(
            row.name == pending.device for row in retry.w.devices):
        reason = f"{pending.device} is not available right now"
    if reason is not None:
        return reason
    retry.pending = None  # one click, one attempt
    retry.retry_cast(pending.token, pending.path, pending.position, pending.kind,
                     pending.device, pending.selection, pending.identity)
    return None
