"""Fast guard: every module in the [tool.mypy] files list must still exist (#5832)."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def gated_files():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    body = text.split("[tool.mypy]", 1)[1].split("\n[", 1)[0]
    match = re.search(r"(?ms)^files\s*=\s*(\[[^\]]*\])", body)
    assert match, "[tool.mypy] files list not found"
    return ast.literal_eval(match.group(1))


def test_every_gated_module_exists():
    missing = [f for f in gated_files() if not (ROOT / f).is_file()]
    assert not missing, f"mypy-gated modules renamed or deleted; update [tool.mypy] files: {missing}"


def test_gated_list_is_unique_and_sorted():
    files = gated_files()
    assert len(files) == len(set(files)), "duplicate entries in [tool.mypy] files"
    assert files == sorted(files), "keep [tool.mypy] files sorted to minimise merge conflicts"
