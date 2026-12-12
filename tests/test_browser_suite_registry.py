"""Static guard: every Playwright-driven suite is in the MAJOR browser gate (#5669).

Split from test_major_browser_smoke_runner.py so ship can run it in seconds as a
mandatory pre-merge guard; the runner file itself needs a real daemon and stays central.
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "smoothcast_major_browser_smoke_registry", ROOT / "scripts" / "ci" / "major_browser_smoke.py")
smoke = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = smoke  # dataclasses resolve their module
SPEC.loader.exec_module(smoke)


def playwright_driven(source):
    """Recognise explicit Playwright imports and literal pytest.importorskip calls."""
    nodes = list(ast.walk(ast.parse(source)))
    pytest_names, require_names = set(), set()
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split('.')[0] == 'playwright':
                    return True
                if alias.name == 'pytest':
                    pytest_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            if (node.module or '').split('.')[0] == 'playwright':
                return True
            if node.module == 'pytest':
                require_names.update(alias.asname or alias.name for alias in node.names
                                     if alias.name == 'importorskip')
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Name) and func.id in require_names
                or isinstance(func, ast.Attribute) and func.attr == 'importorskip'
                and isinstance(func.value, ast.Name) and func.value.id in pytest_names):
            continue
        arg = node.args[0] if node.args else next(
            (kw.value for kw in node.keywords if kw.arg == 'modname'), None)
        if (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                and arg.value.split('.')[0] == 'playwright'):
            return True
    return False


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
