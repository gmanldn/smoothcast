"""Develop regressions are attributed to a merge SHA; the quarantine is visible (#2314)."""
from __future__ import annotations

import datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import regression_attribution as ra

TODAY = datetime.date(2026, 12, 3)


def _write(tmp_path, entries):
    path = tmp_path / "quarantine.json"
    path.write_text(json.dumps({"entries": entries}))
    return path


def test_quarantine_rows_show_owner_ticket_expiry_and_status(tmp_path):
    path = _write(tmp_path, {
        "t/a.py::live": {"owner": "al", "ticket": 1, "expires": "2026-12-10"},
        "t/b.py::old": {"owner": "bo", "ticket": 2, "expires": "2026-12-01"},
        "t/c.py::noowner": {"owner": " ", "ticket": 3, "expires": "2026-12-10"},
    })
    rows = {r["id"]: r["status"] for r in ra.quarantine_rows(path, TODAY)}
    assert rows == {"t/a.py::live": "live", "t/b.py::old": "expired", "t/c.py::noowner": "invalid"}


def test_corrupt_quarantine_file_lists_nothing(tmp_path):
    path = tmp_path / "quarantine.json"
    path.write_text("{nope")
    assert ra.quarantine_rows(path, TODAY) == []


def test_only_unquarantined_failures_are_new(tmp_path):
    path = _write(tmp_path, {"t/a.py::live": {"owner": "al", "ticket": 1, "expires": "2026-12-10"}})
    assert ra.new_failures(["t/a.py::live", "t/z.py::fresh"], path, TODAY) == ["t/z.py::fresh"]


def test_first_bad_finds_the_merge_that_introduced_the_failure():
    shas = ["s1", "s2", "s3", "s4", "s5"]
    calls = []

    def fails(sha):
        calls.append(sha)
        return shas.index(sha) >= 2

    assert ra.first_bad(shas, fails) == "s3"
    assert len(calls) <= 3  # bisection, not a linear scan


def test_first_bad_is_none_when_the_newest_merge_passes_and_oldest_when_all_fail():
    assert ra.first_bad(["a", "b"], lambda s: False) is None
    assert ra.first_bad(["a", "b"], lambda s: True) == "a"
    assert ra.first_bad([], lambda s: True) is None


# --- ship-time baseline attribution at the exact base (#3449) ---------------

import subprocess  # noqa: E402


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git = lambda *a: subprocess.check_output(["git", "-C", str(repo), *a], text=True).strip()  # noqa: E731
    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "T")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_a.py").write_text("def test_red():\n    pass\n")
    git("add", ".")
    git("commit", "-qm", "base")
    return repo, git("rev-parse", "HEAD")


A, B = "tests/test_a.py::test_red", "tests/test_a.py::test_green"


def test_mixed_batch_classifies_each_test_and_runs_at_the_exact_base(tmp_path):
    repo, base = _repo(tmp_path)
    calls = []

    def runner(cmd, cwd):
        calls.append(subprocess.check_output(["git", "-C", str(cwd), "rev-parse", "HEAD"], text=True).strip())
        return 1, f"PASSED {B}\nFAILED {A} - AssertionError: limit 5 > 4\n", ""

    head = (f"FAILED {A} - AssertionError: limit 5 > 4\nFAILED {B} - assert 0\n"
            "FAILED tests/test_new.py::test_t - assert 0\n")
    ids = [A, B, "tests/test_new.py::test_t"]
    got = ra.attribute(ids, head, base, repo, runner=runner)
    assert calls == [base]
    assert got[A]["verdict"] == "baseline" and base[:12] in got[A]["reason"]
    assert got[B] == {"verdict": "new", "reason": f"passes at base {base[:12]}"}
    assert got["tests/test_new.py::test_t"]["verdict"] == "new"  # file absent at base: never run there
    assert "does not exist at base" in got["tests/test_new.py::test_t"]["reason"]


def test_worsened_ratchet_is_new_even_though_base_is_red(tmp_path):
    repo, base = _repo(tmp_path)
    runner = lambda cmd, cwd: (1, f"FAILED {A} - AssertionError: limit 5 > 4\n", "")  # noqa: E731
    got = ra.attribute([A], f"FAILED {A} - AssertionError: limit 6 > 4\n", base, repo, runner=runner)
    assert got[A]["verdict"] == "new" and "failure changed" in got[A]["reason"]


