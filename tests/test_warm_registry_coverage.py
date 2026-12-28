"""One-job-at-a-time warm registry: replacement, budget, failure and hand-over paths (#3116)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import warm_registry as wr


class Handle:
    def __init__(self, fail=False):
        self.cancelled, self.fail = 0, fail

    def cancel(self):
        self.cancelled += 1
        if self.fail:
            raise RuntimeError("already gone")


class Rig:
    def __init__(self, du=0, start_fails=False, handle_fails=False):
        self.removed, self.handles, self.du_value = [], [], du
        self.start_fails, self.handle_fails = start_fails, handle_fails
        self.reg = wr.Registry(self._start, self.removed.append, lambda d: self.du_value, root="w")

    def _start(self, key, d):
        if self.start_fails:
            raise OSError("ffmpeg missing")
        h = Handle(self.handle_fails)
        self.handles.append((key, d, h))
        return h


@pytest.mark.parametrize("key,remaining,changed,expected", [
    (None, 5, True, False), ("", 5, True, False), ("k", None, False, False), ("k", None, True, True),
    ("k", 59.9, False, True), ("k", 60, False, False), ("k", 0, False, True), ("k", -1, False, False),
    ("k", 300, 1, True), ("k", 300, 0, False)])
def test_should_warm_boundaries(key, remaining, changed, expected):
    assert wr.should_warm(key, remaining, changed) is expected


def test_directory_names_are_sanitised_and_bounded():
    rig = Rig()
    assert rig.reg._dir("a/b c..d") == "w/a_b_c__d"
    assert rig.reg._dir("../../etc") == "w/______etc"
    assert rig.reg._dir("x" * 200) == "w/" + "x" * 64


def test_request_warms_is_idempotent_and_replaces():
    rig = Rig()
    assert rig.reg.request("a") == "warming" and rig.reg.request("a") == "warming"
    assert len(rig.handles) == 1
    assert rig.reg.request("b") == "warming"
    assert rig.handles[0][2].cancelled == 1 and rig.removed == ["w/a"]       # one job at a time
    assert rig.reg.key == "b" and rig.reg.log == ["start:a", "cancel:a:replaced", "start:b"]


def test_ready_job_is_not_restarted():
    rig = Rig()
    rig.reg.request("a")
    rig.reg.mark_done("a")
    assert rig.reg.request("a") == "ready" and len(rig.handles) == 1


def test_empty_request_cancels_current_job():
    rig = Rig()
    rig.reg.request("a")
    assert rig.reg.request(None) == "idle" and rig.reg.state == "idle" and rig.reg.key is None
    assert rig.reg.request("") == "idle"                                      # nothing running: no-op
    assert rig.reg.log[-1] == "cancel:a:empty"


def test_start_failure_cleans_up_and_reports_skipped():
    rig = Rig(start_fails=True)
    assert rig.reg.request("a") == "skipped"
    assert rig.removed == ["w/a"] and rig.reg.state == "idle" and rig.reg.key is None and rig.reg.handle is None


def test_start_failure_after_replacement_leaves_registry_idle():
    rig = Rig()
    rig.reg.request("a")
    rig.start_fails = True
    assert rig.reg.request("b") == "skipped"
    assert rig.reg.state == "idle" and rig.removed == ["w/a", "w/b"]


def test_mark_done_transitions_only_the_current_warming_key():
    rig = Rig()
    rig.reg.mark_done("a")                                                    # nothing warming
    rig.reg.request("a")
    rig.reg.mark_done("other")
    assert rig.reg.state == "warming"
    rig.reg.mark_done("a")
    assert rig.reg.state == "ready"
    rig.reg.mark_done("a")                                                    # already ready: untouched
    assert rig.reg.state == "ready" and rig.removed == []


@pytest.mark.parametrize("size,kept", [(wr.BUDGET_BYTES, True), (wr.BUDGET_BYTES + 1, False)])
def test_budget_boundary(size, kept):
    rig = Rig(du=size)
    rig.reg.request("a")
    rig.reg.mark_done("a")
    assert (rig.reg.state == "ready") is kept
    assert rig.removed == ([] if kept else ["w/a"])
    if not kept:
        assert rig.reg.log[-1] == "cancel:a:budget" and rig.reg.key is None


def test_cancel_tolerates_a_handle_that_raises_and_is_idempotent():
    rig = Rig(handle_fails=True)
    rig.reg.request("a")
    rig.reg.cancel("x")
    assert rig.removed == ["w/a"] and rig.reg.state == "idle"
    rig.reg.cancel("again")
    assert rig.removed == ["w/a"] and rig.reg.log.count("cancel:a:x") == 1    # no second cleanup


def test_on_queue_changed_only_cancels_when_next_differs():
    rig = Rig()
    rig.reg.on_queue_changed("a")                                             # nothing warm
    rig.reg.request("a")
    rig.reg.on_queue_changed("a")
    assert rig.reg.state == "warming"
    rig.reg.on_queue_changed("b")
    assert rig.reg.state == "idle" and rig.reg.log[-1] == "cancel:a:queue_changed"
    rig.reg.request("a")
    rig.reg.on_queue_changed(None)
    assert rig.reg.state == "idle"


def test_take_hands_over_a_ready_job_without_deleting_its_directory():
    rig = Rig()
    rig.reg.request("a")
    rig.reg.mark_done("a")
    assert rig.reg.take("b") is None and rig.reg.state == "ready"
    out = rig.reg.take("a")
    assert out == {"dir": "w/a", "skip_probe": True, "skip_initial_encode": True, "segments": wr.WARM_SEGMENTS}
    assert rig.removed == [] and rig.reg.state == "idle" and rig.reg.take("a") is None
    assert rig.handles[0][2].cancelled == 0


def test_take_while_still_warming_cancels_and_plays_cold():
    rig = Rig()
    rig.reg.request("a")
    assert rig.reg.take("a") is None
    assert rig.removed == ["w/a"] and rig.reg.log[-1] == "cancel:a:played_before_ready"
    assert rig.reg.take("nothing") is None
