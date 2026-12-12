"""Boundary tests for the pure helpers of src/mesh_roles.py.

Each test pins one validation or decision edge of the election-free helpers
(choose_primary, VoterConfig, VoterTransition, begin_transition,
transition_quorum, fenced_recovery_config). No election state or SQLite.
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mesh_roles as roles

C = roles.Candidate
MAX_EPOCH = 2**53 - 1


def vid(n: int) -> str:
    return f"{n:032x}"


def ids(count: int, start: int = 1) -> frozenset[str]:
    return frozenset(vid(start + i) for i in range(count))


def test_a_suspect_that_is_the_only_old_enough_node_does_not_beat_a_healthy_fresh_one():
    suspect = C(vid(1), 1, 99.0, suspect=True)
    healthy = C(vid(2), 9, 1.0)
    # Nobody passes hysteresis-and-not-suspect, so fall back to non-suspects.
    assert roles.choose_primary([suspect, healthy], None, 5.0) == vid(2)


def test_when_all_nodes_are_suspect_the_oldest_still_leads():
    a = C(vid(1), 3, 99.0, suspect=True)
    b = C(vid(2), 1, 99.0, suspect=True)
    assert roles.choose_primary([a, b], None, 5.0) == vid(2)


def test_a_node_alive_exactly_hysteresis_seconds_is_eligible():
    me, older = C(vid(2), 10, 99.0), C(vid(1), 1, 5.0)
    assert roles.choose_primary([me, older], vid(2), 5.0) == vid(1)
    older = C(vid(1), 1, 4.999)
    assert roles.choose_primary([me, older], vid(2), 5.0) == vid(2)


GOOD = "ab12" * 8


@pytest.mark.parametrize("room_id", [
    GOOD + "0",                 # 33 chars
    GOOD[:-1],                  # 31 chars
    "", None, 7, b"a" * 32,
    GOOD.upper(),               # has letters, so differs from GOOD
    "g" + GOOD[1:],
])
def test_room_ids_must_be_exactly_32_lowercase_hex_str(room_id):
    assert roles._valid_room_id(room_id) is False


def test_room_id_rejects_str_subclasses_and_accepts_the_plain_form():
    class Sub(str):
        pass

    assert roles._valid_room_id(Sub(GOOD)) is False
    assert roles._valid_room_id(GOOD) is True


def test_config_epoch_bounds_and_type():
    voters = ids(1)
    assert roles.VoterConfig(vid(9), 1, voters).epoch == 1
    assert roles.VoterConfig(vid(9), MAX_EPOCH, voters).epoch == MAX_EPOCH
    for bad in (0, -1, MAX_EPOCH + 1, True, 1.0, "1", None):
        with pytest.raises(ValueError, match="invalid voter configuration"):
            roles.VoterConfig(vid(9), bad, voters)


def test_config_voter_set_must_be_a_nonempty_frozenset_of_at_most_64():
    assert len(roles.VoterConfig(vid(9), 1, ids(64)).voters) == 64
    for bad in (ids(65), frozenset(), set(ids(2)), list(ids(2)), tuple(ids(2))):
        with pytest.raises(ValueError, match="invalid voter configuration"):
            roles.VoterConfig(vid(9), 1, bad)


def _transition(**over):
    args = dict(room_id=vid(9), old_epoch=1, new_epoch=2,
                old_voters=ids(3), new_voters=ids(3, start=2))
    args.update(over)
    return roles.VoterTransition(**args)


def test_transition_accepts_the_well_formed_shape():
    t = _transition()
    assert (t.old_epoch, t.new_epoch) == (1, 2)


@pytest.mark.parametrize("over", [
    {"room_id": "nope"},
    {"old_epoch": 0, "new_epoch": 1},
    {"old_epoch": MAX_EPOCH, "new_epoch": MAX_EPOCH + 1},
    {"old_epoch": True, "new_epoch": 2},
    {"new_epoch": 3},
    {"new_epoch": 1},
    {"new_epoch": 2.0},
    {"old_voters": frozenset()},
    {"old_voters": ids(65)},
    {"old_voters": set(ids(3))},
    {"old_voters": frozenset({"bad"})},
    {"new_voters": frozenset()},
    {"new_voters": ids(65)},
    {"new_voters": set(ids(3, start=2))},
    {"new_voters": frozenset({"bad"})},
    {"new_voters": ids(3)},     # identical to old: not a transition
])
def test_transition_rejects_every_malformed_field(over):
    with pytest.raises(ValueError, match="invalid voter transition"):
        _transition(**over)


def test_transition_allows_64_voters_on_both_sides_and_the_last_valid_epoch():
    t = _transition(old_epoch=MAX_EPOCH - 1, new_epoch=MAX_EPOCH,
                    old_voters=ids(64), new_voters=ids(64, start=2))
    assert len(t.old_voters) == len(t.new_voters) == 64


def _committed(count=3):
    return roles.VoterConfig(vid(9), 4, ids(count))


def test_begin_transition_needs_a_strict_majority_of_committed_voters():
    cfg = _committed(4)
    voters = sorted(cfg.voters)
    new = ids(2, start=50)
    with pytest.raises(ValueError, match="not authorized"):
        roles.begin_transition(cfg, new_voters=new, next_epoch=5,
                               authorized_by=voters[:2])      # exactly half
    t = roles.begin_transition(cfg, new_voters=new, next_epoch=5,
                               authorized_by=voters[:3])
    assert (t.old_epoch, t.new_epoch, t.old_voters, t.new_voters) == (4, 5, cfg.voters, new)


def test_begin_transition_ignores_duplicate_authorizers_and_refuses_outsiders():
    cfg = _committed(3)
    first = sorted(cfg.voters)[0]
    with pytest.raises(ValueError):
        roles.begin_transition(cfg, new_voters=ids(2, start=50), next_epoch=5,
                               authorized_by=[first, first, first])
    two = sorted(cfg.voters)[:2]
    with pytest.raises(ValueError):
        roles.begin_transition(cfg, new_voters=ids(2, start=50), next_epoch=5,
                               authorized_by=two + [vid(99)])


@pytest.mark.parametrize("next_epoch", [4, 6, 3, 5.0, True, None])
def test_begin_transition_requires_exactly_the_next_epoch(next_epoch):
    cfg = _committed(3)
    with pytest.raises(ValueError):
        roles.begin_transition(cfg, new_voters=ids(2, start=50),
                               next_epoch=next_epoch, authorized_by=cfg.voters)


def test_transition_quorum_needs_a_strict_majority_of_both_sides():
    t = _transition(old_voters=ids(4), new_voters=ids(4, start=3))   # overlap 3,4
    old_only = sorted(t.old_voters - t.new_voters)
    new_only = sorted(t.new_voters - t.old_voters)
    shared = sorted(t.old_voters & t.new_voters)
    assert roles.transition_quorum(t, shared + old_only[:1] + new_only[:1]) is True
    # 3 of 4 old but only 2 of 4 new (exactly half): refused.
    assert roles.transition_quorum(t, old_only + shared[:1]) is False
    # old side has a majority (4 of 4) but the new side only exactly half.
    assert roles.transition_quorum(t, old_only + shared) is False
    # old side only half.
    assert roles.transition_quorum(t, new_only + shared[:0] + old_only[:1] + shared[:1]) is False


def test_transition_quorum_ignores_outsiders_and_duplicates():
    t = _transition(old_voters=ids(3), new_voters=ids(3, start=2))
    shared = sorted(t.old_voters & t.new_voters)
    assert roles.transition_quorum(t, shared + [vid(90), vid(91), vid(92)]) is True
    assert roles.transition_quorum(t, [shared[0]] * 5 + [vid(90)] * 5) is False
    assert roles.transition_quorum(t, []) is False


def test_transition_quorum_fails_when_one_side_alone_has_a_majority():
    t = _transition(old_voters=ids(3), new_voters=ids(3, start=10))   # disjoint
    assert roles.transition_quorum(t, sorted(t.old_voters)) is False
    assert roles.transition_quorum(t, sorted(t.new_voters)) is False
    assert roles.transition_quorum(t, sorted(t.old_voters | t.new_voters)) is True


def _recover(cfg=None, **over):
    cfg = cfg or _committed(5)
    voters = sorted(cfg.voters)
    kwargs = dict(survivors=voters[:2], fenced_removed=voters[2:],
                  operator_approved=True, next_epoch=cfg.epoch + 1)
    kwargs.update(over)
    return roles.fenced_recovery_config(cfg, **kwargs)


def test_fenced_recovery_returns_the_next_epoch_with_only_the_survivors():
    cfg = _committed(5)
    out = _recover(cfg)
    assert (out.room_id, out.epoch, out.voters) == (cfg.room_id, cfg.epoch + 1,
                                                    frozenset(sorted(cfg.voters)[:2]))


@pytest.mark.parametrize("approved", [False, None, 1, "yes", "True"])
def test_fenced_recovery_needs_operator_approval_to_be_exactly_true(approved):
    with pytest.raises(ValueError, match="fenced recovery is not authorized"):
        _recover(operator_approved=approved)


def test_fenced_recovery_refuses_survivors_outside_the_committed_set():
    cfg = _committed(5)
    voters = sorted(cfg.voters)
    with pytest.raises(ValueError):
        _recover(cfg, survivors=voters[:2] + [vid(99)], fenced_removed=voters[2:])


def test_fenced_recovery_refuses_when_nobody_is_removed_or_nobody_survives():
    cfg = _committed(3)
    voters = sorted(cfg.voters)
    with pytest.raises(ValueError):
        _recover(cfg, survivors=voters, fenced_removed=[])
    with pytest.raises(ValueError):
        _recover(cfg, survivors=[], fenced_removed=voters)


@pytest.mark.parametrize("delta", [0, 2, -1])
def test_fenced_recovery_requires_exactly_the_next_epoch(delta):
    cfg = _committed(5)
    with pytest.raises(ValueError):
        _recover(cfg, next_epoch=cfg.epoch + delta)


def test_fenced_recovery_requires_every_removed_voter_fenced_and_no_others():
    cfg = _committed(5)
    voters = sorted(cfg.voters)
    with pytest.raises(ValueError):                       # one removed not fenced
        _recover(cfg, fenced_removed=voters[2:4])
    with pytest.raises(ValueError):                       # extra id attested
        _recover(cfg, fenced_removed=voters[2:] + [vid(99)])
    with pytest.raises(ValueError):                       # a survivor "fenced"
        _recover(cfg, fenced_removed=voters[1:])


def test_fenced_recovery_refuses_a_non_integer_epoch():
    cfg = _committed(5)
    for bad in (cfg.epoch + 1.0, True, None):
        with pytest.raises(ValueError):
            _recover(cfg, next_epoch=bad)
