"""Every runtime sqlite3.connect owner is listed in docs/SQLITE.md (#5758)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_sqlite_connect_owners_are_inventoried():
    doc = (ROOT / "docs" / "SQLITE.md").read_text(encoding="utf-8")
    owners = {p.relative_to(ROOT).as_posix()
              for p in (ROOT / "src").rglob("*.py")
              if re.search(r"\bsqlite3\.connect\(", p.read_text(encoding="utf-8"))}
    assert owners
    missing = sorted(o for o in owners if f"`{o}`" not in doc)
    assert not missing, f"add to docs/SQLITE.md inventory: {missing}"
