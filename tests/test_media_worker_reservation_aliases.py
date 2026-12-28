"""Reservation alias normalisation and failed retirement (#8269)."""
from __future__ import annotations

import os
import stat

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


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
@pytest.mark.parametrize("existing", [False, True])
def test_reservation_directory_and_record_are_private(tmp_path, existing):
    root = tmp_path / "r"
    if existing:
        root.mkdir()
        root.chmod(0o755)
    before = os.umask(0)
    try:
        mwr.reserve_cast_target(U, root=root)
    finally:
        os.umask(before)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert [stat.S_IMODE(p.stat().st_mode) for p in root.iterdir()] == [0o600]


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs a privilege on Windows")
def test_redirected_reservation_directory_is_refused_and_target_untouched(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o755)
    root = tmp_path / "r"
    root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(PermissionError, match="must not be redirected"):
        mwr.reserve_cast_target(U, root=root)
    assert list(outside.iterdir()) == []
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755
