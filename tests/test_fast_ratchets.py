"""Fast architectural feedback uses the actual existing assertion oracles."""
from pathlib import Path
import re
import subprocess
import sys

from scripts.ci import fast_ratchets as fast

ROOT = Path(__file__).resolve().parents[1]


def fixture(tmp_path, body):
    (tmp_path / "tests").mkdir()
    for file, selectors in fast.CHECKS.items():
        (tmp_path / "tests" / file).write_text(
            "".join(f"def {selector}():\n    {body.get(selector, 'pass')}\n"
                    for selector in selectors), encoding="utf-8")
    return tmp_path


def test_fast_ratchets_collect_all_failures_and_keep_exact_oracles(tmp_path, capsys):
    selectors = [s for group in fast.CHECKS.values() for s in group]
    root = fixture(tmp_path, {selectors[0]: "assert False, 'first defect'",
                              selectors[-1]: "assert False, 'last defect'"})
    assert fast.run(root) == 1
    captured = capsys.readouterr()
    assert "first defect" in captured.out and "last defect" in captured.out
    for selector in selectors:
        assert selector in captured.out
    for selector in (selectors[0], selectors[-1]):
        assert re.search(rf"FAIL [^\n]*::{selector}:.*\(\d+\.\d{{3}}s\)", captured.out)
    assert fast.CHECKS == {
        "test_complexity_budget.py": ("test_repository_stays_within_the_committed_baseline",),
        "test_no_silent_swallow.py": (
            "test_no_new_silent_exception_swallowing_on_playback_paths",
            "test_allow_list_shrinks_with_the_code",
            "test_broad_silent_handlers_across_src_only_shrink"),
        "test_openapi_drift.py": ("test_committed_openapi_matches_the_generated_document",),
        "test_subprocess_timeout_ratchet.py": (
            "test_every_blocking_subprocess_call_in_src_has_a_timeout",),
    }


def test_fast_ratchets_green_and_missing_selector(tmp_path, capsys):
    root = fixture(tmp_path, {})
    assert fast.run(root) == 0
    file = root / "tests/test_no_silent_swallow.py"
    file.write_text("def other(): pass\n", encoding="utf-8")
    assert fast.run(root) == 1
    output = capsys.readouterr().out
    assert "test_broad_silent_handlers_across_src_only_shrink" in output
    assert "missing or non-callable guard" in output


def test_fast_ratchets_reports_each_selector_when_module_import_fails(tmp_path, capsys):
    root = fixture(tmp_path, {})
    (root / "tests/test_complexity_budget.py").write_text("def (:\n", encoding="utf-8")
    assert fast.run(root) == 1
    output = capsys.readouterr().out
    assert "guard module failed to load" in output
    assert "test_repository_stays_within_the_committed_baseline" in output
    assert "SyntaxError" in output and re.search(r"\(\d+\.\d{3}s\)", output)
    assert "PASS test_no_silent_swallow.py::test_no_new_silent_exception_swallowing_on_playback_paths" in output


def test_fast_ratchets_rejects_optimized_python():
    completed = subprocess.run([sys.executable, "-O", str(ROOT / "scripts/ci/fast_ratchets.py")],
                               capture_output=True, text=True, timeout=10)
    assert completed.returncode != 0
    assert "assertions" in completed.stdout.lower()


def test_fast_ratchets_in_existing_lightweight_lane_only():
    text = (ROOT / ".github/workflows/develop-regressions.yml").read_text(encoding="utf-8")
    classify = text.split("\n  portable:\n", 1)[0]
    assert classify.count("python3 scripts/ci/fast_ratchets.py") == 1
    assert ("if: inputs.full != true\n        run: python3 scripts/ci/fast_ratchets.py") in classify
    assert "continue-on-error" not in classify
    assert "Mandatory splash and tab recovery regression" in classify
