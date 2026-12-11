"""An advisory audit cannot become a second integration gate."""
from pathlib import Path
import json
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import review_handoff as review

BASE, HEAD = "a" * 40, "b" * 40


@pytest.fixture(autouse=True)
def fresh_cache():
    review._seen.clear()
    review._impact_seen.clear()
    yield
    review._seen.clear()
    review._impact_seen.clear()


def test_audit_runs_once_per_exact_pair(monkeypatch, tmp_path, capsys):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, "REVIEW a.py::f: exception-success\nReview signals: 1; absence is not proof of correctness.\n", "")

    monkeypatch.setattr(review.subprocess, "run", run)
    review.report(3, BASE, HEAD, root=tmp_path)
    review.report(3, BASE, HEAD, root=tmp_path)
    assert len(calls) == 1
    args, kw = calls[0]
    assert Path(args[4]) == Path(review.__file__).with_name("review_tripwires.py")
    assert args[-4:] == ["--base", BASE, "--head", HEAD]
    assert kw["cwd"] == tmp_path and kw["timeout"] == review.TIMEOUT
    out = capsys.readouterr().out
    assert "exception-success" in out and "advisory" in out
    review.report(3, BASE, "c" * 40, root=tmp_path)
    assert len(calls) == 2


@pytest.mark.parametrize("code", [1, 2, 127])
def test_nonzero_is_incomplete_not_a_gate(monkeypatch, tmp_path, capsys, code):
    monkeypatch.setattr(review.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, code, "", "bad"))
    assert review.report(3, BASE, HEAD, root=tmp_path) is None
    assert "INCOMPLETE" in capsys.readouterr().out


@pytest.mark.parametrize("exc", [OSError("missing"), subprocess.TimeoutExpired("python", 8)])
def test_unavailable_audit_does_not_refuse_integration(monkeypatch, tmp_path, capsys, exc):
    def fail(*a, **kw):
        raise exc
    monkeypatch.setattr(review.subprocess, "run", fail)
    assert review.report(3, BASE, HEAD, root=tmp_path) is None
    assert "INCOMPLETE" in capsys.readouterr().out


def test_cache_is_bounded_and_output_is_bounded(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(review, "MAX_SEEN", 2)
    monkeypatch.setattr(review.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, "REVIEW " + "x" * 5000 + "\nReview signals: 1; absence is not proof of correctness.\n", ""))
    for index in range(3):
        review.report(3, BASE, str(index) * 40, root=tmp_path)
    assert len(review._seen) == 2
    assert len(capsys.readouterr().out) < 1800


