"""Durable fixed-configuration vote transitions: no network or receiver."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
import sqlite3

import pytest

from mesh_roles import DurableVoter, VoteRequest, VoterConfig


def fixture(tmp_path):
    config = VoterConfig("a" * 32, 1, frozenset({"b" * 32, "c" * 32, "d" * 32}))
    voter = DurableVoter(tmp_path / "vote.sqlite3", config, "b" * 32)
    voter.bootstrap()
    req = VoteRequest(config.room_id, config.epoch, 1, "c" * 32, 0, 0)
    return voter, req


def vote(voter, req, log_term=0, log_index=0):
    return voter.consider(req, authenticated_sender=req.candidate,
                          local_log_term=log_term, local_log_index=log_index)


def test_restart_preserves_vote_and_refuses_competing_candidate(tmp_path):
    voter, req = fixture(tmp_path)
    persisted, granted = vote(voter, req)
    assert granted
    restarted = DurableVoter(voter.path, voter.config, voter.local_voter)
    assert restarted.state() == persisted
    assert vote(restarted, req) == (persisted, True)
    assert vote(restarted, replace(req, candidate="d" * 32)) == (persisted, False)
    with pytest.raises(FileExistsError):
        restarted.bootstrap()


def test_two_instances_cannot_grant_competing_votes(tmp_path):
    voter, req = fixture(tmp_path)
    other = DurableVoter(voter.path, voter.config, voter.local_voter)
    def contend(who, request):
        # Vote RPCs fail closed fast on a locked ballot (#5758): a refusal is never a grant, so
        # the loser either denies or raises "locked" depending on filesystem speed (Windows).
        try:
            return vote(who, request)
        except sqlite3.OperationalError as exc:
            assert "locked" in str(exc)
            return None, False

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(contend, voter, req)
        b = pool.submit(contend, other, replace(req, candidate="d" * 32))
        results = [a.result(timeout=5), b.result(timeout=5)]
    assert sum(grant for _, grant in results) == 1
    assert voter.state() == next(state for state, grant in results if grant)


def test_denied_higher_term_is_durable(tmp_path):
    voter, req = fixture(tmp_path)
    assert vote(voter, req)[1]
    denied, granted = vote(voter, replace(req, term=2), log_term=1, log_index=1)
    assert not granted and denied.term == 2 and denied.voted_for is None
    assert DurableVoter(voter.path, voter.config, voter.local_voter).state() == denied
    assert vote(voter, req) == (denied, False)


def test_locked_disk_never_returns_grant(tmp_path):
    voter, req = fixture(tmp_path)
    with sqlite3.connect(voter.path, isolation_level=None) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(sqlite3.OperationalError):
                vote(voter, req)
        finally:
            blocker.rollback()
    assert voter.state().term == 0
    assert vote(voter, req)[1]


def test_missing_corrupt_and_foreign_state_fail_closed(tmp_path):
    voter, req = fixture(tmp_path)
    foreign = DurableVoter(voter.path, replace(voter.config, epoch=2), voter.local_voter)
    with pytest.raises(ValueError):
        vote(foreign, replace(req, config_epoch=2))
    missing = DurableVoter(tmp_path / "missing.sqlite3", voter.config, voter.local_voter)
    with pytest.raises(sqlite3.Error):
        vote(missing, req)
    assert not missing.path.exists()
    corrupt = DurableVoter(tmp_path / "corrupt.sqlite3", voter.config, voter.local_voter)
    corrupt.path.write_bytes(b"bad database")
    with pytest.raises(sqlite3.Error):
        vote(corrupt, req)
    assert corrupt.path.read_bytes() == b"bad database"


def test_hardlinked_vote_database_fails_closed(tmp_path):
    voter, req = fixture(tmp_path)
    alias_path = tmp_path / "alias.sqlite3"
    try:
        os.link(voter.path, alias_path)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    alias = DurableVoter(alias_path, voter.config, voter.local_voter)
    original = voter.path.read_bytes()
    for linked in (voter, alias):
        with pytest.raises(ValueError, match="regular, unlinked"):
            linked.state()
        with pytest.raises(ValueError, match="regular, unlinked"):
            vote(linked, req)
    assert voter.path.read_bytes() == alias_path.read_bytes() == original
    alias_path.unlink()
    assert voter.state().term == 0
    assert vote(voter, req)[1]


def test_nonregular_vote_database_is_refused(tmp_path):
    voter, req = fixture(tmp_path)
    nonregular = DurableVoter(tmp_path / "directory", voter.config, voter.local_voter)
    nonregular.path.mkdir()
    with pytest.raises(ValueError, match="regular, unlinked"):
        vote(nonregular, req)
    assert nonregular.path.is_dir()
