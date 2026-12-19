"""Ratchet: text-mode subprocess output under setup/ names its decoding (#265).

Windows decodes with the ANSI code page by default. Baselined entries are
Linux/macOS-only calls or files held by other agents; fix them, then lower this.
"""
import ast
import collections
import pathlib

SETUP = pathlib.Path(__file__).resolve().parents[1] / "setup"
BASELINE = {"bootstrap.py": 1, "checkout_refresh.py": 1, "launch.py": 3}


def _bare():
    found = collections.Counter()
    for path in sorted(SETUP.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("run", "Popen", "check_output"):
                kw = {k.arg: k.value for k in node.keywords}
                text = kw.get("text") or kw.get("universal_newlines")
                if isinstance(text, ast.Constant) and text.value is True \
                        and "encoding" not in kw and "errors" not in kw:
                    found[path.name] += 1
    return found


def test_no_new_undecoded_text_subprocess_in_setup():
    grown = {f: (n, BASELINE.get(f, 0)) for f, n in _bare().items() if n > BASELINE.get(f, 0)}
    assert not grown, f"add encoding='utf-8', errors='replace' (found, allowed): {grown}"


def test_baseline_has_no_stale_entries():
    now = _bare()
    stale = {f: n for f, n in BASELINE.items() if now.get(f, 0) < n}
    assert not stale, f"lower these counts: {stale}"
