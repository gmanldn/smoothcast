"""Reservation alias normalisation and failed retirement (#8269)."""
from __future__ import annotations

import pytest

import media_worker_reservation as mwr

U = "0123456789abcdef0123456789abcdef"
DASHED = "01234567-89ab-cdef-0123-456789abcdef"


def test_uuid_aliases_collide_on_one_reservation(tmp_path):
    held = mwr.reserve_cast_target(U, root=tmp_path / "r")
    for alias in (DASHED, DASHED.upper(), U.upper()):
        with pytest.raises(mwr.TargetReserved):
            mwr.reserve_cast_target(alias, root=tmp_path / "r")
    assert held.is_current()


@pytest.mark.parametrize("bad", ["", "friendly name", "10.0.0.5", "0" * 32, None, "../" + U])
def test_non_uuid_identity_is_refused(bad):
    with pytest.raises((ValueError, TypeError)):
        mwr.canonical_cast_uuid(bad)


def test_failed_retirement_keeps_reservation_and_blocks_new_claim(tmp_path):
    root = tmp_path / "r"
    held = mwr.reserve_cast_target(U, root=root)

    def boom(_receipt):
        raise RuntimeError("receiver unreachable")

    assert not held.retire_after_verified_idle(lambda _r: False)
    assert not held.retire_after_verified_idle(lambda _r: 1)  # truthy but not True
    with pytest.raises(RuntimeError):
        held.retire_after_verified_idle(boom)
    assert held.is_current()
    with pytest.raises(mwr.TargetReserved):
        mwr.reserve_cast_target(DASHED, root=root)
    assert held.retire_after_verified_idle(lambda _r: True)
    mwr.reserve_cast_target(U, root=root)
