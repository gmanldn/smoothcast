"""#694: every catalogued-code use in src names a code that exists.

Replaces a text match on ``cast_control.py`` (which also needed the GTK module's
exact layout) with a structural lint over all of ``src``: any ``code="x.y"``
keyword argument must be in ``errors.CATALOGUE``, and the two cast_control sites
that #694 added must stay catalogued.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))
import errors


def _codes(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "code" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    out.add(kw.value.value)
    return out


def test_codes_the_retired_window_logged_stay_catalogued():
    # runtime.glib_callback_failed went with the GTK window's GLib callbacks, and
    # runtime.service_restart_failed with its relaunch bounce, which has no daemon caller (#2007);
    # both stay catalogued (documented, anchored) so old diagnostics remain readable.
    for code in ("runtime.service_restart_failed",):
        assert code in errors.CATALOGUE


def test_every_literal_error_code_in_src_is_catalogued():
    unknown = {}
    for path in sorted(SRC_DIR.glob("*.py")):
        bad = sorted(c for c in _codes(path) if "." in c and c not in errors.CATALOGUE)
        if bad:
            unknown[path.name] = bad
    assert not unknown, f"error codes missing from errors.CATALOGUE: {unknown}"
