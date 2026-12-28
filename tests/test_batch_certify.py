"""Result cache and batch certifier (#2314): run the union once, exact-SHA verdicts, bisect."""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import batch_certify as bc  # noqa: E402
import impact_select as imp  # noqa: E402
import result_cache as rc  # noqa: E402

FILES = {
    "src/a.py": "A = 1\n",
    "src/b.py": "import a\n",
    "tests/conftest.py": "",
    "tests/test_a.py": "import a\n",
    "tests/test_b.py": "import b\n",
}


def _repo(tmp_path: Path, files=FILES) -> Path:
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


def test_cache_key_changes_with_test_or_any_dependency(tmp_path):
    repo = _repo(tmp_path)
    k1 = rc.key_for("tests/test_b.py", imp.build_index(repo))
    (repo / "src/a.py").write_text("A = 2\n")  # transitive dependency
    k2 = rc.key_for("tests/test_b.py", imp.build_index(repo))
    assert k1 != k2
    assert rc.key_for("tests/test_a.py", imp.build_index(repo)) != k1


def test_only_passes_are_cached_and_hit_skips(tmp_path):
    repo = _repo(tmp_path)
    cache = rc.ResultCache(tmp_path / "rc.json")
    idx = imp.build_index(repo)
    cache.record("tests/test_a.py", idx, passed=True)
    cache.record("tests/test_b.py", idx, passed=False)
    cache.save()
    again = rc.ResultCache(tmp_path / "rc.json")
    assert again.hit("tests/test_a.py", idx) and not again.hit("tests/test_b.py", idx)
    (repo / "src/a.py").write_text("A = 9\n")
    assert not again.hit("tests/test_a.py", imp.build_index(repo))


def test_shards_are_balanced_and_bounded():
    shards = bc.shard([f"t{i}" for i in range(10)], 3)
    assert len(shards) == 3 and sorted(sum(shards, [])) == sorted(f"t{i}" for i in range(10))
    assert bc.shard(["t"], 4) == [["t"]]
    assert bc.shard([], 4) == []


def test_green_batch_certifies_every_commit_once_with_exact_sha(tmp_path):
    repo = _repo(tmp_path)
    calls = []

    def runner(tests):
        calls.append(list(tests))
        return []  # no failures

    ledger = tmp_path / "ledger.json"
    out = bc.certify(["c1", "c2"], {"c1": ["src/a.py"], "c2": ["src/b.py"]}, tip="tip",
                     repo=repo, runner=runner, ledger=ledger, cache=rc.ResultCache(None))
    assert len(calls) == 1 and sorted(calls[0]) == ["tests/test_a.py", "tests/test_b.py"]
    assert {v["verdict"] for v in out.values()} == {"certified"}
    stored = json.loads(ledger.read_text())
    assert stored["c1"]["tip"] == "tip" and stored["c2"]["verdict"] == "certified"


def test_cache_hit_means_no_rerun(tmp_path):
    repo = _repo(tmp_path)
    cache = rc.ResultCache(tmp_path / "rc.json")
    seen = []
    kw = dict(tip="t", repo=repo, ledger=tmp_path / "l.json", cache=cache)
    bc.certify(["c1"], {"c1": ["src/a.py"]}, runner=lambda t: seen.append(t) or [], **kw)
    bc.certify(["c1"], {"c1": ["src/a.py"]}, runner=lambda t: seen.append(t) or [], **kw)
    assert len(seen) == 1  # second batch: everything cached, runner never called


def test_failure_is_bisected_to_the_first_bad_commit(tmp_path):
    repo = _repo(tmp_path)
    shas = ["c1", "c2", "c3", "c4"]
    changed = {s: ["src/a.py"] for s in shas}
    bad_from = "c3"

    def runner(tests):
        return ["tests/test_a.py::test_x"]

    def fails_at(sha, failing):
        return shas.index(sha) >= shas.index(bad_from)

    out = bc.certify(shas, changed, tip="c4", repo=repo, runner=runner, ledger=tmp_path / "l.json",
                     cache=rc.ResultCache(None), fails_at=fails_at, quarantine=tmp_path / "none.json")
    assert out["c3"]["verdict"] == "failed" and out["c3"]["tests"] == ["tests/test_a.py::test_x"]
    assert out["c1"]["verdict"] == out["c2"]["verdict"] == "certified"
    assert out["c4"]["verdict"] == "blocked-by-c3"


def test_quarantined_failure_is_not_new(tmp_path):
    repo = _repo(tmp_path)
    q = tmp_path / "q.json"
    q.write_text(json.dumps({"entries": {"tests/test_a.py::test_x": {"owner": "o", "ticket": 1, "expires": "2999-01-01"}}}))
    out = bc.certify(["c1"], {"c1": ["src/a.py"]}, tip="c1", repo=repo, ledger=tmp_path / "l.json",
                     runner=lambda t: ["tests/test_a.py::test_x"], cache=rc.ResultCache(None), quarantine=q)
    assert out["c1"]["verdict"] == "certified" and out["c1"]["quarantined"] == ["tests/test_a.py::test_x"]


def test_deferral_is_recorded_durably_and_replaced_by_verdict(tmp_path):
    ledger = tmp_path / "l.json"
    bc.record_deferral("abc", ["tests/test_a.py"], ledger)
    assert json.loads(ledger.read_text())["abc"]["verdict"] == "deferred"
    repo = _repo(tmp_path)
    bc.certify(["abc"], {"abc": ["src/a.py"]}, tip="abc", repo=repo, ledger=ledger,
               runner=lambda t: [], cache=rc.ResultCache(None))
    assert json.loads(ledger.read_text())["abc"]["verdict"] == "certified"


class _Permit:
    released = 0

    def release(self):
        type(self).released += 1


def _fake_permit(monkeypatch, slots=3):
    acquired = []
    monkeypatch.setattr(bc.process_budget, "default_slots", lambda *a, **k: slots)
    monkeypatch.setattr(bc.process_budget, "acquire",
                        lambda s, wait, root=None, weight=1: acquired.append(weight) or _Permit())
    return acquired


def _write_junit(cmd, *, outcome="passed"):
    from xml.etree.ElementTree import Element, SubElement, ElementTree

    suite = Element("testsuite")
    for path in [c for c in cmd if c.startswith("tests/") and c.endswith(".py")]:
        case = SubElement(suite, "testcase", classname=path[:-3].replace("/", "."), name="test_case")
        if outcome != "passed":
            SubElement(case, outcome)
    ElementTree(suite).write(cmd[cmd.index("--junitxml") + 1], encoding="utf-8")
    Path(cmd[2]).write_text(json.dumps({"version": 1, "passed": {
        path: 1 for path in cmd if path.startswith("tests/") and path.endswith(".py")
        and outcome == "passed"}}), encoding="utf-8")


def _fake_budget(monkeypatch, script):
    """Replace process_budget.run_bounded; *script* maps a test file to a (status, rc, out) result."""
    calls = []

    def fake(cmd, *, timeout, wait, **kw):
        calls.append({"files": [c for c in cmd if c.endswith(".py") and c.startswith("tests/")],
                      "timeout": timeout, "wait": wait})
        f = calls[-1]["files"][0]
        if script[f][:2] == ("ok", 0):
            _write_junit(cmd)
        return bc.process_budget.Result(*script[f])

    monkeypatch.setattr(bc.process_budget, "run_bounded", fake)
    _fake_permit(monkeypatch)
    return calls


def test_runner_checkpoints_passes_before_a_later_timeout(monkeypatch):
    calls = _fake_budget(monkeypatch, {"tests/test_a.py": ("ok", 0, ""),
                                       "tests/test_b.py": ("timeout", None, "")})
    passed = []
    run = bc.pytest_runner(shards=1, timeout=7, wait=3, files_per_run=1)
    run.on_pass = passed.extend
    try:
        run(["tests/test_a.py", "tests/test_b.py"])
        raise AssertionError("expected Incomplete")
    except bc.Incomplete:
        pass
    assert passed == ["tests/test_a.py"]  # saved before the timeout, not at the end
    assert calls[0]["timeout"] == 7 and calls[0]["wait"] == 3  # permit wait is separate and configurable


def test_timeout_keeps_progress_and_records_unverified_then_resume_skips(tmp_path):
    repo = _repo(tmp_path)
    cache = rc.ResultCache(tmp_path / "rc.json")
    seen = []

    def runner(tests):
        seen.append(list(tests))
        runner.on_pass(["tests/test_a.py"])
        raise bc.Incomplete("timeout")
    runner.checkpoint = True
    kw = dict(tip="t", repo=repo, ledger=tmp_path / "l.json", cache=cache)
    out = bc.certify(["c1"], {"c1": ["src/a.py"]}, runner=runner, **kw)
    assert out["c1"]["verdict"] == "unverified"
    assert rc.ResultCache(tmp_path / "rc.json").passed.get("tests/test_a.py")  # persisted on disk
    out = bc.certify(["c1"], {"c1": ["src/a.py"]}, runner=lambda t: seen.append(list(t)) or [], **kw)
    assert seen[1] == ["tests/test_b.py"] and out["c1"]["verdict"] == "certified"


def test_red_group_retries_only_unproven_files(monkeypatch):
    calls = []
    def fake(cmd, **kwargs):
        files = [s for s in cmd if s.startswith("tests/")]
        calls.append(files)
        if len(files) == 2:
            return bc.process_budget.Result("failed", 1, "FAILED tests/test_a.py::test_x - AssertionError")
        _write_junit(cmd)
        return bc.process_budget.Result("ok", 0, "1 passed")
    monkeypatch.setattr(bc.process_budget, "run_bounded", fake)
    # Never queue on the real host pool: inside a batch that already holds a slot this
    # waited the full 600 s for a second permit and timed the whole batch out (#3458).
    _fake_permit(monkeypatch)
    passed = []
    run = bc.pytest_runner(shards=1, files_per_run=8)
    run.on_pass = passed.extend
    assert run(["tests/test_a.py", "tests/test_b.py"]) == ["tests/test_a.py::test_x"]
    assert calls == [["tests/test_a.py", "tests/test_b.py"], ["tests/test_b.py"]]
    assert passed == ["tests/test_b.py"]