def test_trimmed_summary_and_worktree_paths_still_match(tmp_path):
    repo, base = _repo(tmp_path)

    def runner(cmd, cwd):
        return 1, f"FAILED {A} - FileNotFoundError: {cwd}/data/x.json missing in 0.12s...\n", ""

    head = f"FAILED {A} - FileNotFoundError: /work/tree/data/x.json missing in 3.40s and more\n"
    got = ra.attribute([A], head, base, repo, runner=runner, head_root="/work/tree")
    assert got[A]["verdict"] == "baseline", got


def test_node_missing_at_base_is_new_and_the_rest_are_rerun(tmp_path):
    repo, base = _repo(tmp_path)
    gone = "tests/test_a.py::test_added_later"
    calls = []

    def runner(cmd, cwd):
        calls.append([c for c in cmd if "::" in c])
        if gone in cmd:
            return 4, f"ERROR: not found: {cwd}/{gone}\n(no match in any of [<Module test_a.py>])\n", ""
        return 1, f"FAILED {A} - assert 0\n", ""

    got = ra.attribute([A, gone], f"FAILED {A} - assert 0\nFAILED {gone} - assert 0\n", base, repo, runner=runner)
    assert got[gone]["verdict"] == "new" and "does not exist at base" in got[gone]["reason"]
    assert got[A]["verdict"] == "baseline"
    assert calls == [[A, gone], [A]]


def test_unestablished_base_is_unknown_with_reason_and_never_cached(tmp_path):
    repo, base = _repo(tmp_path)
    cache = tmp_path / "cache.json"
    runner = lambda cmd, cwd: (None, "", "no host test permit within 600s")  # noqa: E731
    got = ra.attribute([A], f"FAILED {A} - assert 0\n", base, repo, cache=cache, runner=runner)
    assert got[A] == {"verdict": "unknown", "reason": "no host test permit within 600s"}
    assert not cache.exists() or base not in json.loads(cache.read_text())
    got = ra.attribute([A], f"FAILED {A} - assert 0\n", "origin/develop", repo, runner=runner)
    assert got[A]["verdict"] == "unknown" and "exact base" in got[A]["reason"]


def test_exact_sha_cache_answers_first_and_only_for_that_sha(tmp_path):
    repo, base = _repo(tmp_path)
    cache = tmp_path / "cache.json"
    calls = []

    def runner(cmd, cwd):
        calls.append(cmd)
        return 1, f"FAILED {A} - assert 0\n", ""

    head = f"FAILED {A} - assert 0\n"
    assert ra.attribute([A], head, base, repo, cache=cache, runner=runner)[A]["verdict"] == "baseline"
    again = ra.attribute([A], head, base, repo, cache=cache, runner=runner)
    assert again[A]["verdict"] == "baseline" and "(cache)" in again[A]["reason"]
    assert len(calls) == 1
    assert ra.cached_base(cache, "f" * 40, [A]) == {}  # another SHA never reuses it


def _ratchet_output(found, limit=60):
    """Real pytest -q shape: the summary line is trimmed to the bare node id."""
    return (
        "______________ test_broad_silent_handlers_across_src_only_shrink _______________\n\n"
        "    def test_broad_silent_handlers_across_src_only_shrink():\n"
        f">       assert found <= BROAD_SILENT_LIMIT\n"
        f"E       AssertionError: new silent broad except: {found} > {limit}; log it with a code\n"
        f"E       assert {found} <= {limit}\n\n"
        "tests/test_no_silent_swallow.py:63: AssertionError\n"
        "=========================== short test summary info ============================\n"
        "FAILED tests/test_no_silent_swallow.py::test_broad_silent_handlers_across_src_only_shrink\n")


