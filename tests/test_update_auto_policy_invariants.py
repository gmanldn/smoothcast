"""Seeded random-walk safety invariants for the automatic update policy (#582, #3021).

Whatever sequence of states, candidates, playback and clicks the policy sees, it must never act
while playing, only "apply" a ready restart-free update, only "restart" a restart-needed one, and
restart each candidate at most once. Fixed seeds keep every run reproducible.
"""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import update_button_state as ubs  # noqa: E402

STEPS = (1, 5, 30, 3600, 86400, 90000)


def _walk(seed):
    rng, policy, now = random.Random(seed), ubs.AutoPolicy(), 0.0
    for _ in range(40):
        now += rng.choice(STEPS)
        state, token, restarts = rng.choice(ubs.STATES), rng.choice(["a", "b", ""]), rng.random() < .5
        view = ubs.ButtonView(state, state in ("ready", "restart_needed"), restarts, token)
        playing = rng.random() < .3
        if rng.random() < .1:
            policy.user_clicked()
        yield view, playing, policy.step(view, playing, now)


def test_policy_never_acts_during_playback_and_only_with_the_right_state():
    for seed in range(3000):
        for view, playing, action in _walk(seed):
            assert not (action and playing), (seed, view, action)
            assert action != "apply" or (view.state == "ready" and not view.restarts), (seed, view)
            assert action != "restart" or view.state == "restart_needed", (seed, view)


def test_each_candidate_is_restarted_at_most_once():
    for seed in range(3000):
        done = []
        for view, _playing, action in _walk(seed):
            if action == "restart":
                assert view.token not in done, (seed, view.token)
                done.append(view.token)