def test_collection_error_never_checkpoints_a_pass(monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    _fake_budget(monkeypatch, {"tests/test_a.py": ("failed", 2, "ERROR tests/test_a.py")})
    cache = rc.ResultCache(None)
    out = bc.certify(["c1"], {"c1": ["src/a.py"]}, tip="c1", repo=repo,
                     runner=bc.pytest_runner(shards=1), cache=cache)
    assert out["c1"]["verdict"] == "unverified"
    assert not cache.passed


def test_cli_refuses_wrong_or_dirty_checkout(monkeypatch):
    for head, status in [("other", ""), ("tip", " M src/a.py")]:
        def fake(*args):
            if args == ("rev-parse", "target"):
                return "tip"
            if args == ("rev-parse", "HEAD"):
                return head
            if args == ("status", "--porcelain"):
                return status
            raise AssertionError(args)
        monkeypatch.setattr(bc, "_git", fake)
        assert bc.main(["run", "--base", "base", "--tip", "target"]) == 1


def test_concurrent_deferrals_preserve_all_records(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    ledger = tmp_path / "ledger.json"

    def write(i):
        bc.record_deferral(f"sha{i}", [f"tests/test_{i}.py"], ledger)
        bc.record_deferral("shared", [f"tests/test_{i}.py"], ledger)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(24)))
    records = json.loads(ledger.read_text())
    assert len(records) == 25
    assert records["shared"]["tests"] == sorted(f"tests/test_{i}.py" for i in range(24))
    for i in range(24):
        assert records[f"sha{i}"]["tests"] == [f"tests/test_{i}.py"]


def test_corrupt_ledger_is_not_overwritten(tmp_path):
    import pytest

    ledger = tmp_path / "ledger.json"
    ledger.write_text("{broken")
    with pytest.raises(ValueError):
        bc.record_deferral("sha", ["tests/test_a.py"], ledger)
    assert ledger.read_text() == "{broken"


def test_status_requires_unambiguous_sha_and_prints_identity(tmp_path, monkeypatch, capsys):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"abc123": {"verdict": "certified"},
                                  "abc456": {"verdict": "unverified"}}))
    monkeypatch.setattr(bc, "ledger_path", lambda: ledger)
    assert bc.main(["status", "abc"]) == 1
    assert "ambiguous" in capsys.readouterr().out
    assert bc.main(["status", "abc123"]) == 0
    assert json.loads(capsys.readouterr().out)["sha"] == "abc123"
    assert bc.main(["status", "abc4"]) == 1
    assert json.loads(capsys.readouterr().out)["verdict"] == "unverified"


