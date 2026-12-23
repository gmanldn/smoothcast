"""Regression coverage for checked Node assertion harnesses."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import textwrap

_spec = importlib.util.spec_from_file_location(
    "weak_test_guard_node", Path(__file__).resolve().parents[1] / "scripts/ci/weak_test_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


def findings(source: str):
    return [finding.rule for finding in guard.check_source(textwrap.dedent(source), "tests/test_node.py")]


def test_checked_node_builtin_assertions_count():
    source = '''
        import subprocess
        def test_node_contract():
            harness = 'const assert=require("node:assert/strict"); assert.equal(1, 1);'
            subprocess.run(["node", "-"], input=harness, check=True)
    '''
    assert findings(source) == []


def test_checked_node_throwing_assertion_helper_counts():
    source = '''
        import subprocess
        def test_node_contract():
            harness = "const assert=(ok,msg)=>{if(!ok)throw Error(msg)}; assert(true, 'ok');"
            subprocess.run(["node", "-"], input=harness, check=True)
    '''
    assert findings(source) == []


def test_checked_node_assertions_from_an_imported_script_count():
    source = '''
        import subprocess
        from test_helpers import DOM, _script
        def test_node_contract():
            harness = "const makeNode=()=>({});"
            checks = "assert.equal(makeNode() instanceof Object, true);"
            subprocess.run(["node", "-"], input=DOM + _script() + harness + checks,
                           text=True, check=True)
    '''
    assert findings(source) == []


def test_assert_text_without_a_node_assertion_module_or_helper_is_rejected():
    source = '''
        import subprocess
        def test_node_contract():
            harness = 'assert.equal(actual, expected);'
            subprocess.run(["node", "-"], input=harness, check=True)
    '''
    assert findings(source) == ["no-assertion"]


def test_node_assertion_without_check_true_is_rejected():
    source = '''
        import subprocess
        def test_node_contract():
            harness = 'const assert=require("node:assert/strict"); assert.equal(1, 1);'
            subprocess.run(["node", "-"], input=harness)
    '''
    assert findings(source) == ["no-assertion"]


def test_node_word_in_an_unrelated_command_does_not_count():
    source = '''
        import subprocess
        def test_other_command():
            harness = 'const assert=require("node:assert/strict"); assert.equal(1, 1);'
            subprocess.run(["echo", "node"], input=harness, check=True)
    '''
    assert findings(source) == ["no-assertion"]
