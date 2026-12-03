"""Edge coverage for the movie-night poll: tally ties, ballots, clocks (#392)."""
from __future__ import annotations

import movie_poll as mp


def opts(*ids):
    return [{"id": i, "title": i.upper()} for i in ids]


def test_irv_no_valid_ballots():
    r = mp.irv([[], ["zzz"]], ["a", "b"], seed=7)
    assert r == {"winner": None, "rounds": [], "votes": 0, "total": 0, "seed": 7, "tie_broken": False}


def test_irv_majority_first_round_and_duplicate_ranks_ignored():
    r = mp.irv([["a", "a", "b"], ["a"], ["b"]], ["a", "b", "c"])
    assert r["winner"] == "a" and r["votes"] == 2 and r["total"] == 3 and not r["tie_broken"]
    assert len(r["rounds"]) == 1


def test_irv_transfers_votes_after_elimination():
    ballots = [["a", "c"], ["a", "c"], ["b", "c"], ["b", "c"], ["c", "a"]]
    r = mp.irv(ballots, ["a", "b", "c"])
    assert r["rounds"][0] == {"a": 2, "b": 2, "c": 1}
    assert r["winner"] in ("a", "b") and len(r["rounds"]) == 2


def test_irv_full_tie_prefers_least_seen_without_randomness():
    r = mp.irv([["a"], ["b"]], ["a", "b"], seen_counts={"a": 3, "b": 1})
    assert r["winner"] == "b" and r["tie_broken"]


def test_irv_full_tie_equal_seen_is_deterministic_per_seed():
    first = mp.irv([["a"], ["b"], ["c"]], ["a", "b", "c"], seed=11)
    again = mp.irv([["a"], ["b"], ["c"]], ["a", "b", "c"], seed=11)
    assert first == again and first["tie_broken"] and first["seed"] == 11


def test_irv_elimination_tie_removes_the_more_seen_title():
    # round 1: a=2, b=1, c=1 -> b/c tie for last; c seen more so c is eliminated
    ballots = [["a"], ["a"], ["b"], ["c", "a"]]
    r = mp.irv(ballots, ["a", "b", "c"], seen_counts={"c": 5})
    assert r["rounds"] == [{"a": 2, "b": 1, "c": 1}, {"a": 3, "b": 1}]
    assert r["winner"] == "a" and r["tie_broken"] is True


def test_irv_single_option_wins_even_with_no_majority_math():
    r = mp.irv([["a"]], ["a"])
    assert r["winner"] == "a" and r["votes"] == 1


def test_poll_duration_clamped():
    assert mp.Poll(opts("a"), ["x"], 100, seconds=1).closes_at == 100 + mp.MIN_S
    assert mp.Poll(opts("a"), ["x"], 100, seconds=9999).closes_at == 100 + mp.MAX_S
    assert mp.Poll(opts("a"), ["x"], 0).closes_at == mp.DEFAULT_S


def test_poll_candidate_cap():
    p = mp.Poll(opts(*[f"o{i}" for i in range(30)]), ["x"], 0)
    assert len(p.options) == mp.MAX_CANDIDATES


def test_vote_rejections_and_ranked_vs_single():
    p = mp.Poll(opts("a", "b"), ["x"], 0)
    assert not p.vote("stranger", ["a"], 1)
    assert not p.vote("x", [], 1) and not p.vote("x", None, 1) and not p.vote("x", ["zzz"], 1)
    assert not p.vote("x", ["a"], p.closes_at)  # boundary: closed at the instant
    assert p.vote("x", ["b", "a"], p.closes_at - 0.001)
    assert p.ballots["x"] == ["b"]  # unranked keeps the first choice only
    r = mp.Poll(opts("a", "b"), ["x"], 0, ranked=True)
    assert r.vote("x", ["b", "b", "q", "a"], 1) and r.ballots["x"] == ["b", "a"]


def test_due_early_close_and_timeout_and_empty_room():
    p = mp.Poll(opts("a"), ["x", "y"], 0)
    assert not p.due(1)
    p.vote("x", ["a"], 1)
    assert not p.due(1)
    p.vote("y", ["a"], 2)
    assert p.due(2)
    empty = mp.Poll(opts("a"), [], 0)
    assert not empty.due(1) and empty.due(empty.closes_at)
    p.close(3)
    assert not p.due(10 ** 6)


def test_leaving_voter_not_counted_and_joiner_can_vote():
    p = mp.Poll(opts("a", "b"), ["x", "y"], 0)
    p.vote("x", ["a"], 1)
    p.vote("y", ["b"], 1)
    p.leave("y")
    p.leave("ghost")
    p.join("z")
    assert p.vote("z", ["a"], 2)
    r = p.close(3)
    assert r["winner"] == "a" and r["total"] == 2


def test_close_no_votes_never_starts_and_is_idempotent():
    p = mp.Poll(opts("a"), ["x"], 0)
    r = p.close(5)
    assert r["start"] is False and r["message"] == "Nobody voted." and p.start_at is None
    assert p.close(99) is r
    assert p.should_start(10 ** 6) is None


def test_close_winner_countdown_and_cancel():
    p = mp.Poll(opts("a", "b"), ["x"], 0, seed=3)
    p.vote("x", ["b"], 1)
    r = p.close(10)
    assert r["start"] and r["title"] == "B" and "1 of 1" in r["message"] and r["tie_note"] == ""
    assert p.should_start(10 + mp.COUNTDOWN_S - 0.01) is None
    assert p.should_start(10 + mp.COUNTDOWN_S) == "b"
    p.cancel()
    assert p.should_start(10 ** 6) is None


def test_close_tie_note_mentions_seed():
    p = mp.Poll(opts("a", "b"), ["x", "y"], 0, seed=42)
    p.vote("x", ["a"], 1)
    p.vote("y", ["b"], 1)
    assert p.close(2, seen_counts={"a": 2})["tie_note"] == "Tie broken with seed 42."


def test_should_start_before_close():
    assert mp.Poll(opts("a"), ["x"], 0).should_start(10 ** 6) is None


def test_suggest_filters_seen_and_kid_limits_and_caps_n():
    cands = [{"id": "g", "ratings": ["G"]}, {"id": "r", "ratings": ["R"]}, {"id": "u"},
             {"id": "seen", "ratings": ["G"]}, {"id": "pg", "ratings": ["PG"]}]
    present = [{"id": "adult", "seen": {"seen"}},
               {"id": "kid", "kid": True, "limits": {"max_rating": "PG"}}]
    got = {c["id"] for c in mp.suggest(cands, present, n=10)}
    assert got == {"g", "pg"}  # R blocked, unrated blocked by default, seen removed
    assert len(mp.suggest(cands, present, n=1)) == 1
    assert mp.suggest(cands, present, n=0) == []


def test_suggest_no_present_returns_all_and_is_seed_stable():
    cands = [{"id": str(i)} for i in range(6)]
    assert len(mp.suggest(cands, [], n=10)) == 6
    assert mp.suggest(cands, [], n=3, seed=5) == mp.suggest(cands, [], n=3, seed=5)
    assert mp.suggest([], [{"id": "a"}]) == []
