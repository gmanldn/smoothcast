"""Red-first tests for the pure-AST weak-test guard (#5833), on synthetic sources."""
from __future__ import annotations

import importlib.util
import textwrap
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "weak_test_guard", Path(__file__).resolve().parents[1] / "scripts/ci/weak_test_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


def rules(source):
    return [f.rule for f in guard.check_source(textwrap.dedent(source), "t.py")]


def test_a_test_that_asserts_nothing_is_flagged():
    assert rules("def test_x():\n    value = 1 + 1\n") == ["no-assertion"]


def test_assertions_inside_subprocess_source_do_not_count_as_python_checks():
    source = '''
        import subprocess
        def test_node_contract():
            checks = "assert.equal(actual, expected)"
            subprocess.run(["node", "-"], input=checks, check=True)
    '''
    assert rules(source) == ["no-assertion"]


def test_checked_node_assertion_counts_as_a_test_check():
    source = '''
        import subprocess
        def test_node_contract():
            harness = 'const assert=require("node:assert/strict"); assert.equal(1, 1);'
            subprocess.run(["node", "-"], input=harness, check=True)
    '''
    assert rules(source) == []


def test_real_checks_count_as_assertions():
    assert rules("def test_a():\n    assert 1 + 1 == 2\n") == []
    assert rules("def test_b(self):\n    self.assertEqual(1, 1)\n") == []
    assert rules("import pytest\ndef test_c():\n    with pytest.raises(ValueError):\n        int('x')\n") == []
    assert rules("def test_d():\n    raise AssertionError('boom')\n") == []


def test_tautologies_are_flagged():
    assert rules("def test_a():\n    assert True\n") == ["tautology"]
    assert rules("def test_b():\n    x = 1\n    assert x == x\n") == ["tautology"]
    assert rules("def test_c():\n    assert 1 == 1\n") == ["tautology"]
    assert rules("def test_d(x):\n    assert x == 1\n") == []


def test_broad_raises_and_swallowed_failures_are_flagged():
    assert rules("import pytest\ndef test_a():\n    with pytest.raises(Exception):\n        f()\n") == ["broad-raises"]
    assert rules("def test_b(self):\n    with self.assertRaises(Exception):\n        f()\n") == ["broad-raises"]
    swallowed = rules("def test_c():\n    try:\n        f()\n    except Exception:\n        pass\n    assert True\n")
    assert "swallowed-failure" in swallowed
    assert rules("def test_d():\n    try:\n        f()\n    except Exception:\n        raise\n    assert f() == 1\n") == []
    assert rules("def test_e():\n    try:\n        f()\n    except ValueError:\n        pass\n    assert f() == 1\n") == []


def test_fixed_sleeps_are_flagged_but_polling_loops_are_not():
    assert rules("import time\ndef test_a():\n    time.sleep(1)\n    assert f()\n") == ["unbounded-sleep"]
    assert rules("import time\ndef test_b():\n    for _ in range(50):\n        if f():\n            break\n        time.sleep(0.1)\n    assert f()\n") == []


def test_skip_and_xfail_need_a_reason():
    assert rules("import pytest\n@pytest.mark.skip\ndef test_a():\n    assert f()\n") == ["skip-without-reason"]
    assert rules("import pytest\n@pytest.mark.skip(reason='needs a GPU')\ndef test_b():\n    assert f()\n") == []
    assert rules("import pytest\n@pytest.mark.xfail\ndef test_c():\n    assert f()\n") == ["skip-without-reason"]
    assert rules("import pytest\n@pytest.mark.xfail(reason='#1')\ndef test_d():\n    assert f()\n") == []


def test_helpers_and_unparseable_files_are_handled():
    assert rules("def helper():\n    return 1\n") == []
    assert rules("def (:\n") == ["syntax"]


def test_findings_name_file_line_and_rule_in_plain_words():
    (finding,) = guard.check_source("def test_x():\n    pass\n", "tests/test_x.py")
    assert str(finding).startswith("tests/test_x.py:1: [no-assertion] test_x never asserts")


def test_mutation_removing_the_assert_turns_a_clean_test_red():
    clean = "def test_x():\n    assert f() == 2\n"
    assert rules(clean) == []
    assert rules(clean.replace("assert f() == 2", "f()")) == ["no-assertion"]


def test_baseline_ratchet_only_reports_files_whose_count_rose():
    findings = guard.check_source("def test_a():\n    pass\n\ndef test_b():\n    pass\n", "tests/t.py")
    assert guard.over_baseline(findings, {"tests/t.py": {"no-assertion": 2}}) == []
    assert len(guard.over_baseline(findings, {"tests/t.py": {"no-assertion": 1}})) == 2
    assert len(guard.over_baseline(findings, {})) == 2
    assert guard.counts(findings) == {"tests/t.py": {"no-assertion": 2}}


def test_no_test_file_exceeds_its_recorded_weak_test_baseline():
    import json
    import subprocess

    root = Path(__file__).resolve().parents[1]
    names = subprocess.run(["git", "ls-files", "tests/*.py"], cwd=root, capture_output=True,
                           text=True, check=True).stdout.split()
    names = [n for n in names if n.count("/") == 1]
    baseline = json.loads(guard.BASELINE.read_text("utf-8"))
    over = guard.over_baseline(
        [f for n in names for f in guard.check_source((root / n).read_text("utf-8"), n)], baseline)
    assert not over, "new weak tests (fix them, never raise the baseline):\n" + "\n".join(map(str, over[:20]))
