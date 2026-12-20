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


ROOT = SRC.parent
# XDG/home fallbacks rebuilt outside paths.py. Every entry is justified; the
# count may only go down.
XDG_PATTERN = re.compile(r"XDG_CONFIG_HOME|XDG_CACHE_HOME|expanduser\(.~.\)")
XDG_ALLOWLIST = {
    # Run before ``paths`` is importable (bootstrap/installer, no src on sys.path).
    "setup/auto_update.py": 2,
    "setup/install_location.py": 1,
    # Runs before paths is importable; sc.py has only setup/ on sys.path; stdlib-only by
    # design (#3020). Verdict (#3492): allowlist was incomplete, not code wrong.
    "setup/portable_cache.py": 1,
    # Demo sandbox: reads the profile's own XDG_CONFIG_HOME and must fail
    # closed rather than fall back to the real home (docstring + one read).
    "src/demo_mode.py": 2,
    # Demo sandbox: writes the isolated profile's XDG_* env for the child.
    "src/demo_session.py": 2,
    # Launcher pins the core's resolved roots into the worker unit env (values come from paths.py).
    "setup/cast_agent_service.py": 2,
    # Env scrub list naming the variables to clear in GUI tests (not a path).
    # Leftovers: bare XDG root (no cast-control suffix) for non-app locations.
    "src/portal_uploads.py": 1,  # held by another lease (#2819); migrate later
    "src/streamer.py": 1,  # stream owner file; plan-first module, leave
}


def _xdg_counts():
    found = {}
    for base in (ROOT / "src", ROOT / "setup"):
        for path in sorted(base.rglob("*.py")):
            if path.name == "paths.py":
                continue
            n = len(XDG_PATTERN.findall(path.read_text(encoding="utf-8")))
            if n:
                found[path.relative_to(ROOT).as_posix()] = n
    return found


def test_no_new_xdg_or_home_fallbacks():
    found = _xdg_counts()
    grown = {k: v for k, v in found.items() if v > XDG_ALLOWLIST.get(k, 0)}
    assert not grown, f"use paths.py instead of rebuilding XDG/home fallbacks: {grown}"


def test_xdg_allowlist_has_no_stale_entries():
    found = _xdg_counts()
    stale = {k: v for k, v in XDG_ALLOWLIST.items() if found.get(k, 0) < v}
    assert not stale, f"lower these XDG_ALLOWLIST entries: {stale}"


def test_redaction_modules_use_paths_home(monkeypatch, tmp_path):
    """jank_watchdog/failure_boundary scrub the same home folder paths.home() names."""
    import sys
    sys.path.insert(0, str(SRC))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    import failure_boundary
    import jank_watchdog
    assert jank_watchdog.scrub_frames([f"{tmp_path}/x.py"]) == ("~/x.py",)
    assert failure_boundary.redact(f"{tmp_path}/x.py").startswith("~")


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
