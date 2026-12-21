"""Global access panel state: default off, masked PIN, no false success."""
from __future__ import annotations

from federation_access_view import PublicStatus, build_access_view, wan_start_ready
from federation_invite import Invitation

INV = Invitation("a" * 32, "Room", "8.8.8.8", "SHA256:" + "A" * 43)


def _v(**kw):
    base = dict(persistent_node=True, enabled=True, probe="verified", pin="01234567",
                reveal_pin=False, invitation=INV)
    base.update(kw)
    return build_access_view(**base)


def test_default_off_and_non_pnode_unavailable():
    v = _v(enabled=False)
    assert v.status is PublicStatus.OFF and not v.invite_text
    v = _v(persistent_node=False)
    assert not v.enabled and not v.toggle_available and v.status is PublicStatus.OFF


def test_pin_masked_until_revealed_and_not_in_invite():
    v = _v()
    assert "01234567" not in v.pin_display and "01234567" not in v.invite_text
    assert "pin" not in v.invite_text.lower()
    assert _v(reveal_pin=True).pin_display == "01234567"
    assert _v(pin="1234").pin_display == ""


def test_no_false_success_without_proof():
    for probe in (None, "garbage", "preparing", "blocked"):
        v = _v(probe=probe)
        assert v.status is not PublicStatus.VERIFIED
        assert not v.can_copy_invite and not v.invite_text


def test_verified_allows_copy():
    v = _v()
    assert v.status is PublicStatus.VERIFIED and v.can_copy_invite


def test_wan_gate_fails_closed():
    v = _v()
    assert wan_start_ready(view=v, owner_consent=True, gateway_qualified=True)
    assert not wan_start_ready(view=v, owner_consent=True, gateway_qualified=False)
    assert not wan_start_ready(view=_v(probe=None), owner_consent=True, gateway_qualified=True)