def test_one_slot_means_one_shard_one_permit_held_for_the_whole_batch(monkeypatch):
    ran = []

    def fake(cmd, *, timeout, wait, permit=None, **kw):
        ran.append(permit)
        _write_junit(cmd)
        return bc.process_budget.Result("ok", 0, "")

    monkeypatch.setattr(bc.process_budget, "run_bounded", fake)
    acquired = _fake_permit(monkeypatch, slots=1)
    _Permit.released = 0
    run = bc.pytest_runner(shards=3, files_per_run=1)
    assert run(["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]) == []
    assert acquired == [1]  # one acquisition, weight 1, not one per shard or per group
    assert len(ran) == 3 and all(p is ran[0] and p is not None for p in ran)  # shared, never re-queued
    assert _Permit.released == 1


def test_batch_permit_wait_is_unverified_not_green(monkeypatch):
    def refuse(*a, **k):
        raise bc.process_budget.BudgetWaitExceeded("no permit")

    monkeypatch.setattr(bc.process_budget, "default_slots", lambda *a, **k: 2)
    monkeypatch.setattr(bc.process_budget, "acquire", refuse)
    try:
        bc.pytest_runner(shards=3)(["tests/test_a.py"])
        raise AssertionError("expected Incomplete")
    except bc.Incomplete as exc:
        assert "budget-wait" in str(exc)


def test_batch_reuses_selection_for_identical_path_sets_and_stamp_flag(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    select = imp.select
    calls = []

    def counted(paths, *args, **kwargs):
        calls.append((tuple(paths), kwargs["stamp_only"]))
        return select(paths, *args, **kwargs)

    monkeypatch.setattr(imp, "select", counted)
    commits = [f"commit-{i}" for i in range(200)]
    changed = {sha: ["src/a.py", "src/b.py"] if i % 2 else ["src/b.py", "src/a.py"]
               for i, sha in enumerate(commits)}
    results = bc.certify(commits, changed, tip="tip", repo=repo, runner=lambda tests: [],
                         cache=rc.ResultCache(None))
    assert len(calls) == 1
    assert len(results) == 200
    assert all(row["selection_groups"] == 1 for row in results.values())


def test_cli_run_narrows_a_config_only_pyproject_commit(monkeypatch):
    import pytest
    if sys.version_info < (3, 11):
        pytest.skip("tomllib is 3.11+")
    replies = {("rev-parse", "target"): "tip", ("rev-parse", "HEAD"): "tip", ("status", "--porcelain"): "",
               ("rev-list", "--reverse", "--no-merges", "base..tip"): "c1 c2",
               ("diff-tree", "--no-commit-id", "--name-only", "-r", "c1"): "pyproject.toml src/a.py",
               ("diff-tree", "--no-commit-id", "--name-only", "-r", "c2"): "pyproject.toml",
               ("show", "-U0", "--format=", "c1"): "x", ("show", "-U0", "--format=", "c2"): "x"}
    monkeypatch.setattr(bc, "_git", lambda *args: replies[args])
    old = '[tool.setuptools]\npy-modules = ["a"]\n[project]\nname = "x"\n'
    texts = {"c1^": old, "c1": old.replace('["a"]', '["a", "b"]'),         # py-modules addition
             "c2^": old, "c2": old.replace('name = "x"', 'name = "y"')}     # [project]: fail-closed
    monkeypatch.setattr(bc, "_show", lambda spec: texts[spec.split(":")[0]])
    seen = {}
    monkeypatch.setattr(bc, "certify", lambda commits, changed, **kw: seen.update(changed) or {})
    monkeypatch.setattr(bc, "worktree_fails_at", lambda: None)
    bc.main(["run", "--base", "base", "--tip", "target"])
    assert seen == {"c1": ["src/a.py", imp.PYPROJECT_CONFIG, "src/b.py"], "c2": ["pyproject.toml"]}



def test_cache_context_invalidated_by_config_and_test_mode(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    cache = rc.ResultCache(None)
    test = "tests/test_b.py"
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    idx = imp.build_index(repo)
    cache.record(test, idx, True)
    assert cache.hit(test, idx)
    (repo / "pytest.ini").write_text("[pytest]\naddopts = -x\n")
    assert not cache.hit(test, imp.build_index(repo))
    cache.record(test, imp.build_index(repo), True)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "0")
    assert not cache.hit(test, imp.build_index(repo))


def test_cache_context_fingerprints_installed_dependency_versions(tmp_path, monkeypatch):
    from types import SimpleNamespace

    repo = _repo(tmp_path)
    version = ["1"]
    monkeypatch.setattr(rc.metadata, "distributions", lambda: [
        SimpleNamespace(metadata={"Name": "example"}, version=version[0])])
    before = rc.key_for("tests/test_b.py", imp.build_index(repo))
    version[0] = "2"
    assert rc.key_for("tests/test_b.py", imp.build_index(repo)) != before


def test_cache_context_unknown_is_never_a_hit(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    cache = rc.ResultCache(None)

    def unavailable(root):
        raise OSError("missing context")

    monkeypatch.setattr(rc, "context_fingerprint", unavailable)
    idx = imp.build_index(repo)
    cache.record("tests/test_b.py", idx, True)
    assert not cache.hit("tests/test_b.py", idx)
    assert not cache.passed


# ---------------------------------------------------------------- hosted evidence (#3766)

def _hosted(run_id, sha, cases):
    return bc.hosted_run(run_id, sha, f"https://ci/{run_id}", [cases])


def _ancestry(pairs):
    return lambda old, new: old == new or (old, new) in pairs


def test_hosted_pass_drains_deferral_without_any_local_pytest(tmp_path, monkeypatch):
    """A descendant hosted run with passing JUnit certifies; pytest is never invoked."""
    monkeypatch.setattr(bc.process_budget, "run_bounded",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("local pytest ran")))
    ledger = tmp_path / "l.json"
    bc.record_deferral("a" * 40, ["tests/test_a.py", "tests/sub/test_b.py"], ledger,
                       files=["src/a.py"], issue=7, unverified=["tests/test_a.py"])
    run = _hosted(5, "t" * 40, [("tests.test_a", "test_x", "passed"), ("tests.test_a", "test_y", "skipped"),
                                ("tests.sub.test_b.TestB", "test_z", "passed")])
    out = bc.reconcile_hosted(ledger, [run], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                              exists=lambda sha, path: True)
    entry = json.loads(ledger.read_text())["a" * 40]
    assert out["a" * 40] == entry
    assert entry["verdict"] == "certified" and entry["tip"] == "t" * 40 and entry["source"] == "hosted"
    assert entry["runs"] == ["https://ci/5"] and entry["issue"] == 7 and entry["tests"] == 2


def test_red_skipped_and_unreported_files_stay_deferred_and_visible(tmp_path):
    ledger = tmp_path / "l.json"
    tests = ["tests/test_ok.py", "tests/test_red.py", "tests/test_skip.py", "tests/test_absent.py"]
    bc.record_deferral("a" * 40, tests, ledger, unverified=["tests/test_ok.py", "tests/test_skip.py"])
    run = _hosted(5, "t" * 40, [("tests.test_ok", "t", "passed"), ("tests.test_red", "t1", "passed"),
                                ("tests.test_red", "t2", "failure"), ("tests.test_skip", "t", "skipped")])
    bc.reconcile_hosted(ledger, [run], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                        exists=lambda sha, path: True)
    entry = json.loads(ledger.read_text())["a" * 40]
    assert entry["verdict"] == "deferred"
    assert entry["tests"] == ["tests/test_absent.py", "tests/test_red.py", "tests/test_skip.py"]
    assert entry["hosted"] == {"drained": 1, "red": ["tests/test_red.py"], "runs": ["https://ci/5"]}
    assert entry["unverified"] == ["tests/test_skip.py"]
    assert bc.pending_deferrals(ledger)  # still counted, never silently green
    assert "1 red in hosted CI" in bc.board_lines(ledger)[0]


def test_non_descendant_runs_and_off_develop_shas_are_never_evidence(tmp_path):
    ledger = tmp_path / "l.json"
    bc.record_deferral("a" * 40, ["tests/test_a.py"], ledger)
    run = _hosted(5, "t" * 40, [("tests.test_a", "t", "passed")])
    assert bc.reconcile_hosted(ledger, [run], is_ancestor=_ancestry(set()),
                               exists=lambda sha, path: True) == {}
    assert json.loads(ledger.read_text())["a" * 40]["verdict"] == "deferred"


def test_file_deleted_at_the_tested_tip_is_no_longer_owed(tmp_path):
    ledger = tmp_path / "l.json"
    bc.record_deferral("a" * 40, ["tests/test_a.py", "tests/test_gone.py"], ledger)
    run = _hosted(5, "t" * 40, [("tests.test_a", "t", "passed")])
    bc.reconcile_hosted(ledger, [run], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                        exists=lambda sha, path: path != "tests/test_gone.py")
    entry = json.loads(ledger.read_text())["a" * 40]
    assert entry["verdict"] == "certified" and entry["gone"] == 1 and entry["tests"] == 1


def test_older_descendant_pass_discharges_a_file_red_at_the_newest_tip(tmp_path):
    """Evidence accumulates across descendant runs; a later red never blames the deferred commit."""
    ledger = tmp_path / "l.json"
    bc.record_deferral("a" * 40, ["tests/test_a.py"], ledger)
    newest = _hosted(9, "n" * 40, [("tests.test_a", "t", "failure")])
    older = _hosted(5, "o" * 40, [("tests.test_a", "t", "passed")])
    pairs = {("a" * 40, "n" * 40), ("a" * 40, "o" * 40)}
    bc.reconcile_hosted(ledger, [newest, older], is_ancestor=_ancestry(pairs), exists=lambda s, p: True)
    entry = json.loads(ledger.read_text())["a" * 40]
    assert entry["verdict"] == "certified" and entry["tip"] == "o" * 40


def test_dry_run_writes_nothing_and_concurrent_deferral_is_not_lost(tmp_path):
    ledger = tmp_path / "l.json"
    bc.record_deferral("a" * 40, ["tests/test_a.py", "tests/test_b.py"], ledger)
    run = _hosted(5, "t" * 40, [("tests.test_a", "t", "passed")])
    before = ledger.read_text()
    out = bc.reconcile_hosted(ledger, [run], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                              exists=lambda s, p: True, dry_run=True)
    assert out["a" * 40]["tests"] == ["tests/test_b.py"] and ledger.read_text() == before
    # The drain reads the ledger under its lock: a deferral added before it is kept.
    bc.record_deferral("a" * 40, ["tests/test_c.py"], ledger)
    bc.reconcile_hosted(ledger, [run], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                        exists=lambda s, p: True)
    assert json.loads(ledger.read_text())["a" * 40]["tests"] == ["tests/test_b.py", "tests/test_c.py"]


def test_reconcile_judges_outside_the_lock_and_never_overwrites_a_ledger_changed_meanwhile(tmp_path, monkeypatch):
    monkeypatch.setattr(bc, "LEDGER_LOCK_SECONDS", 1)  # a held lock would fail the mid-compute writes
    ledger = tmp_path / "ledger.json"
    test = "tests/test_a.py"
    for sha in ("grown", "quiet"):
        bc.record_deferral(sha, [test], ledger)
    wrote = []

    def ancestor(_old, _new):
        if not wrote:
            wrote.append(True)
            bc.record_deferral("grown", ["tests/test_late.py"], ledger)
            bc.record_deferral("new", [test], ledger)
        return True
    skipped = set()
    out = bc.reconcile_hosted(ledger, [_hosted(1, "tip", [("tests.test_a", "t", "passed")])],
                              is_ancestor=ancestor, exists=lambda *_: True, skipped=skipped)
    data = json.loads(ledger.read_text())
    assert set(out) == {"quiet"} and data["quiet"]["verdict"] == "certified"
    assert data["grown"]["verdict"] == "deferred" and data["grown"]["tests"] == [test, "tests/test_late.py"]
    assert data["new"]["verdict"] == "deferred" and skipped == {"grown", "new"}


def test_supersede_asks_outside_the_lock_and_leaves_changed_or_skipped_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(bc, "LEDGER_LOCK_SECONDS", 1)
    ledger = tmp_path / "ledger.json"
    for sha in ("grown", "verdict", "quiet", "held"):
        bc.record_deferral(sha, ["tests/test_a.py"], ledger)
    wrote = []

    def state(_sha):
        if not wrote:
            wrote.append(True)
            bc.record_deferral("grown", ["tests/test_late.py"], ledger)
            bc._store(ledger, {"verdict": {"verdict": "certified", "tip": "t"}})
        return "closed"
    out = bc.supersede_orphans(ledger, is_on_develop=lambda _s: False, pr_state=state,
                               branch_gone=lambda _s: False, skip={"held"})
    data = json.loads(ledger.read_text())
    assert set(out) == {"quiet"} and data["quiet"]["verdict"] == "superseded"
    assert data["grown"]["verdict"] == "deferred" and "tests/test_late.py" in data["grown"]["tests"]
    assert data["verdict"] == {"verdict": "certified", "tip": "t"} and data["held"]["verdict"] == "deferred"


def test_batch_certify_timer_reconciles_hosted_evidence_only():
    """#3766: the periodic unit never runs local pytest; consume stays a manual command."""
    import install_batch_certify_timer as timer
    service, _timer = timer.units(Path("/repo"))
    assert "batch_certify.py reconcile-hosted" in service
    assert " consume" not in service


def test_fetch_skips_plan_only_ticks_once_and_reports_no_evidence(tmp_path, monkeypatch):
    """#3766: per-push plan ticks have no JUnit; they cost one artifacts call ever, then are remembered."""
    tick = {"id": 9, "head_sha": "t" * 40, "conclusion": "success"}
    calls = []

    def gh(path):
        calls.append(path)
        if "/workflows/" in path:
            return {"workflow_runs": [tick]}
        return {"artifacts": []}
    monkeypatch.setattr(bc, "_gh_json", gh)
    assert bc.fetch_hosted_runs("o/r", tmp_path / "c") == []
    first = len(calls)
    assert bc.fetch_hosted_runs("o/r", tmp_path / "c") == []
    assert sum("/artifacts" in c for c in calls[first:]) == 0
    monkeypatch.setattr(bc, "ledger_path", lambda *a: tmp_path / "l.json")
    bc.record_deferral("a" * 40, ["tests/test_a.py"], tmp_path / "l.json")
    monkeypatch.setattr(bc.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": ""})())
    assert bc.main(["reconcile-hosted"]) == 1


def test_cache_reuses_unaffected_pass_but_invalidates_fixture_helper(tmp_path):
    repo = _repo(tmp_path, {**FILES, "tests/conftest.py": "import helper\n",
                            "tests/helper.py": "import shared\n",
                            "src/shared.py": "VALUE = 1\n",
                            "src/unrelated.py": "VALUE = 1\n"})
    cache = rc.ResultCache(None)
    test = "tests/test_a.py"
    cache.record(test, imp.build_index(repo), True)
    assert cache.hit(test, imp.build_index(repo))
    (repo / "src/unrelated.py").write_text("VALUE = 2\n")
    assert cache.hit(test, imp.build_index(repo))
    (repo / "src/shared.py").write_text("VALUE = 2\n")
    assert not cache.hit(test, imp.build_index(repo))


def test_cache_broken_graph_is_never_a_hit(tmp_path):
    repo = _repo(tmp_path)
    cache = rc.ResultCache(None)
    test = "tests/test_a.py"
    cache.record(test, imp.build_index(repo), True)
    (repo / "src/broken.py").write_text("def invalid(\n")
    idx = imp.build_index(repo)
    assert idx.broken
    assert not cache.hit(test, idx)
    assert rc.key_for("tests/missing.py", idx) is None
    cache.record(test, idx, True)
    assert not cache.passed


def test_junit_cache_evidence_rejects_missing_ambiguous_or_red_results(tmp_path):
    import pytest

    group = ["tests/test_a.py", "tests/test_b.py"]
    report, receipt = tmp_path / "report.xml", tmp_path / "positive.json"
    def put_receipt(paths):
        receipt.write_text(json.dumps({"version": 1, "passed": {p: 1 for p in paths}}))
    put_receipt(group)
    with pytest.raises(bc.Incomplete):
        bc.positive_cache_files(report, group, "", receipt)
    a = '<testcase classname="tests.test_a" name="test_a"/>'
    b = '<testcase classname="tests.test_b.TestB" name="test_b"/>'
    def put(*cases):
        report.write_text("<testsuite>" + "".join(cases) + "</testsuite>")
    put(a, b)
    assert bc.positive_cache_files(report, group, "2 passed", receipt) == group
    assert bc.positive_cache_files(report, group, "2 passed, 3 deselected", receipt) == []
    put(a, b.replace("/>", "><skipped/></testcase>"))
    put_receipt(group[:1])
    assert bc.positive_cache_files(report, group, "1 passed, 1 skipped", receipt) == group[:1]
    put_receipt(group)
    for cases in [(a,), (a, a, b), (a, b.replace("tests.test_b", "tests.other")),
                  (a, b.replace("/>", "><failure/></testcase>"))]:
        put(*cases)
        with pytest.raises(bc.Incomplete):
            bc.positive_cache_files(report, group, "", receipt)
    put(a, b)
    receipt.write_text(json.dumps({"version": 1, "passed": {group[0]: 2}}))
    with pytest.raises(bc.Incomplete):
        bc.positive_cache_files(report, group, "", receipt)


def test_exit_zero_without_junit_does_not_certify_or_cache(monkeypatch, tmp_path):
    _fake_permit(monkeypatch)
    monkeypatch.setattr(bc.process_budget, "run_bounded",
                        lambda *a, **k: bc.process_budget.Result("ok", 0, "1 passed"))
    cache = rc.ResultCache(None)
    out = bc.certify(["c1"], {"c1": ["src/a.py"]}, tip="t", repo=_repo(tmp_path),
                     cache=cache, runner=bc.pytest_runner(shards=1))
    assert out["c1"]["verdict"] == "unverified"
    assert not cache.passed


def test_old_exit_code_only_records_are_not_reused(tmp_path):
    path = tmp_path / "old-cache.json"
    path.write_text(json.dumps({"version": 3, "passed": {"tests/test_a.py": "old"}}))
    assert not rc.ResultCache(path).passed


def test_red_batch_reuses_only_complete_passing_siblings(monkeypatch):
    calls, passed = [], []
    def fake(cmd, **kwargs):
        files = [s for s in cmd if s.startswith("tests/")]
        calls.append(files)
        if len(files) == 3:
            report = Path(cmd[cmd.index("--junitxml") + 1])
            report.write_text('<testsuite><testcase classname="tests.test_a" name="x">'
                              '<failure/></testcase><testcase classname="tests.test_b" name="x"/>'
                              '<testcase classname="tests.test_c" name="x"/></testsuite>')
            # C has a passing case, but its collection was not fully executed.
            Path(cmd[2]).write_text(json.dumps({"version": 1, "passed": {"tests/test_b.py": 1}}))
            return bc.process_budget.Result("failed", 1, "FAILED tests/test_a.py::x - AssertionError")
        _write_junit(cmd)
        return bc.process_budget.Result("ok", 0, "1 passed")
    monkeypatch.setattr(bc.process_budget, "run_bounded", fake)
    _fake_permit(monkeypatch)
    run = bc.pytest_runner(shards=1, files_per_run=8)
    run.on_pass = passed.extend
    assert run(["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]) == ["tests/test_a.py::x"]
    assert calls == [["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"], ["tests/test_c.py"]]
    assert passed == ["tests/test_b.py", "tests/test_c.py"]


def test_real_positive_receipt_launcher_does_not_cache_skipped_or_red_files(tmp_path, monkeypatch):
    import os
    import subprocess

    # The synthetic child is a separate pytest session. Inherited outer
    # selection, plugins or basetemp must not suppress cases or erase its input
    # and output. Keep the inherited receiver/network safety fence intact.
    monkeypatch.setenv("PYTEST_ADDOPTS", "--collect-only")
    monkeypatch.setenv("PYTEST_PLUGINS", "nonexistent_outer_pytest_plugin")
    env = os.environ.copy()
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_XDIST_WORKER",
                "PYTEST_XDIST_WORKER_COUNT", "PYTEST_XDIST_TESTRUNUID"):
        env.pop(key, None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    # conftest isolates HOME, which hides a user-site pytest from the child interpreter.
    import site
    if site.ENABLE_USER_SITE and site.USER_BASE:
        env.setdefault("PYTHONUSERBASE", site.USER_BASE)
    config = tmp_path / "pytest.ini"
    config.write_text("[pytest]\n", encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_pass(): assert True\n")
    (tests / "test_b.py").write_text("def test_red(): assert False\n")
    (tests / "test_c.py").write_text("import pytest\n@pytest.mark.skip(reason='skip')\ndef test_skip(): pass\n")
    receipt, report = tmp_path / "receipt.json", tmp_path / "junit.xml"
    launcher = Path(bc.__file__).with_name("batch_pytest_receipt.py")
    group = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]
    run = subprocess.run([sys.executable, str(launcher), str(receipt), "-q",
                          "-c", str(config), "--basetemp", str(tmp_path / "child-tmp"),
                          "--maxfail=0", "--junitxml", str(report), *group], cwd=tmp_path,
                         env=env, capture_output=True, text=True, timeout=45)
    diagnostics = (run.stdout + run.stderr)[-6000:]
    assert run.returncode == 1, diagnostics
    assert report.is_file() and receipt.is_file(), diagnostics
    assert bc.positive_cache_files(report, group, run.stdout, receipt, allow_red=True) == group[:1]
    import hashlib

    raw = receipt.read_bytes()
    expected = {"tests/test_a.py::test_pass", "tests/test_b.py::test_red",
                "tests/test_c.py::test_skip"}
    assert rc.read_hosted_case_receipt(raw, receipt_sha256=hashlib.sha256(raw).hexdigest(),
                                      expected_cases=expected) == {
        "tests/test_a.py::test_pass": "passed", "tests/test_b.py::test_red": "failed",
        "tests/test_c.py::test_skip": "skipped"}


def test_hosted_case_receipt_is_written_under_xdist(tmp_path):
    """The hosted regression lane runs ``-n``: its controller collects nothing itself (#7456)."""
    pytest.importorskip("xdist")
    import hashlib
    import os
    import subprocess

    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "SMOOTHCAST_PYTEST"))}
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    import site
    if site.ENABLE_USER_SITE and site.USER_BASE:
        env.setdefault("PYTHONUSERBASE", site.USER_BASE)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_pass(): assert True\n")
    (tests / "test_b.py").write_text("def test_red(): assert False\n")
    receipt = tmp_path / "receipt.json"
    launcher = Path(bc.__file__).with_name("batch_pytest_receipt.py")
    run = subprocess.run([sys.executable, str(launcher), str(receipt), "-q", "-p", "xdist.plugin",
                          "-n", "2", "-c", str(tmp_path / "pytest.ini"),
                          "--basetemp", str(tmp_path / "child-tmp"), "tests/test_a.py", "tests/test_b.py"],
                         cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 1, (run.stdout + run.stderr)[-4000:]
    raw = receipt.read_bytes()
    assert rc.read_hosted_case_receipt(
        raw, receipt_sha256=hashlib.sha256(raw).hexdigest(),
        expected_cases={"tests/test_a.py::test_pass", "tests/test_b.py::test_red"}) == {
        "tests/test_a.py::test_pass": "passed", "tests/test_b.py::test_red": "failed"}



def _hosted_git(repo, *args):
    import subprocess

    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
        cwd=repo, check=True, capture_output=True,
    ).stdout


def _hosted_commit(repo):
    _hosted_git(repo, "add", "-A")
    _hosted_git(repo, "commit", "-m", "fixture")


def test_hosted_repository_fingerprint_tracks_assets_and_collection(tmp_path):
    repo = _repo(tmp_path)
    # Canonical bytes even on Windows; this fixture deliberately controls EOLs.
    for rel, source in FILES.items():
        (repo / rel).write_bytes(source.encode())
    _hosted_git(repo, "init")
    asset = repo / "src" / "player.js"
    asset.write_bytes(b"const player = 1;\n")
    _hosted_commit(repo)
    full = rc.hosted_repository_fingerprint(imp.build_index(repo))
    assert full is not None
    first = rc.hosted_repository_fingerprint(imp.build_index(repo), include_indexed=False)
    assert first is not None
    # Python contents are handled by the per-test import key, not by this
    # global supplement; Python path additions still change collection topology.
    (repo / "src/a.py").write_bytes(b"A = 2\n")
    _hosted_commit(repo)
    assert rc.hosted_repository_fingerprint(imp.build_index(repo), include_indexed=False) == first
    after_python = rc.hosted_repository_fingerprint(imp.build_index(repo))
    assert after_python is not None and after_python != full
    asset.write_bytes(b"const player = 2;\n")
    _hosted_commit(repo)
    changed = rc.hosted_repository_fingerprint(imp.build_index(repo), include_indexed=False)
    assert changed is not None and changed != first
    extra = repo / "tests/test_new.py"
    extra.write_bytes(b"def test_new(): pass\n")
    _hosted_commit(repo)
    added = rc.hosted_repository_fingerprint(imp.build_index(repo), include_indexed=False)
    assert added is not None and added != changed
    extra.unlink()
    _hosted_commit(repo)
    assert rc.hosted_repository_fingerprint(imp.build_index(repo), include_indexed=False) == changed
    asset.unlink()
    _hosted_commit(repo)
    removed = rc.hosted_repository_fingerprint(imp.build_index(repo), include_indexed=False)
    assert removed is not None and removed != changed


def test_hosted_repository_fingerprint_rejects_dirty_stale_or_hidden_inputs(tmp_path):
    repo = _repo(tmp_path)
    # Canonical bytes even on Windows; this fixture deliberately controls EOLs.
    for rel, source in FILES.items():
        (repo / rel).write_bytes(source.encode())
    assert rc.hosted_repository_fingerprint(imp.build_index(repo)) is None
    _hosted_git(repo, "init")
    _hosted_commit(repo)
    idx = imp.build_index(repo)
    assert rc.hosted_repository_fingerprint(idx) is not None
    unknown = repo / "fixture.json"
    unknown.write_bytes(b"{}")
    assert rc.hosted_repository_fingerprint(idx) is None
    unknown.unlink()
    (repo / "src/a.py").write_bytes(b"A = 3\n")
    assert rc.hosted_repository_fingerprint(idx) is None
    _hosted_commit(repo)
    assert rc.hosted_repository_fingerprint(idx) is None
    current = imp.build_index(repo)
    assert rc.hosted_repository_fingerprint(current) is not None
    _hosted_git(repo, "update-index", "--assume-unchanged", "src/a.py")
    assert rc.hosted_repository_fingerprint(current) is None



def test_hosted_repository_fingerprint_rejects_clean_filtered_checkout(tmp_path):
    repo = _repo(tmp_path)
    # Canonical bytes even on Windows; this fixture deliberately controls EOLs.
    for rel, source in FILES.items():
        (repo / rel).write_bytes(source.encode())
    _hosted_git(repo, "init")
    (repo / ".gitattributes").write_bytes(b"*.py text eol=crlf\n")
    # Write canonical LF bytes, commit, then request the actual CRLF checkout.
    for rel in FILES:
        (repo / rel).write_bytes(FILES[rel].encode())
    _hosted_commit(repo)
    idx = imp.build_index(repo)
    assert rc.hosted_repository_fingerprint(idx) is not None
    (repo / "src/a.py").unlink()
    _hosted_git(repo, "checkout", "--", "src/a.py")
    assert (repo / "src/a.py").read_bytes() == b"A = 1\r\n"
    assert _hosted_git(repo, "status", "--porcelain") == b""
    assert rc.hosted_repository_fingerprint(idx) is None
    assert rc.hosted_repository_fingerprint(imp.build_index(repo)) is None


def test_hosted_observations_require_verified_current_complete_pass():
    from dataclasses import replace

    row = rc.HostedObservation(
        case="tests/test_a.py::test_a", input_key="a" * 64,
        environment_key="b" * 64, selector_key="c" * 64, source_sha="d" * 40,
        run_id=10, attempt=1, artifact_sha256="e" * 64,
        completed_at=1000, outcome="passed", complete=True)

    def lookup(rows, **overrides):
        kwargs = dict(case=row.case, input_key=row.input_key,
                      environment_key=row.environment_key, selector_key=row.selector_key,
                      now=1100, verify=lambda observation: True)
        kwargs.update(overrides)
        return rc.reusable_hosted_observation(rows, **kwargs)

    assert lookup([row]) == row
    assert lookup([row], verify=lambda observation: False) is None
    assert lookup([row], now=1000 + 7 * 24 * 60 * 60 + 1) is None
    assert lookup([row], now=999) is None
    assert lookup([row], input_key="f" * 64) is None
    assert lookup([row], environment_key="f" * 64) is None
    assert lookup([row], selector_key="f" * 64) is None
    assert lookup([replace(row, complete=False)]) is None
    assert lookup([replace(row, artifact_sha256="invalid")]) is None
    for outcome in ("failed", "error", "skipped", "xfail", "incomplete"):
        newer = replace(row, outcome=outcome, attempt=2, completed_at=1050)
        assert lookup([row, newer]) is None
        assert lookup([newer, row]) is None
        assert lookup([row, newer], verify=lambda observation: observation == row) is None
    assert lookup([row, replace(row, outcome="failed")]) is None
    changed = replace(row, input_key="f" * 64, run_id=11, completed_at=1050)
    assert lookup([changed, row]) is None
    assert lookup([row, changed], input_key=changed.input_key) == changed


def test_hosted_case_receipt_requires_complete_independent_collection_and_digest():
    import hashlib

    node = "tests/test_a.py::test_a"
    good = [["setup", "passed"], ["call", "passed"], ["teardown", "passed"]]
    data = {"version": 1, "passed": {"tests/test_a.py": 1},
            "case_receipt": {"version": 1, "exitstatus": 0,
                             "collected": [node], "phases": {node: good}}}

    def check(expected=None):
        raw = json.dumps(data).encode()
        return rc.read_hosted_case_receipt(
            raw, receipt_sha256=hashlib.sha256(raw).hexdigest(),
            expected_cases={node} if expected is None else expected)

    assert check() == {node: "passed"}
    assert check({node, "tests/test_a.py::test_b"}) is None
    raw = json.dumps(data).encode()
    assert rc.read_hosted_case_receipt(
        raw, receipt_sha256="0" * 64, expected_cases={node}) is None
    receipt = data["case_receipt"]
    receipt["collected"] = [node, node]
    assert check() is None
    receipt["collected"] = [node]
    receipt["phases"][node] = good[:2]
    assert check() is None  # missing teardown contradicts green exit
    receipt["exitstatus"] = 1
    assert check() == {node: "incomplete"}
    receipt["phases"][node] = [good[0], good[0], good[2]]
    assert check() is None
    receipt["phases"][node] = [good[0], ["call", "xfail-or-xpass"], good[2]]
    assert check() == {node: "xfail"}
    raw = b'{"version":1,"version":1}'
    assert rc.read_hosted_case_receipt(
        raw, receipt_sha256=hashlib.sha256(raw).hexdigest(), expected_cases={node}) is None


# ---- forward-only certified pointer (#5616) ----------------------------------------------
H = [f"{i:040x}" for i in range(1, 9)]          # first-parent history, oldest first


def _led(**verdicts):
    return {H[int(k[1:])]: {"verdict": v} for k, v in verdicts.items()}


def test_pointer_advances_to_the_tip_when_everything_after_it_is_certified_or_unrecorded():
    d = bc.pointer_decision(_led(c3="certified", c5="certified"), H, H[1])
    assert (d.target, d.advance, d.blocked_by) == (H[-1], 6, None)
    assert d.unrecorded == 4          # commits with no entry owe nothing and are counted


def test_pointer_never_moves_backward_or_sideways():
    assert bc.pointer_decision({}, H, H[-1]).target is None
    assert bc.pointer_decision({}, H, H[-1]).reason == "up to date"
    assert bc.pointer_decision({}, H, "f" * 40).target is None      # not on first-parent history
    assert bc.pointer_decision({}, H, None).target is None          # nothing to seed from
    assert bc.pointer_decision({}, H, H[3]).target == H[-1]
    assert H.index(bc.pointer_decision({}, H, H[3]).target) > 3


import pytest  # noqa: E402


@pytest.mark.parametrize("verdict", ["deferred", "suspect", "unverified", "failed", "blocked-by-abc"])
def test_pointer_stops_before_any_commit_that_is_not_certified(verdict):
    d = bc.pointer_decision(_led(c4=verdict), H, H[1])
    assert d.target == H[3] and d.blocked_by == H[4]            # stops just before the block
    assert bc.pointer_decision(_led(c2=verdict), H, H[1]).target is None   # block is the next commit
    assert bc.pointer_decision(_led(c2=verdict), H, H[1]).blocked_by == H[2]


def test_pointer_ignores_blockers_at_or_before_the_pointer_and_discharged_deferrals():
    assert bc.pointer_decision(_led(c0="deferred", c1="suspect"), H, H[1]).target == H[-1]
    assert bc.pointer_decision(_led(c4="certified"), H, H[1]).target == H[-1]   # drained = certified


def test_pointer_decision_is_idempotent():
    ledger = _led(c5="deferred")
    first = bc.pointer_decision(ledger, H, H[1])
    again = bc.pointer_decision(ledger, H, first.target)
    assert again.target is None and again.blocked_by == H[5] and first.target == H[4]
    assert bc.pointer_decision(ledger, H, H[1]) == first


def test_pointer_dry_run_prints_the_target_and_never_pushes():
    pushed, out = [], []
    rc_ = bc.run_pointer({}, H, H[1], None, {}, push=False, pusher=pushed.append, now=0, out=out.append)
    assert rc_ == 0 and pushed == []
    assert any(H[-1] in line and "would publish" in line for line in out)
    assert any("dry run" in line for line in out)


def test_pointer_push_requires_the_flag_and_publishes_only_the_decided_target():
    pushed = []
    bc.run_pointer(_led(c6="deferred"), H, H[1], None, {}, push=True, pusher=pushed.append, now=0, out=lambda _l: None)
    assert pushed == [H[5]]
    pushed.clear()
    bc.run_pointer(_led(c2="deferred"), H, H[1], None, {}, push=True, pusher=pushed.append, now=0, out=lambda _l: None)
    assert pushed == []                                   # blocked: nothing is pushed


def test_pointer_lag_counts_commits_and_hours_and_handles_missing_pointer():
    times = {sha: 1_000_000.0 + i * 3600 for i, sha in enumerate(H)}
    lag = bc.pointer_lag(H, H[2], times, now=1_000_000.0 + 10 * 3600)
    assert lag["commits"] == 5
    assert lag["gap_h"] == pytest.approx(5.0) and lag["age_h"] == pytest.approx(8.0)
    assert bc.pointer_lag(H, None, times, 0) is None and bc.pointer_lag(H, "e" * 40, times, 0) is None
    assert "5 commit(s) behind" in bc.pointer_lag_line(lag)
    assert "not published" in bc.pointer_lag_line(None)


def test_pointer_sees_ledger_entries_keyed_by_the_pr_commits_a_merge_brought_in():
    # develop: H0 <- M1 (merges side S1) <- M2; the ledger is keyed by S1, not M1.
    side = "5" * 40
    history = [H[0], H[1], H[2]]
    parents = {H[0]: [], side: [H[0]], H[1]: [H[0], side], H[2]: [H[1]]}
    owned = bc.introduced_map(history, parents)
    assert owned == {H[1]: [side], H[2]: []}
    d = bc.pointer_decision({side: {"verdict": "deferred"}}, history, H[0], owned)
    assert d.target is None and d.blocked_by == side and "in " + H[1][:12] in d.reason
    ok = bc.pointer_decision({side: {"verdict": "certified"}}, history, H[0], owned)
    assert ok.target == H[2]
    assert bc.pointer_decision({side: {"verdict": "deferred"}}, history, H[0]).target == H[2]  # map is required


# ---------------------------------------------------------------- superseded deferrals (#5685)

def _put_sup(ledger, entries):
    ledger.write_text(json.dumps(entries), encoding="utf-8")


def _entries():
    return {"a" * 40: {"verdict": "deferred", "ts": 1, "tests": ["tests/test_a.py"], "files": ["src/a.py"]},
            "b" * 40: {"verdict": "deferred", "ts": 2, "tests": ["tests/test_b.py"]},
            "c" * 40: {"verdict": "deferred", "ts": 3, "tests": ["tests/test_c.py"]},
            "d" * 40: {"verdict": "deferred", "ts": 4, "tests": ["tests/test_d.py"]},
            "e" * 40: {"verdict": "certified", "ts": 5, "tests": 1}}


def test_supersede_reclassifies_only_abandoned_non_develop_commits(tmp_path):
    ledger = tmp_path / "l.json"
    _put_sup(ledger, _entries())
    state = {"a" * 40: "merged", "b" * 40: "open", "c" * 40: None, "d" * 40: "closed"}
    on_develop = {"d" * 40}  # an ancestor of develop is never superseded, whatever its PR says
    out = bc.supersede_orphans(ledger, is_on_develop=lambda s: s in on_develop,
                               pr_state=lambda s: state[s], branch_gone=lambda s: False, now=99)
    data = json.loads(ledger.read_text())
    assert set(out) == {"a" * 40}
    a = data["a" * 40]
    assert a["verdict"] == "superseded" and a["was"] == "deferred" and a["superseded_ts"] == 99
    assert a["tests"] == ["tests/test_a.py"] and a["files"] == ["src/a.py"] and a["ts"] == 1
    for k in "bcd":
        assert data[k * 40]["verdict"] == "deferred"
    assert data["e" * 40]["verdict"] == "certified"


def test_supersede_accepts_a_gone_branch_but_not_when_the_pr_state_is_unknown_and_branch_lives(tmp_path):
    ledger = tmp_path / "l.json"
    _put_sup(ledger, _entries())
    out = bc.supersede_orphans(ledger, is_on_develop=lambda s: False, pr_state=lambda s: None,
                               branch_gone=lambda s: s == "b" * 40, now=9)
    assert set(out) == {"b" * 40}


def test_supersede_never_overrides_an_open_pr_even_if_branch_is_gone(tmp_path):
    ledger = tmp_path / "l.json"
    _put_sup(ledger, _entries())
    assert bc.supersede_orphans(ledger, is_on_develop=lambda s: False, pr_state=lambda s: "open",
                                branch_gone=lambda s: True, now=9) == {}


def test_supersede_drops_abandoned_suspects_from_the_board_but_keeps_landed_and_open_ones(tmp_path):
    ledger = tmp_path / "l.json"
    _put_sup(ledger, {k * 40: {"verdict": "suspect", "ts": 1, "tests": [f"tests/test_{k}.py::test_x"]}
                      for k in "abcf"})
    state = {"a" * 40: "closed", "b" * 40: "closed", "c" * 40: "open", "f" * 40: "merged"}
    bc.supersede_orphans(ledger, is_on_develop=lambda s: s == "b" * 40, pr_state=lambda s: state[s],
                         branch_gone=lambda s: False, now=9)
    data = json.loads(ledger.read_text())
    assert data["a" * 40]["verdict"] == "superseded" and data["a" * 40]["was"] == "suspect"
    assert data["a" * 40]["tests"] == ["tests/test_a.py::test_x"]  # evidence is kept
    text = "\n".join(bc.board_lines(ledger, now=10))
    assert "SUSPECT " + "a" * 12 not in text
    assert all("SUSPECT " + k * 12 in text for k in "bcf")


def test_board_counts_superseded_separately_and_not_as_pending(tmp_path):
    ledger = tmp_path / "l.json"
    data = _entries()
    data["a" * 40] = {**data["a" * 40], "verdict": "superseded", "was": "deferred"}
    _put_sup(ledger, data)
    text = "\n".join(bc.board_lines(ledger, now=100))
    assert "3 pending deferral(s)" in text and "1 superseded" in text


def test_pointer_ignores_superseded_entries_off_the_develop_line():
    ledger = {"s" * 40: {"verdict": "superseded"}}
    hist = ["h0", "h1", "h2"]
    dec = bc.pointer_decision(ledger, hist, "h0", {"h1": [], "h2": []})
    assert dec.target == "h2" and dec.advance


# ---------------------------------------------------------------- MAJOR-gate-only files (F4a)

_MAJOR_SRC = "import pytest\npytestmark = [pytest.mark.e2e, pytest.mark.major_browser,\n    pytest.mark.skipif(not OPT_IN, reason='x')]\n"


def test_major_only_membership_comes_from_the_marker_not_a_list():
    assert bc.is_major_only(_MAJOR_SRC)
    assert bc.is_major_only("@pytest.mark.major_browser\ndef test_x(): pass\n")
    assert not bc.is_major_only("import pytest\n# major_browser mentioned in a comment only\n")
    assert not bc.is_major_only("pytest.mark.skipif(os.environ.get('SMOOTHCAST_BROWSER_SMOKE'))\n")
    assert not bc.is_major_only(None)


def _major_ledger(tmp_path, tests):
    ledger = tmp_path / "l.json"
    ledger.write_text(json.dumps({"a" * 40: {"verdict": "deferred", "ts": 7, "issue": 3, "files": ["src/a.py"],
                                              "tests": tests}}), encoding="utf-8")
    return ledger


def _major_run():
    return _hosted(5, "t" * 40, [("tests.test_ok", "x", "passed")])


def test_deferral_owing_only_major_browser_files_is_waived_with_an_explicit_reason(tmp_path):
    ledger = _major_ledger(tmp_path, ["tests/test_major_a.py", "tests/test_major_b.py"])
    out = bc.reconcile_hosted(ledger, [_major_run()], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                              exists=lambda s, p: True, is_major=lambda p: "major" in p, waiver_tip="d" * 40)
    entry = json.loads(ledger.read_text())["a" * 40]
    assert out["a" * 40] == entry
    assert entry["verdict"] == "certified" and entry["source"] == "major-gate-waiver"
    assert "MAJOR" in entry["waiver"] and entry["waived"] == ["tests/test_major_a.py", "tests/test_major_b.py"]
    assert entry["tip"] == "d" * 40 and entry["issue"] == 3 and entry["files"] == ["src/a.py"]


def test_deferral_owing_any_other_file_stays_pending_even_with_major_files(tmp_path):
    ledger = _major_ledger(tmp_path, ["tests/test_major_a.py", "tests/test_pwa_playwright.py"])
    bc.reconcile_hosted(ledger, [_major_run()], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                        exists=lambda s, p: True, is_major=lambda p: "major" in p)
    entry = json.loads(ledger.read_text())["a" * 40]
    assert entry["verdict"] == "deferred" and entry["tests"] == ["tests/test_major_a.py", "tests/test_pwa_playwright.py"]


def test_hosted_pass_plus_only_major_remainder_is_waived(tmp_path):
    ledger = _major_ledger(tmp_path, ["tests/test_ok.py", "tests/test_major_a.py"])
    bc.reconcile_hosted(ledger, [_major_run()], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                        exists=lambda s, p: True, is_major=lambda p: "major" in p, waiver_tip="d" * 40)
    entry = json.loads(ledger.read_text())["a" * 40]
    assert entry["verdict"] == "certified" and entry["waived"] == ["tests/test_major_a.py"]


def test_no_waiver_without_the_marker_predicate(tmp_path):
    ledger = _major_ledger(tmp_path, ["tests/test_major_a.py"])
    out = bc.reconcile_hosted(ledger, [_major_run()], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                              exists=lambda s, p: True)
    assert out == {} and json.loads(ledger.read_text())["a" * 40]["verdict"] == "deferred"


def _hist(n):
    return [f"{i:040x}" for i in range(n)]


def test_pointer_no_entry_commit_after_cutoff_is_owed():
    h = _hist(5)
    ledger = {h[1]: {"verdict": "certified"}, h[3]: {"verdict": "certified"}}   # h[2] has no entry
    old = bc.pointer_decision(ledger, h, h[0])
    assert old.target == h[4]   # unchanged without a cutoff: no entry owes nothing
    new = bc.pointer_decision(ledger, h, h[0], owed_from=h[2])
    assert new.target == h[1] and new.blocked_by == h[2] and "no certification record" in new.reason


def test_pointer_no_entry_commit_before_cutoff_owes_nothing():
    h = _hist(5)
    ledger = {h[3]: {"verdict": "certified"}, h[4]: {"verdict": "certified"}}
    d = bc.pointer_decision(ledger, h, h[0], owed_from=h[3])
    assert d.target == h[4] and d.blocked_by is None and d.unrecorded == 2   # h[1], h[2] predate the cutoff


def test_pointer_cutoff_not_in_history_is_ignored_safely():
    h = _hist(3)
    assert bc.pointer_decision({}, h, h[0], owed_from="f" * 40).target == h[2]


def test_owed_cutoff_is_derived_from_history_not_hand_listed(monkeypatch):
    h = _hist(4)
    monkeypatch.setattr(bc, "_git", lambda *a: f"{h[2]}\n{h[3]}\n")
    assert bc.owed_cutoff("origin/develop", h) == h[2]
    monkeypatch.setattr(bc, "_git", lambda *a: "")
    assert bc.owed_cutoff("origin/develop", h) is None   # change not on develop yet: nothing is newly owed


def test_owed_cutoff_real_git_merge_with_marker_on_a_side_branch(tmp_path, monkeypatch):
    import subprocess as sp

    def git(*a):
        return sp.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=tmp_path,
                      capture_output=True, text=True, check=True).stdout.strip()
    git("init", "-q", "-b", "develop")
    f = tmp_path / "scripts" / "ci" / "batch_certify.py"
    f.parent.mkdir(parents=True)
    f.write_text("x = 1\n")
    git("add", ".")
    git("commit", "-qm", "base")
    git("checkout", "-qb", "side")
    f.write_text(f'x = 1\nOWED_FROM_MARKER = "{bc.OWED_FROM_MARKER}"\n')
    git("commit", "-qam", "side adds marker")
    git("checkout", "-q", "develop")
    (tmp_path / "other.txt").write_text("o\n")
    git("add", ".")
    git("commit", "-qm", "develop moves on")
    git("merge", "-q", "--no-ff", "side", "-m", "merge side")
    merge = git("rev-parse", "HEAD")
    (tmp_path / "later.txt").write_text("l\n")
    git("add", ".")
    git("commit", "-qm", "later")
    history = git("rev-list", "--first-parent", "--reverse", "develop").split()
    monkeypatch.setattr(bc, "ROOT", tmp_path)
    assert bc.owed_cutoff("develop", history) == merge   # the first-parent commit that brought it in
    assert bc.owed_cutoff("develop", history[:1]) is None

# ---------------------------------------------------------------- suspect / unverified drain (#5639)

def _put(ledger, entries):
    ledger.write_text(json.dumps(entries), encoding="utf-8")


def _reconcile(ledger, run, **kw):
    return bc.reconcile_hosted(ledger, [run], is_ancestor=_ancestry({("a" * 40, "t" * 40)}),
                               exists=lambda s, p: True, **kw)


def test_incomplete_consume_keeps_the_owed_deferral(tmp_path):
    repo = _repo(tmp_path)
    ledger = tmp_path / "l.json"
    bc.record_deferral("c1", ["tests/test_a.py", "tests/test_b.py"], ledger, files=["src/a.py"],
                       unverified=["tests/test_b.py"])

    def runner(tests):
        raise bc.Incomplete("timeout")
    out = bc.certify(["c1"], {"c1": ["src/a.py"]}, tip="t", repo=repo, ledger=ledger,
                     cache=rc.ResultCache(None), runner=runner)
    entry = json.loads(ledger.read_text())["c1"]
    assert entry["verdict"] == "deferred" and out["c1"]["verdict"] == "deferred"
    assert entry["tests"] == ["tests/test_a.py", "tests/test_b.py"] and entry["files"] == ["src/a.py"]
    assert entry["unverified"] == ["tests/test_b.py"] and "timeout" in entry["incomplete"]["reason"]


def test_suspect_drains_only_when_every_owed_file_is_green_at_a_descendant(tmp_path):
    ledger = tmp_path / "l.json"
    _put(ledger, {"a" * 40: {"verdict": "suspect", "ts": 5, "tip": "x",
                             "tests": ["tests/test_a.py::test_one", "tests/test_a.py::test_two", "tests/test_b.py::t"]}})
    run = _hosted(5, "t" * 40, [("tests.test_a", "x", "passed"), ("tests.test_b", "y", "passed")])
    out = _reconcile(ledger, run)
    entry = json.loads(ledger.read_text())["a" * 40]
    assert out["a" * 40] == entry
    assert entry["verdict"] == "certified" and entry["source"] == "hosted" and entry["was"] == "suspect"
    assert entry["tip"] == "t" * 40 and entry["runs"] == ["https://ci/5"]


def test_suspect_stays_when_any_owed_file_is_red_or_uncovered(tmp_path):
    for second in ("failed", "skipped"):
        ledger = tmp_path / f"{second}.json"
        before = {"a" * 40: {"verdict": "suspect", "ts": 5, "tests": ["tests/test_a.py::t", "tests/test_b.py::t"]}}
        _put(ledger, before)
        run = _hosted(5, "t" * 40, [("tests.test_a", "x", "passed"), ("tests.test_b", "y", second)])
        assert _reconcile(ledger, run) == {}
        assert json.loads(ledger.read_text()) == before


def test_suspect_ignores_runs_that_do_not_descend_from_it(tmp_path):
    ledger = tmp_path / "l.json"
    before = {"b" * 40: {"verdict": "suspect", "ts": 5, "tests": ["tests/test_a.py::t"]}}
    _put(ledger, before)
    run = _hosted(5, "t" * 40, [("tests.test_a", "x", "passed")])
    assert _reconcile(ledger, run) == {} and json.loads(ledger.read_text()) == before


def test_unverified_entry_without_owed_list_is_reopened_not_left_permanent(tmp_path):
    ledger = tmp_path / "l.json"
    _put(ledger, {"a" * 40: {"verdict": "unverified", "ts": 5, "tip": "x", "reason": "timeout: ..."},
                  "c" * 40: {"verdict": "certified", "ts": 6, "tests": 3}})
    run = _hosted(5, "t" * 40, [("tests.test_a", "x", "passed")])
    _reconcile(ledger, run)
    data = json.loads(ledger.read_text())
    assert data["a" * 40]["verdict"] == "deferred" and data["a" * 40]["tests"] == []
    assert data["a" * 40]["reopened_from"] == "unverified" and data["a" * 40]["ts"] == 5
    assert data["c" * 40]["verdict"] == "certified"
    # an empty owed list never self-certifies: a second pass leaves it deferred
    assert _reconcile(ledger, run) == {}
    assert json.loads(ledger.read_text())["a" * 40]["verdict"] == "deferred"

# ---------------------------------------------------------------- local run of uncovered files (F4b)

def _loc_ledger(tmp_path, entries):
    ledger = tmp_path / "l.json"
    ledger.write_text(json.dumps(entries), encoding="utf-8")
    return ledger


def _loc_entries():
    def d(tests, ts=1):
        return {"verdict": "deferred", "ts": ts, "tests": tests, "files": ["src/x.py"]}
    return {"a" * 40: d(["tests/test_u1.py", "tests/test_u2.py"]),
            "b" * 40: d(["tests/test_u1.py"]),
            "c" * 40: d(["tests/test_u3.py", "tests/test_hosted_ok.py"]),
            "f" * 40: d(["tests/test_u1.py"])}  # not on develop: never touched


def _loc_run():
    return _hosted(5, "t" * 40, [("tests.test_hosted_ok", "x", "passed"), ("tests.test_red", "y", "failure")])


def test_uncovered_owed_lists_only_files_hosted_never_reports_most_blocking_first():
    entries = _loc_entries()
    entries["c" * 40]["tests"].append("tests/test_red.py")
    entries["c" * 40]["tests"].append("tests/test_major_x.py")
    got = bc.uncovered_owed(entries, [_loc_run()], exists=lambda p: True, is_major=lambda p: "major" in p,
                            is_on_develop=lambda s: s != "f" * 40)
    assert got == ["tests/test_u1.py", "tests/test_u2.py", "tests/test_u3.py"]  # u1 blocks 2 entries


def test_uncovered_owed_skips_files_gone_at_tip():
    got = bc.uncovered_owed(_loc_entries(), [_loc_run()], exists=lambda p: p != "tests/test_u2.py",
                            is_major=lambda p: False, is_on_develop=lambda s: True)
    assert "tests/test_u2.py" not in got


def test_discharge_local_drains_partial_and_certifies_when_nothing_is_owed(tmp_path):
    ledger = _loc_ledger(tmp_path, _loc_entries())
    out = bc.discharge_local(ledger, ["tests/test_u1.py"], tip="t" * 40, is_on_develop=lambda s: s != "f" * 40, now=50)
    data = json.loads(ledger.read_text())
    assert set(out) == {"a" * 40, "b" * 40}
    assert data["b" * 40]["verdict"] == "certified" and data["b" * 40]["source"] == "local"
    assert data["b" * 40]["tip"] == "t" * 40 and data["b" * 40]["local"] == ["tests/test_u1.py"]
    assert data["a" * 40]["verdict"] == "deferred" and data["a" * 40]["tests"] == ["tests/test_u2.py"]
    assert data["f" * 40]["tests"] == ["tests/test_u1.py"]  # off-develop entry untouched


def _fake_runner(failing=(), raise_after=None):
    calls = []

    def runner(files):
        calls.append(list(files))
        if raise_after is not None and len(calls) > raise_after:
            raise bc.Incomplete("timeout")
        return [f"{f}::t" for f in files if f in failing]
    runner.calls = calls
    return runner


def test_local_runs_bounded_batches_and_keeps_progress_when_a_later_batch_times_out(tmp_path):
    ledger = _loc_ledger(tmp_path, _loc_entries())
    lines = []
    runner = _fake_runner(raise_after=1)
    res = bc.run_local_uncovered(ledger, ["tests/test_u1.py", "tests/test_u2.py", "tests/test_u3.py"],
                                 runner=runner, tip="t" * 40, is_on_develop=lambda s: s != "f" * 40,
                                 max_files=3, batch=1, host_ok=lambda: True, out=lines.append, now=50)
    assert res["status"] == "incomplete" and res["passed"] == ["tests/test_u1.py"]
    assert runner.calls == [["tests/test_u1.py"], ["tests/test_u2.py"]]
    data = json.loads(ledger.read_text())
    assert data["b" * 40]["verdict"] == "certified"           # first batch's progress kept
    assert data["a" * 40]["tests"] == ["tests/test_u2.py"]    # nothing overwritten by the timeout
    assert data["c" * 40]["verdict"] == "deferred" and any("incomplete" in ln for ln in lines)


def test_local_red_file_keeps_its_entries_deferred_and_is_reported(tmp_path):
    ledger = _loc_ledger(tmp_path, _loc_entries())
    lines = []
    res = bc.run_local_uncovered(ledger, ["tests/test_u1.py"], runner=_fake_runner(failing={"tests/test_u1.py"}),
                                 tip="t" * 40, is_on_develop=lambda s: True, max_files=5, batch=2,
                                 host_ok=lambda: True, out=lines.append, now=50)
    assert res["red"] == ["tests/test_u1.py"] and res["passed"] == []
    assert json.loads(ledger.read_text())["b" * 40]["verdict"] == "deferred"
    assert any("RED" in ln for ln in lines)


def test_local_run_respects_the_host_load_gate_and_the_file_cap(tmp_path):
    ledger = _loc_ledger(tmp_path, _loc_entries())
    runner = _fake_runner()
    busy = bc.run_local_uncovered(ledger, ["tests/test_u1.py"], runner=runner, tip="t", is_on_develop=lambda s: True,
                                  max_files=5, batch=2, host_ok=lambda: False, out=lambda ln: None, now=1)
    assert busy["status"] == "busy" and runner.calls == []
    capped = bc.run_local_uncovered(ledger, ["tests/test_u1.py", "tests/test_u2.py", "tests/test_u3.py"], runner=runner,
                                    tip="t" * 40, is_on_develop=lambda s: True, max_files=2, batch=2,
                                    host_ok=lambda: True, out=lambda ln: None, now=1)
    assert runner.calls == [["tests/test_u1.py", "tests/test_u2.py"]] and capped["status"] == "ok"


def test_cpu_pressure_gate_reads_avg10(tmp_path):
    f = tmp_path / "cpu"
    f.write_text("some avg10=41.50 avg60=1.00 avg300=1.00 total=1\nfull avg10=0.00 avg60=0 avg300=0 total=0\n")
    assert bc.cpu_pressure_ok(40.0, f) is False and bc.cpu_pressure_ok(45.0, f) is True
    assert bc.cpu_pressure_ok(40.0, tmp_path / "missing") is True  # no PSI on this kernel: do not block forever


def test_local_uncovered_default_psi_threshold_is_70_and_documented(capsys):
    with pytest.raises(SystemExit):
        bc.main(["local-uncovered", "--help"])
    out = capsys.readouterr().out
    assert "--max-cpu-psi" in out and "avg10" in out and "70" in out


def test_shared_closure_cache_key_is_unchanged_and_computed_once(tmp_path, monkeypatch):
    import hashlib

    files = {**FILES, "tests/conftest.py": "import test_a\nimport test_b\n",
             "tests/test_outside.py": "X = 1\n"}
    repo = _repo(tmp_path, files)
    idx = imp.build_index(repo)
    monkeypatch.setattr(rc, "context_fingerprint", lambda root: "fixed-context")

    def previous_key(test):
        h = hashlib.sha256(b"fixed-context")
        for rel in sorted({test} | idx.dependencies(test) | idx.shared):
            h.update(f"|{rel}={idx.blob_of(rel)}".encode())
        return h.hexdigest()

    expected = {test: previous_key(test) for test in idx.tests}
    calls = []
    original = rc._hash_paths

    def counted(context, index, paths):
        calls.append(frozenset(paths))
        return original(context, index, paths)

    monkeypatch.setattr(rc, "_hash_paths", counted)
    assert set(idx.tests) & idx.shared == {"tests/test_a.py", "tests/test_b.py"}
    for _ in range(10):
        assert {test: rc.key_for(test, idx) for test in idx.tests} == expected
    assert calls.count(frozenset(idx.shared)) == 1
    cache = rc.ResultCache(None)
    cache.record("tests/test_a.py", idx, True)
    assert not cache.hit("tests/test_b.py", idx)  # shared inputs are not shared verdicts
    (repo / "src/a.py").write_text("A = 9\n")
    assert not cache.hit("tests/test_a.py", imp.build_index(repo))


def test_shared_universe_does_not_repeat_dependency_walks_at_scale(tmp_path, monkeypatch):
    files = {"tests/conftest.py": "import importlib\ndef load(name): return importlib.import_module(name)\n"}
    files.update({f"tests/test_case_{i}.py": "X = 1\n" for i in range(256)})
    idx = imp.build_index(_repo(tmp_path, files))
    assert set(idx.tests) <= idx.shared
    monkeypatch.setattr(rc, "context_fingerprint", lambda root: "fixed-context")
    calls = []
    original = idx.blob_of

    def counted(rel):
        calls.append(rel)
        return original(rel)

    monkeypatch.setattr(idx, "blob_of", counted)
    monkeypatch.setattr(idx, "dependencies",
                        lambda rel: (_ for _ in ()).throw(AssertionError("redundant reachability walk")))
    keys = {rc.key_for(test, idx) for test in idx.tests}
    assert len(keys) == 1 and None not in keys
    assert calls == sorted(idx.shared)


def test_cache_invalidates_all_passes_on_quarantine_policy_add_edit_and_delete(tmp_path):
    repo = _repo(tmp_path)
    cache = rc.ResultCache(None)
    policy = repo / "tests/quarantine.json"
    test = "tests/test_b.py"
    cache.record(test, imp.build_index(repo), True)
    policy.write_text('{"entries": {}}', encoding="utf-8")
    assert not cache.hit(test, imp.build_index(repo))
    cache.record(test, imp.build_index(repo), True)
    policy.write_text('{"entries": {}, "_doc": "changed"}', encoding="utf-8")
    assert not cache.hit(test, imp.build_index(repo))
    cache.record(test, imp.build_index(repo), True)
    policy.unlink()
    assert not cache.hit(test, imp.build_index(repo))


def test_cache_invalidates_passes_on_declared_root_plugin_change(tmp_path):
    repo = _repo(tmp_path, {**FILES, "conftest.py": 'pytest_plugins = ["permit"]\n',
                            "scripts/ci/permit.py": "VALUE = 1\n"})
    cache = rc.ResultCache(None)
    test = "tests/test_b.py"
    cache.record(test, imp.build_index(repo), True)
    (repo / "scripts/ci/permit.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert not cache.hit(test, imp.build_index(repo))


# ---------------------------------------------------------------- ancestry without a process per pair (#10167)

def _history_repo(path):
    """develop: c0-c1-c2-(merge of side s1-s2)-c3; plus an unmerged branch, an orphan root and non-commit objects."""
    path.mkdir()

    def git(*args):
        return _hosted_git(path, *args).decode().strip()
    git("init", "-q")
    (path / "tests").mkdir()
    (path / "tests" / "test_a.py").write_bytes(b"def test_a(): pass\n")
    git("add", ".")
    tree = git("write-tree")

    def commit(name, *parents):
        return git("commit-tree", tree, "-m", name, *(a for p in parents for a in ("-p", p)))
    c = [commit("c0")]
    c += [commit("c1", c[0])]
    c += [commit("c2", c[1])]
    side = [commit("s1", c[0])]
    side += [commit("s2", side[0])]
    merge = commit("merge", c[2], side[1])
    tip = commit("c3", merge)
    shas = {**{f"c{i}": s for i, s in enumerate(c)}, "s1": side[0], "s2": side[1], "merge": merge, "tip": tip,
            "unmerged": commit("unmerged", c[1]), "orphan": commit("orphan"), "tree": tree,
            "blob": git("rev-parse", f"{tree}:tests/test_a.py"), "unknown": "0123456789" * 4}
    for ref, name in (("remotes/origin/develop", "tip"), ("remotes/origin/open", "unmerged"), ("heads/orphan", "orphan")):
        git("update-ref", f"refs/{ref}", shas[name])
    return shas


def _assert_ancestry_matches_git(repo, names):
    import subprocess

    def git_says(old, new):
        return subprocess.run(["git", "merge-base", "--is-ancestor", old, new], cwd=repo,
                              capture_output=True, check=False).returncode == 0
    want = {(a, b): git_says(a, b) for a in names for b in names}
    is_ancestor = bc.ancestry(repo)
    assert {pair: is_ancestor(*pair) for pair in want} == want
    return want


def test_ancestry_answers_exactly_as_merge_base(tmp_path):
    repo = tmp_path / "full"
    shas = _history_repo(repo)
    want = _assert_ancestry_matches_git(repo, [*shas.values(), "origin/develop", shas["c1"][:12]])
    tip = shas["tip"]
    on_tip = {name for name, sha in shas.items() if want[sha, tip]}
    assert on_tip == {"c0", "c1", "c2", "s1", "s2", "merge", "tip"}
    assert want[shas["c1"][:12], tip]   # an abbreviated name still resolves through git

    shallow = tmp_path / "shallow"
    _hosted_git(repo, "update-ref", "refs/heads/develop", tip)
    _hosted_git(tmp_path, "clone", "-q", "--no-checkout", "--depth", "2", "--branch", "develop",
                repo.as_uri(), str(shallow))
    cut = _assert_ancestry_matches_git(shallow, list(shas.values()))
    assert cut[shas["merge"], tip] and not cut[shas["c0"], tip]   # history below the cut is unknown there


def test_ancestry_with_a_missing_commit_falls_back_to_git_and_never_empties_develop(tmp_path):
    repo = tmp_path / "damaged"
    shas = _history_repo(repo)
    _hosted_git(repo, "commit-graph", "write", "--reachable")   # git can still answer some pairs from this
    lost = shas["c1"]
    stored = repo / ".git" / "objects" / lost[:2] / lost[2:]
    stored.chmod(0o644)   # git stores objects read-only, which stops Windows deleting them
    stored.unlink()
    want = _assert_ancestry_matches_git(repo, list(shas.values()))
    assert want[shas["c2"], shas["tip"]]   # one unreadable commit does not put the others off develop
    assert not want[lost, shas["tip"]]     # and is itself never reported as covered


def _reconcile_cli_git_calls(tmp_path, monkeypatch, repo, shas, copies):
    """Git commands of one real reconcile-hosted pass over *copies* unknown deferrals plus the known ones."""
    import argparse
    import subprocess

    real, calls = subprocess.run, []

    def spy(cmd, *args, **kwargs):
        calls.append(cmd)
        return real(cmd, *args, **kwargs)
    ledger = tmp_path / f"ledger-{copies}.json"
    owed = {"verdict": "deferred", "tests": ["tests/test_a.py"], "ts": 1}
    known = ("c0", "s1", "tip", "unmerged", "orphan")
    entries = {**{shas[k]: owed for k in known}, **{f"{i:040x}": owed for i in range(1, copies + 1)}}
    ledger.write_text(json.dumps(entries))
    runs = [_hosted(i, shas[k], [("tests.test_a", "test_a", "passed")])
            for i, k in enumerate(("merge", "c2", "unmerged", "unknown"))]
    monkeypatch.setattr(bc, "ROOT", repo)
    monkeypatch.setattr(bc, "ledger_path", lambda: ledger)
    monkeypatch.setattr(bc, "fetch_hosted_runs", lambda *_a: runs)
    monkeypatch.setattr(bc, "_gh_json", lambda _path: [{"state": "open"}])
    with monkeypatch.context() as patch:
        patch.setattr(bc.subprocess, "run", spy)
        assert bc._reconcile_hosted_cli(argparse.Namespace(repo="o/r", runs=6, dry_run=False)) == 0
    after = json.loads(ledger.read_text())
    changed = {s for s, entry in after.items() if entry != entries[s]}
    assert changed == {shas["c0"], shas["s1"]}   # covered by a develop run; tip is newer, the rest are off develop
    assert all(after[s]["verdict"] == "certified" for s in changed)
    return [c for c in calls if c[0] == "git"]


def test_reconcile_hosted_git_processes_do_not_grow_with_deferrals(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    shas = _history_repo(repo)
    few = _reconcile_cli_git_calls(tmp_path, monkeypatch, repo, shas, 5)
    many = _reconcile_cli_git_calls(tmp_path, monkeypatch, repo, shas, 40)
    assert len(many) == len(few) <= 12, [c[1:4] for c in many]
