"""The high-signal Ruff bug rules stay on and clean (#5831)."""
import shutil
import subprocess
from pathlib import Path

import pytest

try:  # tomllib is 3.11+; Python 3.10 uses tomli when present
    import tomllib
except ModuleNotFoundError:
    tomllib = pytest.importorskip("tomli", reason="no TOML parser on this Python")

ROOT = Path(__file__).resolve().parents[1]
RULES = {"B017", "B025", "B904", "PLE2502", "PLE2515"}


def test_the_bug_finding_rules_are_selected():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    assert RULES <= set(config["tool"]["ruff"]["lint"]["select"])


def test_the_tree_is_clean_under_the_bug_finding_rules():
    if shutil.which("ruff") is None:
        pytest.skip("ruff is not installed")
    result = subprocess.run(
        ["ruff", "check", "--no-cache", "--output-format", "concise", "src", "scripts", "tests", "setup"],
        cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout[-2000:]
