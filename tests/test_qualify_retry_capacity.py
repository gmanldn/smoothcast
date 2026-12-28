"""Capacity evidence is diagnostic only; recovery uses durable admission (#7009)."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.ci import retry_unacquired as retry  # noqa: E402

UNSTARTED = {"name": "Setup contract (macos-15)", "conclusion": "cancelled", "steps": []}
STARTED = {"name": "x", "conclusion": "cancelled", "steps": [{"name": "Set up job"}]}
RED = {"name": "y", "conclusion": "failure", "steps": [{"name": "Run tests"}]}


def test_a_job_cancelled_before_any_step_is_retried_once():
    """Historical test ID; cancellation now records capacity evidence only."""
    assert retry.should_retry([UNSTARTED, RED], run_attempt=1) is True


def test_a_second_attempt_is_never_retried():
    """Historical test ID; distinguish first-attempt capacity evidence."""
    assert retry.should_retry([UNSTARTED], run_attempt=2) is False


def test_a_cancellation_after_steps_ran_is_left_alone():
    assert retry.should_retry([UNSTARTED, STARTED], run_attempt=1) is False
    assert retry.should_retry([RED], run_attempt=1) is False
    assert retry.should_retry([], run_attempt=1) is False


def test_the_workflow_retries_only_a_failed_first_attempt_of_develop():
    text = (ROOT / ".github/workflows/qualify-retry-capacity.yml").read_text(encoding="utf-8")
    assert 'workflows: ["Qualify develop and promote test"]' in text
    for guard in ("conclusion == 'failure'", "run_attempt == 1", "head_branch == 'develop'"):
        assert guard in text
    assert "actions: read" in text and "actions: write" not in text
    assert "continue-on-error" not in text
    name = (ROOT / ".github/workflows/qualify-test.yml").read_text(encoding="utf-8").splitlines()[0]
    assert name == "name: Qualify develop and promote test"


def test_capacity_observer_never_restarts_a_qualification(monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    monkeypatch.setenv("GITHUB_REPOSITORY", "gmanldn/smoothcast")
    monkeypatch.setenv("RUN_ID", "123")
    monkeypatch.setenv("RUN_ATTEMPT", "1")
    commands = []

    def run(args, **kwargs):
        commands.append(args)
        assert args[:2] == ["gh", "api"]
        return SimpleNamespace(stdout="\n".join(json.dumps(job) for job in [UNSTARTED, RED]))

    monkeypatch.setattr(retry.subprocess, "run", run)
    assert retry.main() == 0
    assert len(commands) == 1
    output = capsys.readouterr().out
    assert "capacity cancellation" in output
    assert "explicit promotion recovery" in output
    assert "mixed" in output


def test_capacity_observer_does_not_claim_a_clean_recovery(monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    monkeypatch.setenv("GITHUB_REPOSITORY", "gmanldn/smoothcast")
    monkeypatch.setenv("RUN_ID", "123")
    monkeypatch.setenv("RUN_ATTEMPT", "2")
    monkeypatch.setattr(retry.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(stdout=json.dumps(UNSTARTED)))
    assert retry.main() == 0
    assert "no first-attempt capacity cancellation" in capsys.readouterr().out
