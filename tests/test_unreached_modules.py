"""No new module in src/ that the web product cannot reach (#9325)."""
from __future__ import annotations

import ast
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import unreached_modules
import unwired_modules


def test_the_unreached_list_does_not_grow():
    baseline = set(json.loads(unreached_modules.BASELINE.read_text(encoding="utf-8"))["unreached"])
    grown = sorted(set(unreached_modules.unreached(ROOT / "src")) - baseline)
    assert not grown, (f"no path from the daemon, CLI or portal to: {', '.join(grown)}. "
                       "Wire each into the product; only the owner may add to the baseline.")


def test_lazy_and_launched_modules_count_as_reached(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    files = {"cli": "def main():\n    import lazy\n", "sc_core_daemon": "ARGS = ['-m', 'helper']\n",
             "portal": "from page import render\n", "lazy": "", "helper": "", "page": "",
             "installed": "", "orphan": "import orphan_child\n", "orphan_child": ""}
    for name, text in files.items():
        (src / f"{name}.py").write_text(text, encoding="utf-8")
    (tmp_path / "sc.py").write_text("import installed\n", encoding="utf-8")
    assert unreached_modules.unreached(src) == ["orphan", "orphan_child"]


def test_every_listed_module_names_the_issue_that_decides_it():
    baseline = json.loads(unreached_modules.BASELINE.read_text(encoding="utf-8"))
    listed = set(baseline["unreached"]) | set(json.loads(unwired_modules.BASELINE.read_text("utf-8"))["modules"])
    without = sorted(name for name in listed if not isinstance(baseline["issues"].get(name), int))
    assert not without, f"add an issue number for each to docs/unreached-baseline.json: {', '.join(without)}"
    assert 9325 not in baseline["issues"].values(), "name the issue that decides the module, not this ratchet"


def test_the_quick_scan_finds_what_the_syntax_tree_holds():
    text = '''"""Prose: import prose, and 'quoted' too."""
import one, two.part as t  # import comment
from three.sub import (
    name)
def late():
    if True: import four; from five import x
    hash_in_string = "# 'not a comment'"; import six
    return {'seven': "eight", "it's": 'nine'}
from . import sibling
'''
    imported, strings = unreached_modules.names(text)
    assert imported - {""} == {"one", "two", "three", "four", "five", "six"}
    constants = {node.value for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Constant)
                 and isinstance(node.value, str) and not node.value.startswith("Prose")}
    assert strings - {""} == constants


def test_both_ratchets_take_under_two_seconds_of_processor_time():
    """Processor time, not the clock: a busy machine must not fail this."""
    unwired_modules.unwired.cache_clear()
    began = time.process_time()
    unwired_modules.unwired()
    unreached_modules.unreached(ROOT / "src")
    assert time.process_time() - began < 2
