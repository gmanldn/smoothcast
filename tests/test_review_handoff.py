"""An advisory audit cannot become a second integration gate."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import review_handoff as review

BASE, HEAD = "a" * 40, "b" * 40


@pytest.fixture(autouse=True)
def fresh_cache():
    review._seen.clear()
    yield
    review._seen.clear()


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
