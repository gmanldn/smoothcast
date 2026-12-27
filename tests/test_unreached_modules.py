"""No new module in src/ that the web product cannot reach (#9325)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import unreached_modules  # noqa: E402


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
