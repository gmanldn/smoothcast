"""Staged candidate pane builds are advisory splash data, never an activation gate (#6952)."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import auto_update as A  # noqa: E402

SHA = "a" * 40
GOOD = {"schema": 1, "panes": {"audio": "0123456789ab", "video": "ba9876543210"}}


def fake(stdout="", code=0, exc=None, calls=None):
    def run(cmd, **kw):
        if calls is not None:
            calls.append((cmd, kw))
        if exc:
            raise exc
        return subprocess.CompletedProcess(cmd, code, stdout, "")
    return run


def test_good_output_is_returned_and_run_isolated_in_the_stage(tmp_path):
    calls = []
    out = A.candidate_panes(tmp_path, run=fake(json.dumps(GOOD), calls=calls))
    assert out == GOOD
    cmd, kw = calls[0]
    assert cmd[-2:] == ["-m", "portal_pane_builds"]
    assert kw["cwd"] == str(tmp_path / "src") and kw["env"]["PYTHONPATH"] == str(tmp_path / "src")
    assert kw["timeout"] <= 15 and kw["check"] is False
    assert "GIT_DIR" not in kw["env"]


def test_every_failure_mode_is_omitted(tmp_path):
    bad = [fake("", code=1), fake("not json"), fake("[]"), fake("x" * 100000),
           fake(exc=subprocess.TimeoutExpired("x", 1)), fake(exc=OSError("no")),
           fake(json.dumps({"schema": 1, "panes": {f"p{i}": "0" * 12 for i in range(7)}})),
           fake(json.dumps({"schema": 1, "panes": {"audio": "short"}})),
           fake(json.dumps({"schema": 1, "panes": {"audio": "ZZZZZZZZZZZZ"}})),
           fake(json.dumps({"schema": 1, "panes": {"a b": "0" * 12}})),
           fake(json.dumps({"panes": {}})),
           fake(json.dumps({"schema": True, "panes": {}}))]
    assert [A.candidate_panes(tmp_path, run=r) for r in bad] == [None] * len(bad)


def test_record_publishes_only_for_the_matching_candidate_and_omits_on_failure(tmp_path):
    A._write_stage_state(tmp_path, {"commit": SHA})
    A.record_candidate_panes(tmp_path, SHA, tmp_path / "s", run=fake(json.dumps(GOOD)))
    assert A._stage_state(tmp_path)["candidate_panes"] == GOOD
    A._write_stage_state(tmp_path, {"commit": SHA, "candidate_panes": GOOD})
    A.record_candidate_panes(tmp_path, SHA, tmp_path / "s", run=fake("", code=1))
    assert "candidate_panes" not in A._stage_state(tmp_path)
    A._write_stage_state(tmp_path, {"commit": "b" * 40})
    A.record_candidate_panes(tmp_path, SHA, tmp_path / "s", run=fake(json.dumps(GOOD)))
    assert "candidate_panes" not in A._stage_state(tmp_path)


def test_real_pane_names_are_accepted():
    """portal_pane_builds emits camelCase pane ids and the core key "*" (#6995)."""
    real = {"schema": 1, "panes": {"*": "0" * 12, "audioPanel": "a" * 12, "screensPanel": "b" * 12}}
    assert A.candidate_panes(Path("."), run=fake(json.dumps(real))) == real
    assert A.candidate_panes(Path("."), run=fake(json.dumps({"schema": 1, "panes": {"a b": "0" * 12}}))) is None
    assert A.candidate_panes(Path("."), run=fake(json.dumps({"schema": 1, "panes": {"**": "0" * 12}}))) is None
