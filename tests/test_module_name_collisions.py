"""Top-level module names must not shadow the stdlib or well-known packages (#107)."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Generic names that already ship; the list may only shrink (move into a package).
GENERIC_ALLOWED = {"cli", "errors", "server", "utils", "version"}
GENERIC_RISKY = GENERIC_ALLOWED | {
    "config", "util", "common", "helpers", "state", "models", "app", "main", "core",
    "test", "tests", "setup", "types", "typing_extensions", "six", "attr", "yaml",
    "requests", "gi", "dbus", "numpy", "click", "rich", "jinja2", "flask"}


def _modules():
    # Regex, not tomllib: the project supports Python 3.10, which has no tomllib.
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    block = re.search(r"^py-modules\s*=\s*\[(.*?)\]", text, re.S | re.M)
    assert block, "pyproject.toml has no py-modules list"
    return set(re.findall(r'"([^"]+)"', re.sub(r"#.*", "", block.group(1))))


def test_no_module_shadows_stdlib():
    assert sorted(_modules() & set(sys.stdlib_module_names)) == []


def test_no_new_generic_top_level_names():
    new = _modules() & GENERIC_RISKY - GENERIC_ALLOWED
    assert not new, f"generic top-level names collide with other distributions: {sorted(new)}"


def test_allowlist_has_no_stale_entries():
    assert GENERIC_ALLOWED <= _modules(), "remove names already moved into a package"
