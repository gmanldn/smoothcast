"""A lease stamped by a wrong clock must not wedge activation or recovery (#6020)."""
from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import managed_activation as ma
from test_managed_activation import A, B, Clock, ok, settle_into_a, stage

pytestmark = pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"), reason="No race-safe staging primitive")


@pytest.fixture
def root(tmp_path):
    install = tmp_path / "install"
    install.mkdir(mode=0o700)
    for commit in (A, B):
        stage(install, commit, tmp_path)
    return install


def test_far_future_lease_does_not_block_recovery_or_new_activation(root):
    wrong = Clock()
    wrong.now = 4_000_000_000.0  # clock wrongly set decades ahead at activation time
    settle_into_a(root, wrong)
    ma.activate(root, B, probe=ok, clock=wrong)  # leaves a switched, unacknowledged lease
    sane = Clock()  # the clock is corrected
    assert ma.recover(root, clock=sane) != "busy"
    txn = ma.activate(root, B, probe=ok, clock=sane)
    assert ma.acknowledge(root, txn, B, clock=sane) == "acked"


def test_lease_longer_than_the_maximum_is_refused(root):
    with pytest.raises(ma.ActivationError):
        ma.activate(root, A, probe=ok, clock=Clock(), ack_seconds=ma.MAX_LEASE_SECONDS + 1)
