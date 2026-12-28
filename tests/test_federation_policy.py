"""Ring1 federation policy checks; no router or receiver access."""
from __future__ import annotations

import itertools
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from federation_policy import (
    FEDERATION_PORT, Capability, Role, capability_allowed, generate_pin,
    gateway_start_allowed, valid_pin,
)


def test_gateway_off_by_default_and_fixed_port():
    assert FEDERATION_PORT == 6666
    assert not gateway_start_allowed()


def test_all_gateway_prerequisites_are_required():
    fields = (
        "enabled", "persistent_node", "owner_consent", "room_identity_valid",
        "gateway_qualified",
    )
    for values in itertools.product((False, True), repeat=len(fields)):
        assert gateway_start_allowed(**dict(zip(fields, values))) is all(values)
    for field in fields:
        for invalid in (None, 1, "true", "false", [], {}):
            options = dict.fromkeys(fields, True)
            options[field] = invalid
            assert not gateway_start_allowed(**options)


def test_role_matrix_is_explicit_and_remote_owner_denied():
    shared = {Capability.ROOM_READ, Capability.ROOM_CONTROL, Capability.MEDIA_READ}
    expected = {
        Role.UNENROLLED: {Capability.ENROL},
        Role.GUEST: shared,
        Role.SITE: shared | {Capability.SITE_ADVERTISE},
        Role.LOCAL_OWNER: shared | {
            Capability.SITE_ADVERTISE, Capability.MEMBERSHIP_ADMIN,
            Capability.WAN_ADMIN,
        },
    }
    for role, capability in itertools.product(Role, Capability):
        assert capability_allowed(role, capability, local_owner_context=True) is (
            capability in expected[role]
        )
        assert capability_allowed(role, capability) is (
            role is not Role.LOCAL_OWNER and capability in expected[role]
        )
    assert not capability_allowed(Role.LOCAL_OWNER, Capability.WAN_ADMIN,
                                  local_owner_context=1)
    assert not capability_allowed("guest", Capability.ROOM_READ)
    assert not capability_allowed(Role.GUEST, "room:read")
    assert not capability_allowed(None, None)


@pytest.mark.parametrize("value", ["00000000", "01234567", "99999999"])
def test_valid_pin(value):
    assert valid_pin(value)


@pytest.mark.parametrize("value", [
    None, 12345678, "", "1234567", "123456789", "12345678\n",
    "１２３４５６７８", "١٢٣٤٥٦٧٨", "1234 5678", "-1234567",
])
def test_invalid_pin(value):
    assert not valid_pin(value)


@pytest.mark.parametrize("number,expected", [
    (0, "00000000"), (1234567, "01234567"), (99999999, "99999999"),
])
def test_pin_generation_uses_csprng_and_keeps_leading_zeroes(number, expected):
    with patch("federation_policy.secrets.randbelow", return_value=number) as random:
        assert generate_pin() == expected
        random.assert_called_once_with(100_000_000)
    assert valid_pin(expected)
