"""#9431: the vision's budgets are recorded, and a passing or over-budget one cannot slide.

Only the page size is re-measured here: it is deterministic. Timings are compared by
``scripts/ci/vision_budgets.py --check`` on a runner of the recorded type.
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
from pathlib import Path
import types

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("vision_budgets", ROOT / "scripts/ci/vision_budgets.py")
vb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vb)

RECORDED = json.loads(vb.RESULTS.read_text(encoding="utf-8"))


def test_every_budget_is_recorded_with_a_truthful_status_and_an_owner():
    assert set(RECORDED["budgets"]) == set(vb.BUDGETS)
    for key, row in RECORDED["budgets"].items():
        assert row == vb.entry(key, row["value"]), key
        assert row["status"] == "pass" or row["issue"], key
    assert RECORDED["date"] and RECORDED["commit"] and RECORDED["runner"]


def test_the_budgets_match_the_vision_table():
    vision = (ROOT / "docs/VISION.md").read_text(encoding="utf-8")
    for text in ("150 ms p95", "≤ 2 s / ≤ 4 s", "≤ 1 s typical, ≤ 3 s p99",
                 "≤ 3 s, no playback gap > 1 s", "60 KB gzipped", "< 2 KB/s"):
        assert text in vision, text


def test_a_passing_budget_may_not_start_failing():
    report = {"runner": "a", "budgets": {"control_ack_p95_ms": vb.entry("control_ack_p95_ms", 40)}}
    assert vb.regressions(report, {"control_ack_p95_ms": 149}, "b") == []
    assert vb.regressions(report, {"control_ack_p95_ms": 151}, "b")


def test_an_over_budget_value_may_not_get_more_than_ten_percent_worse():
    report = {"runner": "a", "budgets": {key: vb.entry(key, value) for key, value in (
        ("web_first_paint_s", 1.2), ("web_js_css_gzip_kb", 300))}}
    assert vb.regressions(report, {"web_first_paint_s": 1.3, "web_js_css_gzip_kb": 330}, "a") == []
    assert len(vb.regressions(report, {"web_first_paint_s": 1.4, "web_js_css_gzip_kb": 331}, "a")) == 2
    # A timing from another kind of runner is not comparable; a byte count always is.
    assert vb.regressions(report, {"web_first_paint_s": 9, "web_js_css_gzip_kb": 331}, "b") == [
        "web_js_css_gzip_kb: 331 is more than 10% worse than 300"]


def test_the_served_page_has_not_grown_past_its_allowance():
    current = {"web_js_css_gzip_kb": vb.js_css_gzip_kb(vb.served_page())}
    assert vb.regressions(RECORDED, current, RECORDED["runner"]) == []


def test_unseen_external_assets_are_not_silently_left_out_of_the_size():
    for page in ('<script src="/a.js"></script>', '<link rel="stylesheet" href="/a.css">'):
        try:
            vb.js_css_gzip_kb(page)
        except RuntimeError as error:
            assert "external" in str(error)
        else:
            raise AssertionError(page)


def test_a_join_is_timed_until_every_node_lists_all_three(monkeypatch):
    """No daemons here: a fake cluster and clock show what the number covers."""
    now = [0.0]
    listed_after = iter((0.4, 2.0, 0.9))

    class Cluster:
        proxy = types.SimpleNamespace(carried=1000)

        def __enter__(self): return self
        def __exit__(self, *_exc): pass
        def wait_listed(self, *_args, **_kwargs): pass
        def stop(self, _node): pass

        def start(self, _node):
            now[0] += 5  # the daemon's own start is not part of a join
            self.visible_at = now[0] + next(listed_after)

        def peers(self, node):  # the last node is the last to see the joiner
            if node == 2 and now[0] < self.visible_at:
                raise AssertionError("503: The mesh is not running")
            return range(3)

    clock = types.SimpleNamespace(monotonic=lambda: now[0],
                                  sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(vb, "_cluster", lambda n, **_options: Cluster())
    monkeypatch.setattr(vb, "time", clock)
    vb.measure_joins.cache_clear()
    try:
        assert vb.measure_joins(3) == (0.5, 1.0, 2.0)  # each rounded up to the next read
    finally:
        vb.measure_joins.cache_clear()


def test_idle_mesh_traffic_is_every_byte_over_the_window(monkeypatch):
    proxy = types.SimpleNamespace(carried=500)
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds
        proxy.carried += int(seconds * 100)

    cluster = types.SimpleNamespace(proxy=proxy, wait_listed=lambda _count: None)
    monkeypatch.setattr(vb, "_cluster", lambda _n: contextlib.nullcontext(cluster))
    monkeypatch.setattr(vb, "time", types.SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    assert vb.measure_idle_mesh_bytes() == 100.0
