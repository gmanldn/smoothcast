"""Ratchet: no new hard-coded home paths or ``cast-control`` literals (#701).

New code must take locations from ``paths.py``. Existing offenders are listed
with their current counts; the count may only go down. When you migrate a file,
lower or delete its entry.
"""
import os
import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
PATTERN = re.compile(r"Path\.home\(\)|cast-control")
BASELINE = {
    "src/cast_lifecycle.py": 1,
    "src/demo_session.py": 1,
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


def test_cache_db_locations_unchanged(tmp_path):
    """Migrated cache DB defaults keep their pre-#701 on-disk location.

    Runs in a subprocess so no module in this process is reloaded and
    ``DEFAULT_DB`` can never leak a temporary directory into later tests.
    """
    import subprocess
    import sys
    code = (
        "import importlib, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from pathlib import Path\n"
        "base = Path(sys.argv[2])\n"
        "for name, leaf in (('library_index', 'library.sqlite3'),\n"
        "                   ('library_index_v2', 'library_v2.sqlite3'),\n"
        "                   ('replica_store', 'replicas.sqlite3')):\n"
        "    mod = importlib.import_module(name)\n"
        "    assert mod.DEFAULT_DB == base / 'smoothcast' / leaf, (name, mod.DEFAULT_DB)\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "XDG_CACHE_HOME"}
    env["XDG_CACHE_HOME"] = str(tmp_path)
    res = subprocess.run([sys.executable, "-c", code, str(SRC), str(tmp_path)],
                         env=env, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr


def test_diagnostics_learning_path_location_unchanged(tmp_path, monkeypatch):
    """diagnostics keeps reading receiver learning from the pre-#701 location."""
    import sys
    sys.path.insert(0, str(SRC))
    import paths
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    if sys.platform != "win32":
        assert paths.config_dir() == tmp_path / "xdg" / "cast-control"
    assert paths.config_dir(tmp_path / "h") .name == "cast-control"
    assert paths.home() == pathlib.Path.home()
