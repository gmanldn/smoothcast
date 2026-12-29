"""Static guard: every Playwright-driven suite is in the MAJOR browser gate (#5669).

Split from test_major_browser_smoke_runner.py so ship can run it in seconds as a
mandatory pre-merge guard; the runner file itself needs a real daemon and stays central.
"""
from __future__ import annotations

import ast
import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "smoothcast_major_browser_smoke_registry", ROOT / "scripts" / "ci" / "major_browser_smoke.py")
smoke = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = smoke  # dataclasses resolve their module
SPEC.loader.exec_module(smoke)


sys.path.insert(0, str(ROOT / "scripts" / "ci"))
from check_pr_identity import playwright_driven


def browser_suite_paths(root):
    return {path.relative_to(root).as_posix() for path in root.glob("tests/test_*.py")
            if playwright_driven(path.read_text(encoding="utf-8"))}


def test_every_playwright_suite_is_in_the_major_gate():
    """A new real-browser test file cannot silently stay outside the MAJOR gate."""
    driving = browser_suite_paths(ROOT)
    assert driving, "no Playwright-driven suites found; the scan is broken"
    missing = driving - set(smoke.gate_files())
    assert not missing, f"add to EXISTING_BROWSER_SUITES: {sorted(missing)}"


@pytest.mark.parametrize("source,expected", [
    ("import playwright", True),
    ("from playwright.sync_api import sync_playwright", True),
    ("import os, playwright.sync_api as pw", True),
    ('import pytest\npytest.importorskip("playwright.sync_api")', True),
    ('import pytest as pt\npt.importorskip(\n    "playwright.async_api"\n)', True),
    ('from pytest import importorskip as require\nrequire("playwright")', True),
    ('import pytest\npytest.importorskip(modname="playwright.sync_api")', True),
    ('# import playwright\n"""from playwright import example"""', False),
    ('"""\nimport playwright\n"""', False),
    ('import pytest\npytest.importorskip("playwright_fake")', False),
    ('from .playwright import helper', False),
    ('import pytest\npytest.importorskip("other")', False),
])
def test_playwright_inventory_recognises_real_import_forms(source, expected):
    assert playwright_driven(source) is expected


def test_importorskip_suite_cannot_escape_inventory(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_direct.py").write_text("import playwright", encoding="utf-8")
    (tests / "test_optional.py").write_text(
        'import pytest\npytest.importorskip("playwright.sync_api")', encoding="utf-8")
    (tests / "test_unrelated.py").write_text("import json", encoding="utf-8")
    gated = {"tests/test_direct.py"}
    assert browser_suite_paths(tmp_path) - gated == {"tests/test_optional.py"}
    assert browser_suite_paths(tmp_path) - (gated | {"tests/test_optional.py"}) == set()


def ungated_playwright_cases(source):
    """Test functions that launch Playwright themselves with no opt-in mark: they fail where it is missing."""
    tree = ast.parse(source)
    if any(isinstance(node, ast.Assign) and "pytestmark" in ast.unparse(node.targets[0])
           and re.search("skipif|SKIP_UNLESS", ast.unparse(node.value)) for node in tree.body):
        return []
    return [case.name for case in ast.walk(tree)
            if isinstance(case, ast.FunctionDef) and case.name.startswith("test_")
            and any(isinstance(node, ast.ImportFrom) and any(n.name == "sync_playwright" for n in node.names)
                    for node in ast.walk(case))
            and not any(re.search("skipif|SKIP_UNLESS", ast.unparse(mark))
                        for mark in case.decorator_list)]


def evaluated_waits(source):
    """Lines whose ``wait_for_function`` gets a bare expression, not a function."""
    return [node.lineno for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "wait_for_function" and node.args
            and isinstance(node.args[0], ast.Constant)
            and not re.match(r"\s*(async\s+)?(function\b|\w+\s*=>|\([^()]*\)\s*=>)", node.args[0].value)]


def test_every_playwright_case_is_opt_in():
    """#10477: the regression jobs have no Playwright; the browser shards set the opt-in and refuse skips."""
    sources = {path.name: path.read_text(encoding="utf-8") for path in sorted(ROOT.glob("tests/test_*.py"))}
    found = {name: cases for name, source in sources.items()
             if "import sync_playwright" in source and (cases := ungated_playwright_cases(source))}
    assert not found, f"mark these skipif not opted in: {found}"
    assert ungated_playwright_cases("def test_a():\n    from playwright.sync_api import sync_playwright") == ["test_a"]


def test_waits_on_the_real_room_pass_a_function():
    """#10477: the room's CSP blocks a bare expression as soon as it is polled twice, so it passes only by luck."""
    found = {}
    for path in sorted(ROOT.glob("tests/*.py")):
        source = path.read_text(encoding="utf-8")
        if "wait_for_function(" in source and ("browser_journeys import" in source or "PortalRig" in source):
            if lines := evaluated_waits(source):
                found[path.name] = lines
    assert not found, f"pass '() => ...' to wait_for_function: {found}"
    assert evaluated_waits("page.wait_for_function('window.ready')") == [1]
    assert evaluated_waits("page.wait_for_function('([a, b]) => a')\npage.wait_for_function('() => 1')") == []
