import os

import pytest

import restart_intent as ri


def test_grant_then_consume_once(tmp_path):
    ri.write(tmp_path, 42, now=100)
    assert ri.grant(tmp_path, 42, now=101)
    assert not ri.grant(tmp_path, 42, now=102)       # already granted
    assert ri.consume(tmp_path, now=103)
    assert not ri.consume(tmp_path, now=104)         # one use


def test_wrong_pid_does_not_grant(tmp_path):
    ri.write(tmp_path, 42, now=100)
    assert not ri.grant(tmp_path, 43, now=101)
    assert not ri.consume(tmp_path, now=102)         # requested only, never granted


def test_expiry_and_cleanup(tmp_path):
    ri.write(tmp_path, 42, now=100)
    assert not ri.grant(tmp_path, 42, now=100 + ri.TTL + 1)
    ri.write(tmp_path, 42, now=100)
    ri.grant(tmp_path, 42, now=101)
    assert not ri.consume(tmp_path, now=101 + ri.GRANTED_TTL + 1)
    assert not (tmp_path / ri.NAME).exists()


def test_corrupt_file_is_ignored(tmp_path):
    (tmp_path / ri.NAME).write_text("{nope")
    os.chmod(tmp_path / ri.NAME, 0o600)
    assert not ri.grant(tmp_path, 1) and not ri.consume(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_group_readable_file_refused(tmp_path):
    ri.write(tmp_path, 42, now=100)
    os.chmod(tmp_path / ri.NAME, 0o640)
    assert not ri.grant(tmp_path, 42, now=101)


def test_granted_intent_survives_a_slow_install(tmp_path):
    ri.write(tmp_path, 42, now=100)
    assert ri.grant(tmp_path, 42, now=101)
    assert ri.consume(tmp_path, now=101 + 120)   # two-minute install on a busy node


def test_pending_names_only_the_bounced_pid(tmp_path):
    assert not ri.pending(tmp_path, 42)
    ri.write(tmp_path, 42, now=100)
    assert ri.pending(tmp_path, 42, now=101) and not ri.pending(tmp_path, 7, now=101)
    assert not ri.pending(tmp_path, 42, now=100 + ri.TTL + 1)


@pytest.mark.parametrize("expires", ["NaN", "Infinity", "1e18", "true"])
def test_non_finite_or_far_future_expiry_is_refused(tmp_path, expires):
    path = tmp_path / ri.NAME
    path.write_text('{"nonce": "ab", "pid": 42, "state": "requested", "expires": %s}' % expires)
    os.chmod(path, 0o600)
    assert not ri.grant(tmp_path, 42, now=100)
    assert not ri.pending(tmp_path, 42, now=100)


def test_clear_survives_an_undeletable_path(tmp_path):
    (tmp_path / ri.NAME).mkdir()                 # unlink() raises IsADirectory/Permission
    ri.clear(tmp_path)                           # must not raise
    assert not ri.consume(tmp_path, now=100)
