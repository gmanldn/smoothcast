"""A frozen (MSI) build never runs git, setup or an updater, even beside a hostile .git (#533)."""
from __future__ import annotations

from pathlib import Path
import sys
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import update_action  # noqa: E402


def test_frozen_build_gets_an_inert_runner_that_cannot_apply():
    with mock.patch.object(sys, "frozen", True, create=True):
        runner = update_action.frozen_runner("develop")
    assert isinstance(runner, update_action.UnavailableRunner)
    assert runner.snapshot()["can_update"] is False
    assert runner.apply(confirmed=True)["ok"] is False


def test_source_checkout_is_unaffected():
    with mock.patch.object(sys, "frozen", False, create=True):
        assert update_action.frozen_runner("develop") is None


def test_source_runner_never_spawns_git_when_frozen_with_a_hostile_nested_git(tmp_path):
    (tmp_path / ".git").mkdir()
    calls = []
    runner = update_action.UpdateRunner(tmp_path, git=lambda *a, **k: calls.append(a) or "true")
    with mock.patch.object(sys, "frozen", True, create=True), \
            mock.patch("subprocess.run", side_effect=AssertionError("spawned a process")):
        state, why = runner._eligible()
    assert state == "current" and "installer" in why and calls == []
