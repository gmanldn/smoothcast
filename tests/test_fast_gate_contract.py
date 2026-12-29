"""Keep develop fast: the merge gate is bounded and independent of promotion (adoption checks)."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "scripts" / "ci"))
import agent
import fast_gate
import integration_queue as q
import lane_deadlines as ld
import promote_test
import promotion_state
import qualify_baseline as qb
import ship_patch


def _workflow(name):
    return yaml.safe_load((REPO / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def test_early_warning_set_is_the_ship_gate_and_stays_small_and_static():
    assert agent.STATIC_GUARDS == fast_gate.EARLY_WARNING_TESTS
    tests = fast_gate.EARLY_WARNING_TESTS
    assert 0 < len(tests) == len(set(tests)) <= fast_gate.MAX_EARLY_WARNING_TESTS
    for rel in tests:
        path = REPO / rel
        assert path.is_file(), rel
        imports = {n.names[0].name.split(".")[0] for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                   if isinstance(n, ast.Import)}
        assert not imports & {"playwright", "selenium", "requests"}, f"{rel} is not an early-warning (static) test"


@pytest.mark.parametrize("name", ["test_find_screen_bugs.py", "test_gtk_packaging_plan.py",
                                  "test_prefetch_loop.py", "test_queue_matrix_links.py"])
def test_fast_gate_covers_the_2_9_snapshot_drift(name):
    assert "tests/" + name in fast_gate.EARLY_WARNING_TESTS


def test_two_fixes_that_each_add_a_guard_apply_independently(tmp_path):
    """One shared end of list, plus a count to bump, made each fix need the one before it."""
    names = [Path(rel).name for rel in fast_gate.EARLY_WARNING_TESTS]
    assert names == sorted(names), "keep the guards in name order"
    base = Path(fast_gate.__file__).read_text(encoding="utf-8")
    head, tail = f'    "{names[0]}",\n', f'    "{names[-1]}",\n'
    assert base.count(head) == base.count(tail) == 1, "keep one guard to a line"
    before = base.replace(head, head + '    # why.\n    "test_first_fix.py",\n')
    fix = before.replace(tail, tail + '    # why.\n    "test_second_fix.py",\n')
    for name, text in (("snapshot", base), ("before", before), ("fix", fix)):
        (tmp_path / name).write_text(text, encoding="utf-8")
    # A cherry-pick of the second fix onto a snapshot that never had the first.
    merged = subprocess.run(["git", "merge-file", "-p", "snapshot", "before", "fix"], cwd=tmp_path,
                            capture_output=True, text=True, timeout=30)
    assert merged.returncode == 0, merged.stdout[-2000:]
    ast.parse(merged.stdout)
    assert "test_second_fix.py" in merged.stdout and "test_first_fix.py" not in merged.stdout


def test_fast_gate_retains_masthead_and_pane_category_guard():
    assert "tests/test_brand_tagline.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_covers_known_import_cycle_escape():
    # #6365/#6368: do not defer the static dependency graph to promotion.
    assert "tests/test_module_import_graph.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_covers_mock_torrent_find_and_queue_contract():
    assert "tests/test_ring1_mock_torrent.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_retains_core_functionality_matrix():
    assert "tests/test_ring1_core_functionality.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_retains_queue_action_category_contract():
    assert "tests/test_ring1_queue_actions.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_covers_pr_test_retention_guard():
    assert "tests/test_pr_test_retention.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_covers_gtk_deletion_manifest_inventory():
    assert "tests/test_gtk_deletion_manifest.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_covers_daemon_startup_import_budget():
    assert "tests/test_import_budget.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_covers_portal_transfer_journey():
    assert "tests/test_portal_transfer_journey.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_covers_demo_badge_authentication_contract():
    assert "tests/test_portal_demo_badge.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_retains_agent_guide_context_budget_guard():
    assert "tests/test_agent_context.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_retains_episode_artwork_contract():
    assert "tests/test_ring1_episode_art.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_retains_track_clock_contract():
    assert "tests/test_av_track_choice.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_retains_current_audio_meter_window_contract():
    assert "tests/test_live_levels.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_retains_local_soundtrack_handover_contract():
    assert "tests/test_local_soundtrack_switch_5030.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_retains_host_identity_category_contract():
    assert "tests/test_ring1_host_identity.py" in fast_gate.EARLY_WARNING_TESTS


def test_fast_gate_covers_snapshot_browser_wait_and_guest_copy_regressions():
    expected = {"tests/test_fixed_sleep_ratchet.py", "tests/test_guest_copy_plain_words.py"}
    assert expected <= set(fast_gate.EARLY_WARNING_TESTS)


def test_ship_runs_only_the_early_warning_set_plus_the_authors_own_files(tmp_path):
    (tmp_path / "tests").mkdir()
    for rel in fast_gate.EARLY_WARNING_TESTS:
        (tmp_path / rel).write_text("", encoding="utf-8")
    run, owed = agent.central_split(["tests/test_big_suite.py"], local=False, root=tmp_path,
                                    own=("tests/test_new.py",))
    assert set(run) == {*fast_gate.EARLY_WARNING_TESTS, "tests/test_new.py"}
    assert owed == ["tests/test_big_suite.py"], "every other impacted test is owed to promotion CI"


def test_required_hosted_check_is_bounded_and_independent_of_promotion():
    workflow = _workflow("pr-identity.yml")
    assert fast_gate.gate_problems(workflow) == []
    names = {job.get("name") for job in workflow["jobs"].values()}
    assert set(fast_gate.REQUIRED_HOSTED_CHECKS) <= names


def test_gate_problems_catch_coupling_to_promotion():
    base = _workflow("pr-identity.yml")
    coupled = json.loads(json.dumps(base, default=str))
    coupled["concurrency"] = {"group": "smoothcast-qualify-test"}
    coupled["jobs"]["fresh-base"]["needs"] = ["plan"]
    coupled["jobs"]["fresh-base"]["timeout-minutes"] = 60
    assert len(fast_gate.gate_problems(coupled)) == 3
    assert fast_gate.gate_problems({"on": {"workflow_run": {}}, "jobs": {}})


def test_promotion_workflow_is_not_a_required_merge_check():
    # Only the identity workflow reports the required context; promotion jobs have other names.
    qualify = {job.get("name") for job in _workflow("qualify-test.yml")["jobs"].values()}
    assert not qualify & set(fast_gate.REQUIRED_HOSTED_CHECKS)


# ---- the serial coordinator through its pure decision functions ---------------------------

SHA = "a" * 40
PROMOTION_STATES = ("none", "reserved", "ci_blocked")


def real_state(kind, tmp_path):
    """A genuine PromotionState driven into the named state through its public API."""
    state = promotion_state.PromotionState(promotion_state.FileStore(tmp_path / "promotion.json"))
    if kind != "none":
        assert state.request(SHA, "2.7.760").admitted
    if kind == "ci_blocked":
        state.record_failure(SHA, "test_failure", "Browser shard", ["tests/test_x.py::test_y"])
    return state


@pytest.fixture
def calm_host(monkeypatch, tmp_path):
    monkeypatch.setattr(q, "pressure", lambda *a, **k: "")
    monkeypatch.setattr(q, "conflicts_load", lambda path=None: {})
    monkeypatch.setattr(q, "conflicts_store", lambda data, path=None: None)
    monkeypatch.setattr(q, "preflight_waiting", lambda rows: None)
    monkeypatch.setattr(q, "preview_chain", lambda rows: None)
    return tmp_path


@pytest.mark.parametrize("kind", PROMOTION_STATES)
def test_coordinator_keeps_merging_while_promotion_is_reserved_or_blocked(kind, calm_host, monkeypatch):
    state = real_state(kind, calm_host)
    expected = {"none": promotion_state.IDLE, "reserved": promotion_state.RESERVED, "ci_blocked": promotion_state.LATCHED}[kind]
    assert state.status()["state"] == expected
    # The coordinator must never consult promotion state: any read of it is a failure here.
    def forbidden(*a, **k):
        raise AssertionError("coordinator read promotion state")
    monkeypatch.setattr(promotion_state.PromotionState, "_load", forbidden)
    monkeypatch.setattr(promotion_state.FileStore, "read", forbidden)
    merged = []
    monkeypatch.setattr(q, "integrate_with_retry", lambda number, apply, holder=None, **kw: merged.append(number) or True)
    assert q.sweep(True, 5, "holder", rows=[101, 102, 103]) is True
    assert merged == [101, 102, 103]


def test_coordinator_decisions_take_no_promotion_input():
    for fn in (q.sweep, q.integrate, q.pressure, q.hosted_identity_state, q.required_check_failures):
        names = set(fn.__code__.co_varnames[:fn.__code__.co_argcount])
        assert not {n for n in names if any(w in n for w in fast_gate._PROMOTION_WORDS)}, fn.__name__
    # The coordinator's only promotion contact is the bounded idle-boundary handoff adapter (#7302).
    # It may be imported, but no merge decision may reference it.
    adapter = "promotion_boundary"
    for fn in (q.sweep, q.integrate, q.pressure, q.hosted_identity_state, q.required_check_failures):
        assert adapter not in fn.__code__.co_names, fn.__name__
    for module in (q, ship_patch):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        imported = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                    for a in n.names} | {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        assert not {m for m in imported if ("promot" in m or "qualif" in m) and m != adapter}, module.__name__


def test_only_the_required_identity_check_decides_a_merge_not_promotion_lanes():
    rows = [{"name": "Fresh develop and release identity", "bucket": "pass"}]
    assert q.terminal_check_failures(rows) == []
    # A red promotion lane is not a required check of the merge and is never in the required set.
    assert q.terminal_check_failures(rows + [{"name": "Regressions / Regression suite (ubuntu-24.04)",
                                              "bucket": "fail"}]) == ["Regressions / Regression suite (ubuntu-24.04)"]
    assert qb.INCOMPLETE_JOB not in fast_gate.REQUIRED_HOSTED_CHECKS


@pytest.mark.parametrize("kind", PROMOTION_STATES)
def test_patch_allocation_is_a_function_of_the_source_and_sha_only(kind, tmp_path, monkeypatch):
    real_state(kind, tmp_path)
    monkeypatch.setattr(promotion_state.FileStore, "read", lambda self: (_ for _ in ()).throw(AssertionError("read state")))
    source = "MAJOR = 2\nMINOR = 7\nPATCH = 759\n"
    out = ship_patch.shipment_source(source, "b" * 40)
    assert ship_patch.parsed(out) == (2, 7, 760), kind


def test_eligible_pr_passes_the_fast_gate_and_merges_during_a_reserved_cycle(calm_host, monkeypatch):
    # Fast gate: only the bounded early-warning set runs at ship; nothing waits on promotion.
    assert len(fast_gate.EARLY_WARNING_TESTS) <= fast_gate.MAX_EARLY_WARNING_TESTS
    assert q.identity_run_state({"total_count": 1, "workflow_runs": [{
        "id": 1, "path": ".github/workflows/pr-identity.yml", "event": "pull_request",
        "head_sha": "c" * 40, "status": "completed", "conclusion": "success"}]}, "c" * 40) == "pass"
    merged = []
    monkeypatch.setattr(q, "integrate_with_retry", lambda number, apply, holder=None, **kw: merged.append(number) or True)
    q.sweep(True, 1, "holder", rows=[7])
    assert merged == [7]


# ---- a red lane, timeout or missing evidence leaves test unchanged -------------------------

@pytest.mark.parametrize("breakage", ["red", "timed_out", "cancelled", "missing"])
def test_red_timeout_or_missing_evidence_never_qualifies_the_snapshot(breakage):
    jobs = {name: "success" for name in qb.REQUIRED_JOBS}
    junit = {name: frozenset() for name in jobs}
    victim = qb.REQUIRED_JOBS[0]
    if breakage == "missing":
        jobs.pop(victim)
        junit.pop(victim)
    else:
        jobs[victim] = {"red": "failure"}.get(breakage, breakage)
        junit[victim] = frozenset({"tests/test_x.py::test_new"}) if breakage == "red" else None
    assert qb.evaluate(jobs, junit, {}).ok is False
    lanes = {n: ("success", True) for n in qb.REQUIRED_JOBS}
    lanes[victim] = (jobs.get(victim), junit.get(victim) is not None)
    assert ld.promotion_verdict(qb.REQUIRED_JOBS, lanes) != ld.PASS
    assert promote_test.qualified({n: jobs.get(n, "missing") for n in qb.REQUIRED_JOBS}) is False


def test_all_lanes_green_with_evidence_is_the_only_pass():
    jobs = {name: "success" for name in qb.REQUIRED_JOBS}
    assert qb.evaluate(jobs, {n: frozenset() for n in jobs}, {}).ok is True
    assert ld.promotion_verdict(qb.REQUIRED_JOBS, {n: ("success", True) for n in qb.REQUIRED_JOBS}) == ld.PASS


def test_source_change_runs_the_quick_guards_first_in_one_process():
    """#8882: a starved per-file pool merged a raw thread its own guard would refuse."""
    assert set(fast_gate.SOURCE_GUARDS) <= set(fast_gate.EARLY_WARNING_TESTS)
    steps = agent.plan_checks(["src/portal.py"], {name: "" for name in fast_gate.SOURCE_GUARDS})
    pytest_steps = [(label, cmd) for label, cmd in steps if label.startswith("pytest")]
    label, cmd = pytest_steps[0]
    assert label.startswith("pytest source guards")
    assert "tests/test_raw_threads.py" in cmd and "-n" not in cmd
    assert agent._split_pytest(cmd) is None
    assert all("tests/test_raw_threads.py" not in other for _, other in pytest_steps[1:])