def test_real_audit_detects_candidate_noop_without_executing_candidate(tmp_path, capsys):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()
    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    path = tmp_path / "a.py"
    path.write_text("raise RuntimeError('never import')\ndef f(): return work()\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    path.write_text("raise RuntimeError('never import')\ndef f(): return True\n")
    git("commit", "-qam", "candidate")
    head = git("rev-parse", "HEAD")
    review.report(7, base, head, root=tmp_path)
    assert "constant-success-replacement" in capsys.readouterr().out


def test_missing_summary_is_not_a_clean_audit(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(review.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, "", ""))
    review.report(3, BASE, HEAD, root=tmp_path)
    assert "INCOMPLETE" in capsys.readouterr().out


def impact_body(*, base=BASE, head=HEAD, extra=None):
    declaration = {"schema": 1, "base": base, "head": head}
    if extra:
        declaration.update(extra)
    return "```sc-test-impact-v1\n" + json.dumps(declaration) + "\n```"


def test_test_impact_audit_is_source_and_declaration_bound(monkeypatch, tmp_path, capsys):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(
            args, 0,
            "Test-impact declaration VALID; self-reported evidence is not qualification.\n"
            "UNVERIFIED or nonpassing: mutation\n"
            "REVIEW-TEST-NODE-REMOVED: tests/test_a.py::test_old\n", "")

    monkeypatch.setattr(review.subprocess, "run", run)
    body = impact_body()
    review.report_test_impact(23, HEAD, body, root=tmp_path)
    review.report_test_impact(23, HEAD, body, root=tmp_path)
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert Path(args[4]) == Path(review.__file__).with_name("test_impact_gate.py")
    assert args[-4:] == ["--base", BASE, "--head", HEAD]
    assert kwargs["cwd"] == tmp_path and kwargs["timeout"] == review.IMPACT_TIMEOUT
    assert json.loads(kwargs["input"]) == {"schema": 1, "base": BASE, "head": HEAD}
    review.report_test_impact(23, HEAD, impact_body(extra={"note": "updated"}), root=tmp_path)
    assert len(calls) == 2
    output = capsys.readouterr().out
    assert "VALID (declaration only; evidence is self-reported)" in output
    assert "UNVERIFIED or nonpassing: mutation" in output
    assert "REVIEW-TEST-NODE-REMOVED" in output


def test_missing_declaration_is_reported_without_a_gate(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(review.subprocess, "run",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not run")))
    review.report_test_impact(23, HEAD, "no structured declaration", root=tmp_path)
    review.report_test_impact(23, HEAD, "no structured declaration", root=tmp_path)
    output = capsys.readouterr().out
    assert output.count("NO_DECLARATION") == 1
    assert "no admission decision" in output


def test_stale_declaration_head_is_reported(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(review.subprocess, "run",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("stale head must not run")))
    review.report_test_impact(23, HEAD, impact_body(head="c" * 40), root=tmp_path)
    assert "STALE" in capsys.readouterr().out


def test_empty_template_declaration_is_deficient(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(review.subprocess, "run",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("empty template must not run")))
    review.report_test_impact(23, HEAD, "```sc-test-impact-v1\n{}\n```", root=tmp_path)
    assert "DEFICIENT" in capsys.readouterr().out


@pytest.mark.parametrize("body", [
    "```sc-test-impact-v1\n{}\n```\n```sc-test-impact-v1\n{}\n```",
    "x" * (review.MAX_IMPACT_BODY + 1),
])
def test_ambiguous_or_oversized_declaration_is_bounded(monkeypatch, tmp_path, capsys, body):
    monkeypatch.setattr(review.subprocess, "run",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("invalid body must not run")))
    review.report_test_impact(23, HEAD, body, root=tmp_path)
    assert "INCOMPLETE" in capsys.readouterr().out


def test_real_declaration_audit_uses_exact_git_objects_without_execution(tmp_path, capsys):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    source = tmp_path / "src/player.py"
    source.write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "tests/test_player.py").write_text(
        "raise RuntimeError('candidate test code must not execute')\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    source.write_text("value = 2\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "source change")
    head = git("rev-parse", "HEAD")
    not_applicable = {"disposition": "not_applicable", "rationale": "Not needed for this fixture"}
    checks = {kind: dict(not_applicable) for kind in ("unit", "regression", "mutation", "smoke")}
    checks["regression"] = {
        "disposition": "added", "rationale": "Name the protected contract",
        "tests": ["tests/test_player.py::test_source_identity"],
        "evidence": {"status": "unverified", "reason": "Audit fixture only"}}
    declaration = {"schema": 1, "base": base, "head": head,
                   "preserved": "Existing behavior", "retired_tests": {},
                   "impact": [{"paths": ["src/player.py"], "behaviour": "Change a value",
                               "checks": checks}]}
    body = "```sc-test-impact-v1\n" + json.dumps(declaration) + "\n```"

    review.report_test_impact(23, head, body, root=tmp_path)

    output = capsys.readouterr().out
    assert "VALID (declaration only; evidence is self-reported)" in output
    assert "UNVERIFIED or nonpassing: regression" in output


def test_test_impact_audit_retries_after_coordinator_failure(monkeypatch, tmp_path, capsys):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(args, 8)
        return subprocess.CompletedProcess(
            args, 0,
            "Test-impact declaration VALID; self-reported evidence is not qualification.\n", "")

    monkeypatch.setattr(review.subprocess, "run", run)
    body = impact_body()
    review.report_test_impact(23, HEAD, body, root=tmp_path)
    review.report_test_impact(23, HEAD, body, root=tmp_path)
    assert len(calls) == 2
    output = capsys.readouterr().out
    assert "INCOMPLETE" in output and "retry next sweep" in output
    assert "VALID (declaration only" in output


def test_incomplete_node_inventory_is_not_cached_as_valid(monkeypatch, tmp_path, capsys):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(
            args, 0,
            "Test-impact declaration VALID; self-reported evidence is not qualification.\n"
            "INCOMPLETE-TEST-AUDIT: ValueError\n", "")

    monkeypatch.setattr(review.subprocess, "run", run)
    body = impact_body()
    review.report_test_impact(23, HEAD, body, root=tmp_path)
    review.report_test_impact(23, HEAD, body, root=tmp_path)
    assert len(calls) == 2
    assert "INCOMPLETE (test-node audit; retry next sweep)" in capsys.readouterr().out
