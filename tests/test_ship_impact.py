"""Ship hook and deferral consumer (#3271): deferral must never mean skipped."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import batch_certify as bc  # noqa: E402
import install_batch_certify_timer as timer  # noqa: E402
import result_cache as rc  # noqa: E402
import ship_impact as si  # noqa: E402

FILES = {
    "src/leaf.py": "X = 1\n", "src/mid.py": "import leaf\n", "src/top.py": "import mid\n",
    "tests/conftest.py": "", "tests/test_leaf.py": "import leaf\n",
    "tests/test_mid.py": "import mid\n", "tests/test_top.py": "import top\n",
}


def _repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


def _git_repo(tmp_path: Path) -> Path:
    repo = _repo(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    return repo


def test_proven_unchanged_files_are_reused_and_a_changed_dependency_reruns(tmp_path):
    """Ship reuses a pass only while its complete key - file, imports and context - holds."""
    repo = _git_repo(tmp_path)
    assert si.record_passes(["tests/test_leaf.py", "src/leaf.py"], root=repo) == 1  # tests only
    proven, run, note = si.reuse(["tests/test_leaf.py"], root=repo)
    assert proven == ["tests/test_leaf.py"] and run == [] and "already proven" in note
    (repo / "src" / "leaf.py").write_text("X = 2\n")  # a dependency edit invalidates the pass
    assert si.reuse(["tests/test_leaf.py"], root=repo) == ([], ["tests/test_leaf.py"], "")


def test_without_a_shared_cache_every_selected_file_still_runs(tmp_path):
    """An unindexed tree fails open to a full run, never to a skip."""
    repo = _repo(tmp_path)
    assert si.record_passes(["tests/test_leaf.py"], root=repo) == 0
    assert si.reuse(["tests/test_leaf.py"], root=repo) == ([], ["tests/test_leaf.py"], "")
    assert si.reuse([], root=repo) == ([], [], "")


def test_ship_runs_depth_one_and_defers_the_rest_durably(tmp_path):
    repo, ledger = _repo(tmp_path), tmp_path / "l.json"
    extra, note = si.extra_tests(["src/leaf.py"], [], root=repo, sha="abc", ledger=ledger)
    assert extra == ["tests/test_leaf.py"]  # direct importer runs now
    entry = json.loads(ledger.read_text())["abc"]
    assert entry["verdict"] == "deferred" and entry["tests"] == ["tests/test_mid.py", "tests/test_top.py"]
    assert entry["files"] == ["src/leaf.py"] and "deferred 2" in note


def test_everything_impacted_but_the_authors_own_tests_is_owed(tmp_path):
    """Owner direction 2026-12-11: ship runs only own tests; every other impacted test is owed."""
    repo, ledger = _repo(tmp_path), tmp_path / "l.json"
    selected = ["tests/test_leaf.py"]  # what name/importer selection would have run at ship
    owed, note = si.defer_impacted(["src/leaf.py"], [], selected, issue=7, root=repo, sha="abc", ledger=ledger)
    entry = json.loads(ledger.read_text())["abc"]
    assert owed == ["tests/test_leaf.py"]  # the selected test; deeper importers were recorded by the walk
    assert entry["tests"] == ["tests/test_leaf.py", "tests/test_mid.py", "tests/test_top.py"]
    assert entry["verdict"] == "deferred" and entry["issue"] == 7 and "owed" in note
    assert "unverified" not in entry  # owed work is not a ship-selected UNVERIFIED step
    # An own test is run by ship and never owed; with nothing else impacted nothing is recorded.
    ledger2 = tmp_path / "l2.json"
    owed, _ = si.defer_impacted(["src/leaf.py"], ["tests/test_top.py"], selected, root=repo, sha="def", ledger=ledger2)
    assert "tests/test_top.py" not in owed
    assert json.loads(ledger2.read_text())["def"]["tests"] == ["tests/test_leaf.py", "tests/test_mid.py"]
    assert si.defer_impacted([], [], [], root=repo, sha="ghi", ledger=tmp_path / "l3.json") == ([], "")


def test_already_chosen_tests_are_never_deferred(tmp_path):
    repo, ledger = _repo(tmp_path), tmp_path / "l.json"
    si.extra_tests(["src/leaf.py"], ["tests/test_top.py"], root=repo, sha="abc", ledger=ledger)
    assert json.loads(ledger.read_text())["abc"]["tests"] == ["tests/test_mid.py"]  # chosen top is not owed 


def test_full_fail_closed_defers_everything_it_does_not_run(tmp_path):
    repo, ledger = _repo(tmp_path), tmp_path / "l.json"
    extra, _ = si.extra_tests(["tests/conftest.py"], [], root=repo, sha="abc", ledger=ledger)
    assert extra == []
    assert json.loads(ledger.read_text())["abc"]["tests"] == ["tests/test_leaf.py", "tests/test_mid.py", "tests/test_top.py"]


def test_hook_failure_is_reported_not_silent(tmp_path, monkeypatch):
    monkeypatch.setattr(si.imp, "select", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    extra, note = si.extra_tests(["src/leaf.py"], [], root=_repo(tmp_path), sha="abc", ledger=tmp_path / "l.json")
    assert extra == [] and "UNVERIFIED" in note and "boom" in note


def test_consume_certifies_deferred_entries_and_replaces_the_deferral(tmp_path):
    repo, ledger = _repo(tmp_path), tmp_path / "l.json"
    bc.record_deferral("abc", ["tests/test_top.py"], ledger, files=["src/leaf.py"])
    ran = []
    out = bc.consume(repo=repo, tip="tip", ledger=ledger, runner=lambda t: ran.append(t) or [],
                     cache=rc.ResultCache(None))
    assert ran and "tests/test_top.py" in ran[0]
    assert json.loads(ledger.read_text())["abc"]["verdict"] == "certified"
    assert out["abc"]["verdict"] == "certified"
    assert bc.consume(repo=repo, tip="tip", ledger=ledger, runner=lambda t: 1 / 0,
                      cache=rc.ResultCache(None)) == {}  # nothing pending: runner untouched


def test_stale_deferrals_are_reported(tmp_path):
    ledger = tmp_path / "l.json"
    bc.record_deferral("old", ["tests/test_a.py"], ledger, files=["src/a.py"])
    data = json.loads(ledger.read_text())
    data["old"]["ts"] = 1
    ledger.write_text(json.dumps(data))
    assert bc.stale_deferrals(ledger, max_age=3600) == ["old"]
    assert bc.stale_deferrals(ledger, max_age=10**12) == []


def test_timer_units_reconcile_hosted_evidence_and_are_bounded():
    service, tmr = timer.units(Path("/r"), interval_min=30)
    command = next(line for line in service.splitlines() if line.startswith("ExecStart="))
    assert command.endswith("/scripts/ci/batch_certify.py reconcile-hosted")
    assert " consume" not in command and "pytest" not in command
    assert "Nice=19" in service and "TimeoutStartSec=900" in service
    assert "OnUnitActiveSec=30min" in tmr and "Persistent=true" in tmr


def test_config_only_pyproject_edit_is_narrowed_at_ship_and_in_the_deferral(tmp_path):
    import pytest
    if sys.version_info < (3, 11):
        pytest.skip("tomllib is 3.11+")
    repo, ledger = _repo(tmp_path), tmp_path / "l.json"
    (repo / "tests/test_cfg.py").write_text("import top\ndef test(): assert 'pyproject.toml'\n")
    old = '[tool.setuptools]\npy-modules = ["leaf"]\n[tool.ruff]\nline-length = 100\n'
    narrowed = old.replace("100", "120")
    extra, _ = si.extra_tests(["pyproject.toml"], [], root=repo, sha="abc", ledger=ledger, texts=(old, narrowed))
    assert extra == ["tests/test_cfg.py"]  # the pyproject reader, not the whole suite
    assert not ledger.exists()  # nothing farther away is owed
    added = old.replace('["leaf"]', '["leaf", "top"]')
    extra, _ = si.extra_tests(["pyproject.toml"], [], root=repo, sha="def", ledger=ledger, texts=(old, added))
    assert extra == ["tests/test_cfg.py", "tests/test_top.py"]
    deps = old + '[project]\ndependencies = ["a"]\n'
    extra, _ = si.extra_tests(["pyproject.toml"], [], root=repo, sha="ghi", ledger=ledger, texts=(old, deps))
    entry = json.loads(ledger.read_text())["ghi"]
    assert extra == [] and entry["files"] == ["pyproject.toml"] and len(entry["tests"]) == 4  # fail-closed


# --- ship pytest files left UNVERIFIED become owed deferrals (#3539) -------------------

def test_unverified_ship_files_are_recorded_and_merged_never_overwriting(tmp_path):
    repo, ledger = _repo(tmp_path), tmp_path / "l.json"
    si.extra_tests(["src/leaf.py"], ["tests/test_leaf.py"], root=repo, sha="abc" * 14, ledger=ledger)
    owed = si.defer_unverified(["-q", "tests/test_leaf.py"], ["src/leaf.py"], issue=3539, root=repo,
                               sha="abc" * 14, ledger=ledger)
    assert owed == ("abc" * 14)[:12]
    entry = json.loads(ledger.read_text())["abc" * 14]
    assert entry["verdict"] == "deferred" and entry["issue"] == 3539
    assert entry["unverified"] == ["tests/test_leaf.py"]
    assert {"tests/test_leaf.py", "tests/test_mid.py"} <= set(entry["tests"])  # importer deferral kept
    assert si.defer_unverified(["ruff", "check", "src/leaf.py"], ["src/leaf.py"], root=repo,
                               sha="x", ledger=ledger) is None


def test_consume_runs_owed_files_and_a_red_points_at_the_ship_and_its_issue(tmp_path):
    repo, ledger = _repo(tmp_path), tmp_path / "l.json"
    # tests/test_top.py is not selected by a docs-only change: only the owed record makes it run.
    bc.record_deferral("s1", [], ledger, files=["docs/x.md"], issue=77, unverified=["tests/test_top.py"])
    bc.record_deferral("s2", [], ledger, files=["docs/y.md"])
    ran = []
    out = bc.consume(repo=repo, tip="tip", ledger=ledger, cache=rc.ResultCache(None),
                     runner=lambda t: ran.extend(t) or ["tests/test_top.py::test_x"])
    assert "tests/test_top.py" in ran
    assert out["s1"]["verdict"] == "suspect" and out["s1"]["issue"] == 77
    assert out["s2"]["verdict"] == "certified"  # did not reach the red file
    lines = bc.board_lines(ledger)
    assert lines[0] == "batch certification: no pending deferrals"
    assert any(line.startswith("  SUSPECT s1 #77: tests/test_top.py::test_x") for line in lines)


def test_board_shows_pending_deferrals_and_that_consume_is_manual(tmp_path):
    ledger = tmp_path / "l.json"
    bc.record_deferral("a", ["tests/test_a.py"], ledger, files=["src/a.py"], unverified=["tests/test_a.py"])
    bc.record_deferral("b", ["tests/test_b.py"], ledger, files=["src/b.py"])
    line = bc.board_lines(ledger)[0]
    assert line.startswith("batch certification: 2 pending deferral(s), 1 with ship-UNVERIFIED files")
    assert "batch_certify.py reconcile-hosted" in line  # #3766: hosted evidence, no local pytest
