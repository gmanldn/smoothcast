"""Exhaustive safety matrix for the Preferences update status (#582).

Hand-picked cases cannot cover every combination of phase, activation journal, signature, playback
and identity. These invariants must hold for ALL of them: nothing restarts or rolls back during
playback, "ready" is only ever offered for a trusted, independently staged candidate, and the
"running the new version" claim needs the running build to be the activated one.
"""
import functools
import itertools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import update_status as us  # noqa: E402

A, B, C = "a" * 40, "b" * 40, "c" * 40
JOURNAL = (None, "planned", "probed", "switched", "awaiting_launch", "acked", "settled", "rolled_back", "aborted")


@functools.lru_cache(maxsize=1)
def _every_status():
    return tuple(_walk())


def _walk():
    grid = itertools.product(
        us.PHASES, JOURNAL, (False, True), (A, None), (A, B, None), (A, B, None), (A, B, None),
        (False, True), (None, True, False), (None, "none", "core"), (None, True, False))
    for phase, journal, playing, running, candidate, active, staged, pinned, qualified, scope, signed in grid:
        facts = us.UpdateFacts(
            running_commit=running, candidate=candidate, active_commit=active, staged_commit=staged,
            phase=phase, journal_state=journal, playing=playing, checks_enabled=True,
            candidate_signed=signed, pinned=pinned, qualified=qualified, restart_scope=scope,
            previous_commit=C, journal_target=B)
        yield facts, us.describe(facts)


def test_no_combination_restarts_or_rolls_back_during_playback():
    bad = [(f, s.state) for f, s in _every_status()
           if f.playing and {"restart_now", "rollback"} & set(s.actions)]
    assert not bad, bad[:3]


def test_ready_is_only_offered_for_a_trusted_staged_candidate():
    bad = [(f, s.state) for f, s in _every_status()
           if s.state in ("ready", "awaiting_idle")
           and not (f.staged_commit and f.staged_commit == f.candidate
                    and (f.pinned or f.candidate_signed is True))]
    assert not bad, bad[:3]


def test_running_new_version_requires_the_activated_build_to_be_running():
    bad = [(f, s.state) for f, s in _every_status()
           if s.state == "running_new" and f.running_commit != f.active_commit]
    assert not bad, bad[:3]
