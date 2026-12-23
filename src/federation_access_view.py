"""Pure Settings > Room > Global access view state; no I/O, no persistence.

The panel never claims success without backend proof: public status is
"verified" only when the caller reports a proven probe, and the PIN is masked
unless explicitly revealed. The invitation text carries no PIN. See
docs/FEDERATED_ROOMS.md.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from federation_invite import InvalidInvitation, Invitation, encode_invitation
from federation_policy import gateway_start_allowed, valid_pin
from federation_redact import MASK


class PublicStatus(str, Enum):
    OFF = "off"
    PREPARING = "preparing"
    VERIFIED = "verified"
    BLOCKED = "blocked"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class AccessView:
    enabled: bool
    toggle_available: bool
    status: PublicStatus
    status_text: str
    pin_display: str
    invite_text: str
    can_copy_invite: bool
    error: str


_TEXT = {
    PublicStatus.OFF: "Global access is off.",
    PublicStatus.PREPARING: "Preparing public access...",
    PublicStatus.VERIFIED: "Public access verified.",
    PublicStatus.BLOCKED: "Public access is blocked. Check your router or network and retry.",
    PublicStatus.UNVERIFIED: "Public access is not verified yet.",
}


def build_access_view(
    *, persistent_node: object, enabled: object, probe: object, pin: object,
    reveal_pin: object, invitation: Invitation | None,
) -> AccessView:
    """Derive display state; ``probe`` is one of PublicStatus values or None."""
    on = enabled is True and persistent_node is True
    if not on:
        status = PublicStatus.OFF
    elif probe == PublicStatus.VERIFIED.value or probe is PublicStatus.VERIFIED:
        status = PublicStatus.VERIFIED
    elif probe in (PublicStatus.PREPARING.value, PublicStatus.BLOCKED.value):
        status = PublicStatus(probe)
    else:
        status = PublicStatus.UNVERIFIED
    if not valid_pin(pin):
        pin_display = ""
    else:
        pin_display = pin if reveal_pin is True else MASK
    invite_text, error = "", ""
    if invitation is not None and status is PublicStatus.VERIFIED:
        try:
            invite_text = encode_invitation(invitation)
        except InvalidInvitation:
            error = "The invitation could not be created. Retry."
    return AccessView(
        enabled=on,
        toggle_available=persistent_node is True,
        status=status,
        status_text=_TEXT[status],
        pin_display=pin_display,
        invite_text=invite_text,
        can_copy_invite=bool(invite_text),
        error=error,
    )


def wan_start_ready(*, view: AccessView, owner_consent: object, gateway_qualified: object) -> bool:
    """Gate production WAN on every acceptance prerequisite, failing closed."""
    return gateway_start_allowed(
        enabled=view.enabled, persistent_node=view.toggle_available,
        owner_consent=owner_consent, room_identity_valid=bool(view.invite_text),
        gateway_qualified=gateway_qualified,
    )
