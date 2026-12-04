"""Ship hook and deferral consumer (#3271): deferral must never mean skipped."""
from __future__ import annotations

import json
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


def test_ship_runs_depth_one_and_defers_the_rest_durably(tmp_path):
    repo, ledger = _repo(tmp_path), tmp_path / "l.json"
    extra, note = si.extra_tests(["src/leaf.py"], [], root=repo, sha="abc", ledger=ledger)
    assert extra == ["tests/test_leaf.py"]  # direct importer runs now
    entry = json.loads(ledger.read_text())["abc"]
    assert entry["verdict"] == "deferred" and entry["tests"] == ["tests/test_mid.py", "tests/test_top.py"]
    assert entry["files"] == ["src/leaf.py"] and "deferred 2" in note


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


def test_timer_units_run_consume_and_are_bounded():
    service, tmr = timer.units(Path("/r"), interval_min=30)
    assert "batch_certify.py consume" in service and "Nice=19" in service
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
