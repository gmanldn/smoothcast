"""Conflict-marker guard (#700): a marker block must never reach develop again."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import conflict_markers as cm  # noqa: E402
import impact_select as imp  # noqa: E402

OPEN, MID, CLOSE = "<" * 7 + " HEAD", "=" * 7, ">" * 7 + " origin/develop"


def test_full_block_is_found_with_its_opening_line():
    assert cm.find_markers(f"x = 1\n{OPEN}\na\n{MID}\nb\n{CLOSE}\n") == 2


def test_underlines_and_partial_blocks_are_not_markers():
    assert cm.find_markers("Title\n=======\ntext\n") is None
    assert cm.find_markers(f"{OPEN}\nonly open\n") is None
    assert cm.find_markers(f"{MID}\n{CLOSE}\n") is None
    assert cm.find_markers(f"  {OPEN}\n  {MID}\n  {CLOSE}\n") is None  # indented: not a git marker


def test_scan_reports_files_and_main_exit_code(tmp_path, capsys):
    (tmp_path / "bad.py").write_text(f"{OPEN}\n{MID}\n{CLOSE}\n")
    (tmp_path / "ok.py").write_text("x = 1\n")
    assert cm.scan(["bad.py", "ok.py", "gone.py"], tmp_path) == [("bad.py", 1)]



def test_unparsable_source_warns_loudly_naming_the_file(tmp_path, capsys):
    for rel, text in {"src/a.py": "A = 1\n", "tests/test_a.py": f"import a\n{OPEN}\n{MID}\n{CLOSE}\n"}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    sel = imp.select(["src/a.py"], tmp_path)
    err = capsys.readouterr().err
    assert sel.full and "tests/test_a.py" in err and "FULL" in err and "WARNING" in err