def test_ratchet_signature_comes_from_traceback_values_not_the_trimmed_summary(tmp_path):
    repo, base = _repo(tmp_path)
    (repo / "tests" / "test_no_silent_swallow.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "ratchet"], check=True)
    base = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    node = "tests/test_no_silent_swallow.py::test_broad_silent_handlers_across_src_only_shrink"
    runner = lambda cmd, cwd: (1, _ratchet_output(65), "")  # noqa: E731
    assert ra.attribute([node], _ratchet_output(65), base, repo, runner=runner)[node]["verdict"] == "baseline"
    worse = ra.attribute([node], _ratchet_output(66), base, repo, runner=runner)[node]
    assert worse["verdict"] == "new" and "66 > 60" in worse["reason"] and "65 > 60" in worse["reason"]


# --- glob-order dict reprs (#3492) -------------------------------------------
_HEAD = ("FAILED AssertionError: new raw thread (found, allowed): "
         "{'a.py': (1, 0), 'b.py': (1, 0), 'c.py': (2, 1)}",
         "FAILED assert not {'a.py': (1, 0), 'b.py': (1, 0), ...}")
_BASE = ("FAILED AssertionError: new raw thread (found, allowed): "
         "{'c.py': (2, 1), 'b.py': (1, 0), 'a.py': (1, 0)}",
         "FAILED assert not {'c.py': (2, 1), 'b.py': (1, 0), ...}")


def test_dict_repr_in_a_different_glob_order_is_the_same_failure():
    assert ra.same_failure(_HEAD, _BASE)


def test_worsened_or_grown_dict_is_still_a_changed_failure():
    worse = (_HEAD[0].replace("'c.py': (2, 1)", "'c.py': (3, 1)"), _HEAD[1])
    grown = (_HEAD[0].replace("}", ", 'd.py': (1, 0)}"), _HEAD[1])
    assert not ra.same_failure(worse, _BASE)
    assert not ra.same_failure(grown, _BASE)


def test_elided_dicts_must_agree_on_the_keys_both_show():
    conflicting = (_HEAD[0], "FAILED assert not {'a.py': (1, 0), 'c.py': (5, 1), ...}")
    assert not ra.same_failure(conflicting, _BASE)
    assert not ra.same_failure(("FAILED x {'a': 1} y",), ("FAILED x {'a': 1} z",))


# --- baseline-improved: a partial fix of a red ratchet does not block (#3492) --
_RATCHET = "FAILED AssertionError: new raw thread (found, allowed): {%s}"
_BASE_RED = (_RATCHET % "'a.py': (1, 0), 'b.py': (2, 0), 'c.py': (1, 0)",
             "FAILED assert not {'a.py': (1, 0), 'b.py': (2, 0), ...}")


def test_fewer_or_lower_entries_are_an_improvement():
    fewer = (_RATCHET % "'b.py': (2, 0), 'a.py': (1, 0)", "FAILED assert not {'b.py': (2, 0), 'a.py': (1, 0)}")
    lower = (_RATCHET % "'a.py': (1, 0), 'b.py': (1, 0), 'c.py': (1, 0)",
             "FAILED assert not {'a.py': (1, 0), 'b.py': (1, 0), ...}")
    assert ra.improved_failure(fewer, _BASE_RED)
    assert ra.improved_failure(lower, _BASE_RED)


def test_new_key_higher_count_or_other_text_is_not_an_improvement():
    new_key = (_RATCHET % "'a.py': (1, 0), 'd.py': (1, 0)", "FAILED assert not {'a.py': (1, 0), 'd.py': (1, 0)}")
    higher = (_RATCHET % "'a.py': (1, 0), 'b.py': (3, 0)", "FAILED assert not {'a.py': (1, 0), 'b.py': (3, 0)}")
    other = (_RATCHET.replace("thread", "pool") % "'a.py': (1, 0)", "FAILED assert not {'a.py': (1, 0)}")
    for head in (new_key, higher, other, _BASE_RED, ()):
        assert not ra.improved_failure(head, _BASE_RED)
    assert not ra.improved_failure(("FAILED assert 60 <= 59",), ("FAILED assert 61 <= 59",))


def test_elided_only_proof_is_not_enough():
    head = (_RATCHET % "'a.py': (1, 0), 'b.py': (2, 0), 'c.py': (1, 0)",
            "FAILED assert not {'a.py': (1, 0), ...}")
    assert not ra.improved_failure(head, _BASE_RED)


def test_attribute_records_an_improvement_as_nonblocking_baseline(tmp_path):
    base = "b" * 40
    cache = tmp_path / "cache.json"
    node = "tests/test_x.py::test_r"
    cache.write_text(json.dumps({base: {"tests": {node: {"status": "failed", "signature": list(_BASE_RED)}}}}))
    head_output = (f"___ test_r ___\nE   AssertionError: new raw thread (found, allowed): {{'a.py': (1, 0)}}\n"
                   f"E   assert not {{'a.py': (1, 0)}}\nFAILED {node} - AssertionError\n")
    verdict = ra.attribute([node], head_output, base, tmp_path, cache=cache)[node]
    assert verdict["verdict"] == "baseline" and verdict.get("improved") is True
    worse = head_output.replace("(1, 0)", "(4, 0)")
    assert ra.attribute([node], worse, base, tmp_path, cache=cache)[node]["verdict"] == "new"
