"""Ratchet: no new hard-coded home paths or ``cast-control`` literals (#701).

New code must take locations from ``paths.py``. Existing offenders are listed
with their current counts; the count may only go down. When you migrate a file,
lower or delete its entry.
"""
import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
PATTERN = re.compile(r"Path\.home\(\)|cast-control")
BASELINE = {
    "src/cast_lifecycle.py": 1,
    "src/castctl.py": 4,
    "src/demo_session.py": 1,
    "src/diagnostics.py": 2,
    "src/link_sandbox_probe.py": 1,
    "src/portal_uploads.py": 1,
    "src/preferences_update_ui.py": 1,
    "src/server.py": 0,
    "src/smoothcast_assets/__init__.py": 1,
    "src/streamer.py": 1,
}


def _counts():
    found = {}
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "paths.py":
            continue
        n = len(PATTERN.findall(path.read_text(encoding="utf-8")))
        if n:
            found[path.relative_to(SRC.parent).as_posix()] = n
    return found


def test_no_new_hardcoded_paths():
    found = _counts()
    grown = {k: v for k, v in found.items() if v > BASELINE.get(k, 0)}
    assert not grown, f"use paths.py instead of hard-coded paths: {grown}"


def test_baseline_has_no_stale_entries():
    found = _counts()
    stale = {k: v for k, v in BASELINE.items() if found.get(k, 0) < v}
    assert not stale, f"lower these BASELINE entries: {stale}"


def test_cache_db_locations_unchanged(tmp_path, monkeypatch):
    """Migrated cache DB defaults keep their pre-#701 on-disk location."""
    import importlib
    import sys
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.syspath_prepend(str(SRC))
    for name, leaf in (("library_index", "library.sqlite3"), ("library_index_v2", "library_v2.sqlite3"),
                       ("replica_store", "replicas.sqlite3")):
        mod = importlib.reload(importlib.import_module(name)) if name in sys.modules else importlib.import_module(name)
        assert mod.DEFAULT_DB == tmp_path / "smoothcast" / leaf
