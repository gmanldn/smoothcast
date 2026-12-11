import math

import scene_candidates as sc


def kinds(points):
    return [p.kind for p in points]


def times(points):
    return [p.time for p in points]


def test_embedded_chapters_win_and_nothing_is_synthesised():
    got = sc.candidates(600, chapter_starts=[0, 100, 300], scene_cuts=[(50, 0.9)])
    assert kinds(got) == ["chapter"] * 3 and times(got) == [0.0, 100.0, 300.0]


def test_uniform_fallback_is_labelled_and_capped():
    got = sc.candidates(1000, max_points=8)
    assert set(kinds(got)) == {"uniform"} and 2 <= len(got) <= 8
    assert times(got) == sorted(times(got)) and got[0].time == 0.0
    assert all(0 <= t < 1000 for t in times(got))


def test_scene_cuts_are_sparse_strongest_first_and_spaced():
    cuts = [(10, 0.5), (12, 0.99), (200, 0.8), (400, 0.7), (401, 0.6)]
    got = sc.candidates(600, scene_cuts=cuts, max_points=4, min_gap=30)
    assert set(kinds(got)) == {"scene"}
    ts = times(got)
    assert ts == sorted(ts) and len(got) <= 4
    assert all(b - a >= 30 for a, b in zip(ts, ts[1:]))
    assert 12.0 in ts and 10.0 not in ts and 401.0 not in ts


def test_weak_cuts_fall_back_to_uniform():
    got = sc.candidates(600, scene_cuts=[(10, 0.05)], max_points=5)
    assert set(kinds(got)) == {"uniform"}


def test_unusable_inputs_yield_nothing_or_stay_bounded():
    for bad in (None, 0, -5, math.nan, math.inf, "x", True):
        assert sc.candidates(bad) == []
    got = sc.candidates(100, scene_cuts=[("x", 1), (math.nan, 1), (500, 1), (-1, 1), None, (5, math.nan)])
    assert set(kinds(got)) == {"uniform"}
    assert len(sc.candidates(1e9, max_points=10**6)) <= sc.HARD_CAP
