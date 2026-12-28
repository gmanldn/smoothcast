"""Exact-file Ruff baselines (#5831): a baselined rule may not gain hits in any file."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ruff_baseline", ROOT / "scripts" / "ci" / "ruff_baseline.py")
ruff_baseline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ruff_baseline)


@pytest.mark.parametrize("rule", ["B023", "BLE001", "RUF100"])
def test_rule_gains_no_new_hits(rule):
    baseline = ruff_baseline.load().get(rule)
    assert baseline is not None, f"no {rule} baseline: python3 scripts/ci/ruff_baseline.py --write {rule}"
    bad = ruff_baseline.regressions(rule, ruff_baseline.counts(rule), baseline)
    assert not bad, (f"{rule} gained hits (file: now, allowed). Fix the code rather than raising "
                     f"the baseline: {bad}")


def test_regressions_flags_growth_and_new_files_only():
    base = {"a.py": 2, "b.py": 1}
    assert ruff_baseline.regressions("X", {"a.py": 2, "b.py": 0}, base) == {}
    assert ruff_baseline.regressions("X", {"a.py": 3}, base) == {"a.py": (3, 2)}
    assert ruff_baseline.regressions("X", {"new.py": 1}, base) == {"new.py": (1, 0)}


def test_named_file_check_reports_new_hits_and_ignores_everything_else(tmp_path, monkeypatch, capsys):
    (tmp_path / "tests").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "tests/test_new.py").write_text("import os  # noqa: E402\nprint(os)\n", encoding="utf-8")
    (tmp_path / "docs/sample.py").write_text("import os  # noqa: E402\nprint(os)\n", encoding="utf-8")
    monkeypatch.setattr(ruff_baseline, "load", lambda: {"RUF100": {}, "B023": {}})
    files = ["tests/test_new.py", "docs/sample.py", "tests/gone.py", "README.md"]
    assert ruff_baseline.check(files, tmp_path) == ["tests/test_new.py: RUF100 1 hits, 0 allowed"]
    monkeypatch.setattr(ruff_baseline, "load", lambda: {"RUF100": {"tests/test_new.py": 1}, "B023": {}})
    assert ruff_baseline.check(files, tmp_path) == []          # an existing allowance still holds
    assert ruff_baseline.check(["docs/sample.py"], tmp_path) == []
    monkeypatch.setattr(ruff_baseline, "check", lambda files: ["tests/a.py: RUF100 1 hits, 0 allowed"])
    assert ruff_baseline.main(["--check", "tests/a.py"]) == 1
    assert "delete the comment" in capsys.readouterr().out
    monkeypatch.setattr(ruff_baseline, "check", lambda files: [])
    assert ruff_baseline.main(["--check", "tests/a.py"]) == 0


_delta_spec = importlib.util.spec_from_file_location("ruff_delta", ROOT / "scripts/ci/ruff_delta.py")
delta = importlib.util.module_from_spec(_delta_spec)
_delta_spec.loader.exec_module(delta)


@pytest.fixture
def delta_repo(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    baseline = tmp_path / delta.BASELINE
    baseline.parent.mkdir()
    source = tmp_path / "src/demo.py"
    source.parent.mkdir()
    source.write_text("x = 1\n", encoding="utf-8")

    def commit(allowed=0):
        baseline.write_text(json.dumps({"B023": {"src/demo.py": allowed}, "BLE001": {}}),
                            encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "fixture", "--allow-empty")
        return git("rev-parse", "HEAD")

    return source, commit(1), commit


@pytest.mark.parametrize("case", ["clean", "debt", "growth", "inflated", "reduced", "malformed",
                                  "tool-failed", "wrong-file", "dirty-checkout", "unexpected-rule"])
def test_held_rule_delta_immutable_and_fail_closed(delta_repo, case):
    source, base, commit = delta_repo
    source.write_text("x = 2\n", encoding="utf-8")
    head = commit(2 if case == "inflated" else 0 if case == "reduced" else 1)
    if case == "dirty-checkout":
        source.write_text("x = 999\n", encoding="utf-8")
    calls = []

    def lint(command, **kwargs):
        calls.append(command)
        assert command[1:4] == ["-I", "-m", "ruff"]
        assert "--isolated" in command
        path = Path(command[-1])
        assert path.read_text(encoding="utf-8") == "x = 2\n"
        count = 2 if case == "growth" else 0 if case in ("clean", "dirty-checkout") else 1
        rows = [{"code": "F821" if case == "unexpected-rule" else "B023",
                 "filename": str(path.with_name("wrong.py") if case == "wrong-file" else path)}
                for _ in range(count)]
        return subprocess.CompletedProcess(command, 2 if case == "tool-failed" else int(bool(rows)),
                                           "[" if case == "malformed" else json.dumps(rows), "")

    if case in ("malformed", "tool-failed", "wrong-file", "unexpected-rule"):
        with pytest.raises(ValueError):
            delta.check_delta(source.parents[1], base, head, lint=lint)
    else:
        result = delta.check_delta(source.parents[1], base, head, lint=lint)
        assert bool(result) == (case in ("growth", "inflated", "reduced"))
        if case == "inflated":
            assert not calls
        else:
            assert len(calls) == 1


def test_held_rule_delta_checks_baseline_only_reductions(delta_repo):
    source, base, commit = delta_repo
    head = commit(0)

    def lint(command, **kwargs):
        assert Path(command[-1]).read_text(encoding="utf-8") == "x = 1\n"
        return subprocess.CompletedProcess(command, 1, json.dumps([
            {"code": "B023", "filename": command[-1]}]), "")

    assert delta.check_delta(source.parents[1], base, head, lint=lint) == ["src/demo.py: B023 1 > 0"]


def test_held_rule_delta_real_ruff_rejects_loop_closure(delta_repo):
    source, _, commit = delta_repo
    base = commit(0)
    source.write_text("callbacks = []\nfor i in range(3):\n    callbacks.append(lambda: i)\n", encoding="utf-8")
    head = commit(0)
    assert delta.check_delta(source.parents[1], base, head) == ["src/demo.py: B023 1 > 0"]
    source.write_text("callbacks = []\nfor i in range(3):\n    callbacks.append(lambda i=i: i)\n", encoding="utf-8")
    assert delta.check_delta(source.parents[1], base, commit(0)) == []


@pytest.mark.parametrize("raw", ['{"B023": {}, "B023": {}, "BLE001": {}}',
                                 '{"B023": {"src/demo.py": true}, "BLE001": {}}',
                                 '{"B023": {"../demo.py": 1}, "BLE001": {}}',
                                 '{"B023": {}}'])
def test_held_rule_delta_rejects_malformed_baseline(raw):
    with pytest.raises(ValueError):
        delta._baseline(raw)


def test_held_rule_delta_empty_change_does_not_launch_ruff(delta_repo):
    source, base, commit = delta_repo
    head = commit(1)
    assert delta.check_delta(source.parents[1], base, head,
                             lint=lambda *_a, **_k: pytest.fail("unexpected lint invocation")) == []


def test_premerge_workflow_runs_held_rule_delta_with_pinned_ruff():
    text = (ROOT / ".github/workflows/portal-security.yml").read_text(encoding="utf-8")
    assert "scripts/ci/ruff_delta.py --base" in text
    assert "'ruff==0.16.9'" in text
    assert "- 'scripts/ci/ruff_delta.py'" in text
