"""Raw ``sqlite3.connect`` calls in src are an explicit, reviewed inventory (#5758).

Runtime databases open through ``sqlite_busy.connect_bounded`` so busy time is
bounded and classified. A module that really needs a raw connection (read-only
verification, in-memory probe, its own budget owner) is listed here with the
exact number of calls; any other or additional raw connect fails until a human
classifies it.
"""
import ast
from collections import Counter
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

RAW_CONNECT_ALLOWED = {
    "diagnostics.py": 2,            # read-only inspection and an in-memory capability probe
    "importers.py": 1,              # read-only import of a foreign library database
    "install_store.py": 2,          # install journal owns its own busy budget
    "sqlite_backup.py": 2,          # online backup source (read-only) and staged copy
    "sqlite_backup_restore.py": 1,  # read-only verification of a backup
    "replica_freshness.py": 1,      # read-only freshness probe: mode=ro, 0.05 s budget
    "magnet_catalogue.py": 1,       # catalogue store owns its connect and timeout
    "sqlite_busy.py": 1,            # the bounded helper itself
}


def _raw_connects(source: str) -> int:
    count = 0
    for node in ast.walk(ast.parse(source)):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "connect"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "sqlite3"):
            count += 1
    return count


def _inventory() -> Counter:
    found = Counter()
    for path in sorted(SRC.rglob("*.py")):
        n = _raw_connects(path.read_text(encoding="utf-8"))
        if n:
            found[path.relative_to(SRC).as_posix()] = n
    return found


def test_raw_sqlite_connects_match_the_reviewed_inventory():
    assert dict(_inventory()) == RAW_CONNECT_ALLOWED


def test_scanner_counts_each_raw_connect_call():
    assert _raw_connects("import sqlite3\nsqlite3.connect('a')\nx = sqlite3.connect('b')\n") == 2
    assert _raw_connects("import sqlite3\nsqlite3.Connection\nother.connect('a')\n") == 0
