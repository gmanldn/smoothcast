"""Settled-snapshot selection and the static-ratchet list (docs/PROMOTION_SHIELD.md)."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import settled_candidate as sc  # noqa: E402

A, B, C, D = ("%040x" % n for n in (0xA, 0xB, 0xC, 0xD))


def gate_of(results):
    return lambda sha: results.get(sha)


def test_the_newest_passing_commit_is_chosen_even_when_develop_is_red_above_it():
    got = sc.choose([D, C, B, A], gate_of({D: "failure", C: "success", B: "success"}))
    assert got.sha == C and got.probed == 2 and got.skipped_red == (D,)


def test_a_commit_whose_gate_has_not_run_is_never_a_pass():
    got = sc.choose([C, B], gate_of({C: None, B: "success"}))
    assert got.sha == B and got.skipped_red == (C,)


@pytest.mark.parametrize("verdict", ["failure", "cancelled", "skipped", "timed_out", "neutral", None, ""])
def test_only_success_passes(verdict):
    assert sc.choose([A], gate_of({A: verdict})).sha is None


def test_nothing_ahead_of_test_selects_nothing():
    got = sc.choose([], gate_of({}))
    assert got.sha is None and got.probed == 0 and "already contains" in got.reason


def test_probing_is_bounded_so_a_long_red_stretch_costs_a_fixed_number_of_api_calls():
    shas = ["%040x" % n for n in range(100, 0, -1)]
    calls = []

    def gate(sha):
        calls.append(sha)
        return "failure"

    got = sc.choose(shas, gate, probe=5)
    assert got.sha is None and len(calls) == 5 == got.probed and calls == shas[:5]


def test_a_pass_beyond_the_probe_window_is_not_reached():
    shas = ["%040x" % n for n in range(20, 0, -1)]
    assert sc.choose(shas, gate_of({shas[7]: "success"}), probe=5).sha is None


def test_the_search_stops_at_the_first_pass():
    calls = []

    def gate(sha):
        calls.append(sha)
        return "success"

    sc.choose([C, B, A], gate)
    assert calls == [C]


@pytest.mark.parametrize("bad", ["abc", "G" * 40, A.upper(), A[:-1]])
def test_a_malformed_commit_id_is_refused_before_any_probe(bad):
    with pytest.raises(sc.CandidateError):
        sc.choose([bad], gate_of({}))


def test_duplicates_and_a_non_positive_probe_are_refused():
    with pytest.raises(sc.CandidateError):
        sc.choose([A, A], gate_of({}))
    with pytest.raises(sc.CandidateError):
        sc.choose([A], gate_of({}), probe=0)


def test_branch_and_marker_names_are_fixed_and_validated():
    assert sc.branch_name("2.8.0", A) == f"candidate/2.8.0-{A[:12]}"
    assert sc.passes_ref("2.8.0") == "2.8.0_PASSES_TESTS"
    for bad in ("2.8", "v2.8.0", "2.8.0; rm", "../x"):
        with pytest.raises(sc.CandidateError):
            sc.passes_ref(bad)
        with pytest.raises(sc.CandidateError):
            sc.branch_name(bad, A)
    with pytest.raises(sc.CandidateError):
        sc.branch_name("2.8.0", "abc")


def ratchet_files():
    lines = (ROOT / "tests" / "static_ratchets.txt").read_text(encoding="utf-8").splitlines()
    return [x.strip() for x in lines if x.strip() and not x.lstrip().startswith("#")]


def test_every_listed_ratchet_exists_once_and_is_a_test_file():
    files = ratchet_files()
    assert files and len(files) == len(set(files))
    for name in files:
        assert name.startswith("tests/test_") and name.endswith(".py"), name
        assert (ROOT / name).is_file(), f"{name} is listed but missing"


def test_the_workflow_runs_exactly_that_list_under_the_check_name_the_selector_reads():
    text = (ROOT / ".github" / "workflows" / "static-ratchets.yml").read_text(encoding="utf-8")
    assert f"name: {sc.GATE}\n    runs-on" in text, "the job name is the check-run name the selector probes"
    assert "tests/static_ratchets.txt" in text
    assert "branches: [develop]" in text and "cancel-in-progress: false" in text
    assert "pull_request" not in text, "the gate must never block a merge"


def test_the_gate_check_run_name_matches_the_workflow_job():
    assert sc.GATE == "Static ratchets"


def test_version_is_read_from_the_snapshot_source():
    assert sc.version_of("MAJOR = 2\nMINOR = 7\nPATCH = 1255\n__version__ = 'x'\n") == "2.7.1255"
    with pytest.raises(sc.CandidateError):
        sc.version_of("MAJOR = 2\nMINOR = 7\n")


def test_publish_plan_names_the_branch_for_a_snapshot_after_test():
    assert sc.publish_plan(B, [C, B, A], True, "2.7.1255") == f"candidate/2.7.1255-{B[:12]}"


def test_publish_plan_refuses_a_snapshot_outside_the_range_or_not_descending_from_test():
    with pytest.raises(sc.CandidateError):
        sc.publish_plan(D, [C, B, A], True, "2.7.1")
    with pytest.raises(sc.CandidateError):
        sc.publish_plan(B, [C, B, A], False, "2.7.1")


def test_publish_is_create_only_and_never_forces():
    src = (ROOT / "scripts" / "ci" / "settled_candidate.py").read_text(encoding="utf-8")
    assert "--force" not in src and '"push", "origin"' in src
