"""GUI-free health probe for staged generations (#580)."""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import bootstrap
import managed_generations as mg
import managed_probe as mp

pytestmark = pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"), reason="No race-safe staging primitive")

APP = "src/cast_control.py"


@pytest.fixture(autouse=True)
def _legacy_gtk_required(monkeypatch):
    """Pre-existing tests exercise the legacy native-GTK opt-in; GTK-free ones delenv."""
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")


def generation(tmp_path: Path, *, with_venv: bool = False) -> Path:
    gen = tmp_path / "generation"
    (gen / "src").mkdir(parents=True)
    (gen / APP).write_text("# app\n")
    if with_venv:
        (gen / ".venv" / "bin").mkdir(parents=True)
        (gen / ".venv" / "bin" / "python").write_text("#!/bin/sh\nexit 0\n")
    return gen


def green() -> None:
    """Make every runtime check succeed without running real subprocesses."""
    mock.patch.object(bootstrap, "check_tools", return_value=[]).start()
    mock.patch.object(bootstrap, "python_ok", return_value=True).start()
    mock.patch.object(bootstrap, "works", return_value=True).start()


def test_probe_rejects_generation_without_app_entry(tmp_path):
    gen = tmp_path / "empty"
    gen.mkdir()
    with mock.patch.object(bootstrap, "works",
                           side_effect=AssertionError("no subprocess")):
        assert mp.default_probe(gen) is False


def test_probe_only_runs_import_only_checks(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    calls = []
    gen = generation(tmp_path)
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda _p, code, **_: calls.append(code) or True):
        assert mp.default_probe(gen) is True
    assert calls == [bootstrap.GUI_CHECK, bootstrap.CAST_DEPENDENCIES_CHECK]


def test_probe_prefers_staged_venv_python(tmp_path):
    gen = generation(tmp_path, with_venv=True)
    seen = []
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda p, _code, **_: seen.append(Path(p)) or True):
        assert mp.default_probe(gen) is True
    assert seen == [gen / ".venv" / "bin" / "python"] * 2


def test_probe_falls_back_to_current_interpreter(tmp_path):
    gen = generation(tmp_path)
    seen = []
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda p, _code, **_: seen.append(Path(p)) or True):
        assert mp.default_probe(gen) is True
    assert seen == [Path(sys.executable)] * 2


@pytest.mark.parametrize("failing", ["python", "gui", "cast", "media"])
def test_probe_rejects_failed_runtime_check(tmp_path, failing):
    gen = generation(tmp_path)
    with mock.patch.object(bootstrap, "check_tools",
                           return_value=["ffmpeg (missing)"] if failing == "media" else []), \
         mock.patch.object(bootstrap, "python_ok", return_value=failing != "python"), \
         mock.patch.object(bootstrap, "works",
                           side_effect=[failing != "gui", failing != "cast"]):
        assert mp.default_probe(gen) is False


def test_default_probe_activates_a_staged_generation(tmp_path):
    root = tmp_path / "install"
    root.mkdir(mode=0o700)
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / APP).write_text("# app\n")
    data = (source / APP).read_bytes()
    commit = "a" * 40
    mg.stage_local_snapshot(root, source, commit, {
        APP: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}})
    green()
    try:
        import managed_activation as ma
        txn = ma.activate(root, commit, probe=mp.default_probe)
        ma.acknowledge(root, txn, commit)
        assert ma.read_active(root)["current"] == commit
    finally:
        mock.patch.stopall()


@pytest.mark.parametrize("with_venv", [False, True])
def test_probe_explicit_installed_fallback_never_overrides_stage_runtime(tmp_path, with_venv):
    gen = generation(tmp_path, with_venv=with_venv)
    installed_python = tmp_path / "installed" / ".venv" / "bin" / "python"
    installed_python.parent.mkdir(parents=True)
    installed_python.touch()
    seen = []
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda p, _code, **_: seen.append(Path(p)) or True):
        assert mp.default_probe(gen, fallback_python=installed_python)
    expected = gen / ".venv" / "bin" / "python" if with_venv else installed_python
    assert seen == [expected] * 2


def test_install_runtime_locates_the_install_owned_interpreter(tmp_path):
    assert mp.install_runtime(tmp_path) is None
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    assert mp.install_runtime(tmp_path) == python


def test_probe_passes_without_gtk_when_gtk_optional(tmp_path, monkeypatch):
    """A GTK-free machine must still pass the update health probe (#350, #961)."""
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    gen = generation(tmp_path)
    calls = []
    def works(_p, code, **_):
        calls.append(code)
        return code != bootstrap.GUI_CHECK
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works", side_effect=works):
        assert mp.default_probe(gen) is True
    assert bootstrap.GUI_CHECK not in calls


def test_probe_still_requires_gtk_for_legacy_native_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    gen = generation(tmp_path)
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda _p, code, **_: code != bootstrap.GUI_CHECK):
        assert mp.default_probe(gen) is False


def test_linux_core_packages_exclude_gtk_even_with_legacy_opt_in(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    for manager in bootstrap.LINUX_PACKAGES:
        assert not any("gi" in p or "gtk" in p or "adw" in p or "libadwaita" in p
                       or "gobject" in p for p in bootstrap.linux_packages(manager))
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    for manager, names in bootstrap.LINUX_CORE_PACKAGES.items():
        assert bootstrap.linux_packages(manager) == names
        assert not any("gtk" in name or "adwaita" in name for name in names)


def test_pick_runtime_accepts_gtk_free_python(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    with mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works", return_value=False):
        assert bootstrap.pick_runtime(["/usr/bin/python3"]) == Path("/usr/bin/python3")


@pytest.mark.parametrize("cast_ok,daemon_ok,media_ok,expected", [
    (True, True, True, True),
    (False, True, True, False),
    (True, False, True, False),
    (True, True, False, False),
])
def test_daemon_only_generation_ignores_legacy_gtk_requirement(
        tmp_path, monkeypatch, cast_ok, daemon_ok, media_ok, expected):
    gen = generation(tmp_path)
    (gen / APP).unlink()
    (gen / mp.DAEMON_ENTRY).write_text("# headless entry\n")
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")

    def works(_python, code, **_):
        assert code != bootstrap.GUI_CHECK, "GTK must not be probed"
        return cast_ok

    with mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works", side_effect=works), \
         mock.patch.object(mp, "daemon_importable", return_value=daemon_ok), \
         mock.patch.object(bootstrap, "check_tools",
                           return_value=[] if media_ok else ["ffmpeg"]):
        assert mp.default_probe(gen) is expected


# --- mutation-audit guards (#580): entry detection, runtime lookup and the
# daemon import check. Guard only; no product behaviour changes. ---

def _daemon_generation(tmp_path: Path, body: str = "VALUE = 1\n") -> Path:
    gen = tmp_path / "daemon-gen"
    (gen / "src").mkdir(parents=True)
    (gen / mp.DAEMON_ENTRY).write_text(body)
    return gen


def test_a_directory_named_like_an_entry_is_not_a_launchable_entry(tmp_path):
    gen = tmp_path / "gen"
    (gen / mp.APP_ENTRY).mkdir(parents=True)
    (gen / mp.DAEMON_ENTRY).mkdir(parents=True)
    assert mp.entry_present(gen) is False


def test_either_entry_alone_is_launchable(tmp_path):
    only_daemon = _daemon_generation(tmp_path)
    assert mp.entry_present(only_daemon) is True
    assert mp.entry_present(generation(tmp_path / "x")) is True


def test_install_runtime_prefers_python_over_python3_and_skips_directories(tmp_path):
    bin_dir = tmp_path / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "python").mkdir()          # a directory is not an interpreter
    (bin_dir / "python3").write_bytes(b"")
    assert mp.install_runtime(tmp_path) == bin_dir / "python3"
    (bin_dir / "python").rmdir()
    (bin_dir / "python").write_bytes(b"")
    assert mp.install_runtime(tmp_path) == bin_dir / "python"


def test_install_runtime_finds_a_windows_layout_interpreter(tmp_path):
    exe = tmp_path / ".venv" / "Scripts" / "python.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert mp.install_runtime(tmp_path) == exe


def test_probe_uses_the_staged_windows_layout_interpreter(tmp_path):
    gen = generation(tmp_path)
    exe = gen / ".venv" / "Scripts" / "python.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    seen = []
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda p, _c, **_: seen.append(Path(p)) or True):
        assert mp.default_probe(gen, fallback_python=tmp_path / "other")
    assert seen and set(seen) == {exe}


def test_probe_prefers_staged_python_over_python3(tmp_path):
    gen = generation(tmp_path, with_venv=True)
    (gen / ".venv" / "bin" / "python3").write_text("#!/bin/sh\nexit 0\n")
    seen = []
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda p, _c, **_: seen.append(Path(p)) or True):
        assert mp.default_probe(gen)
    assert set(seen) == {gen / ".venv" / "bin" / "python"}


def test_app_only_generation_never_runs_the_daemon_import_check(tmp_path, monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    gen = generation(tmp_path)
    with mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works", return_value=True), \
         mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(mp, "daemon_importable",
                           side_effect=AssertionError("no daemon entry to import")):
        assert mp.default_probe(gen) is True


def test_daemon_import_check_accepts_a_gtk_free_daemon(tmp_path):
    gen = _daemon_generation(tmp_path)
    assert mp.daemon_importable(gen, sys.executable) is True


def test_daemon_import_check_rejects_a_daemon_that_loads_gi(tmp_path):
    gen = _daemon_generation(tmp_path, "import gi\n")
    (gen / "src" / "gi.py").write_text("# stand-in for the GTK bindings\n")
    assert mp.daemon_importable(gen, sys.executable) is False


def test_daemon_import_check_rejects_a_daemon_that_fails_to_import(tmp_path):
    gen = _daemon_generation(tmp_path, "raise RuntimeError('broken release')\n")
    assert mp.daemon_importable(gen, sys.executable) is False


def test_daemon_import_check_imports_from_the_generation_src_not_ambient_paths(
        tmp_path, monkeypatch):
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    (decoy / "sc_core_daemon.py").write_text("import gi\n")
    (decoy / "gi.py").write_text("")
    monkeypatch.setenv("PYTHONPATH", str(decoy))
    gen = _daemon_generation(tmp_path)
    assert mp.daemon_importable(gen, sys.executable) is True


def test_daemon_import_check_drops_an_inherited_pythonhome(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONHOME", str(tmp_path / "no-such-home"))
    gen = _daemon_generation(tmp_path)
    assert mp.daemon_importable(gen, sys.executable) is True


def test_daemon_import_check_never_writes_bytecode_into_the_generation(
        tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    gen = _daemon_generation(tmp_path)
    assert mp.daemon_importable(gen, sys.executable) is True
    assert not list(gen.rglob("__pycache__")) and not list(gen.rglob("*.pyc"))


def test_daemon_import_check_reads_the_bytecode_prepared_for_this_release(tmp_path, monkeypatch):
    """It recompiled every source, twice, while the room was unreachable (#10798)."""
    import subprocess
    import paths
    gen, cache = _daemon_generation(tmp_path), tmp_path / "cache"
    (gen / "src/sc_core_daemon.py").write_text("import os\nassert os.path.exists(__cached__), __cached__\n")
    monkeypatch.setattr(paths, "cache_dir", lambda: cache)
    assert mp.daemon_importable(gen, sys.executable) is False  # nothing prepared: this module insists on it
    subprocess.run([sys.executable, "-I", "-X", f"pycache_prefix={cache / 'bytecode'}", "-m", "compileall", "-q",
                    str((gen / "src").resolve())], check=True)
    assert mp.daemon_importable(gen, sys.executable) is True
    # Changed source is never hidden by what was prepared for the old one.
    (gen / "src/sc_core_daemon.py").write_text("raise SystemExit(5)  # a different length\n")
    assert mp.daemon_importable(gen, sys.executable) is False


def test_daemon_import_check_is_bounded_and_isolated(tmp_path):
    import subprocess
    gen = _daemon_generation(tmp_path)
    with mock.patch.object(mp.subprocess, "run",
                           return_value=mock.Mock(returncode=0)) as run:
        assert mp.daemon_importable(gen, "py") is True
    kwargs = run.call_args.kwargs
    assert kwargs["cwd"] == str(gen)
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert isinstance(kwargs["timeout"], (int, float)) and 0 < kwargs["timeout"] <= 120
    assert kwargs["env"]["PYTHONPATH"] == str(gen / "src")


@pytest.mark.parametrize("failure", [
    OSError("no interpreter"),
    __import__("subprocess").TimeoutExpired("py", 60),
    __import__("subprocess").SubprocessError("boom"),
])
def test_daemon_import_check_treats_a_launch_failure_as_not_importable(tmp_path, failure):
    gen = _daemon_generation(tmp_path)
    with mock.patch.object(mp.subprocess, "run", side_effect=failure):
        assert mp.daemon_importable(gen, "py") is False


def test_daemon_import_check_rejects_a_nonzero_exit(tmp_path):
    gen = _daemon_generation(tmp_path)
    with mock.patch.object(mp.subprocess, "run", return_value=mock.Mock(returncode=3)):
        assert mp.daemon_importable(gen, "py") is False


# --- default_probe branch guards (#580 audit): legacy GTK opt-in parsing and
# which generations it applies to; the cast-dependency and media-tool gates. ---

def _probe_with(gen, *, works, tools=()):
    seen = []

    def fake_works(_p, code, **_):
        seen.append(code)
        return works(code)

    with mock.patch.object(bootstrap, "check_tools", return_value=list(tools)), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works", side_effect=fake_works), \
         mock.patch.object(mp, "daemon_importable", return_value=True):
        return mp.default_probe(gen), seen


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "ON", " True ", "\tyes\n"])
def test_every_truthy_legacy_gtk_opt_in_spelling_requires_gtk(tmp_path, monkeypatch, value):
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", value)
    verdict, seen = _probe_with(generation(tmp_path),
                                works=lambda code: code != bootstrap.GUI_CHECK)
    assert verdict is False
    assert bootstrap.GUI_CHECK in seen


@pytest.mark.parametrize("value", ["", "0", "no", "off", "false", "2", "enabled"])
def test_other_legacy_gtk_opt_in_values_do_not_require_gtk(tmp_path, monkeypatch, value):
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", value)
    verdict, seen = _probe_with(generation(tmp_path),
                                works=lambda code: code != bootstrap.GUI_CHECK)
    assert verdict is True
    assert bootstrap.GUI_CHECK not in seen


def test_a_generation_with_a_daemon_entry_ignores_the_legacy_gtk_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    gen = generation(tmp_path)
    (gen / mp.DAEMON_ENTRY).write_text("# headless entry\n")
    verdict, seen = _probe_with(gen, works=lambda code: code != bootstrap.GUI_CHECK)
    assert verdict is True
    assert bootstrap.GUI_CHECK not in seen


def test_probe_refuses_a_runtime_missing_cast_dependencies(tmp_path, monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    verdict, seen = _probe_with(
        generation(tmp_path),
        works=lambda code: code != bootstrap.CAST_DEPENDENCIES_CHECK)
    assert verdict is False
    assert bootstrap.CAST_DEPENDENCIES_CHECK in seen


def test_probe_refuses_when_a_media_tool_is_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    verdict, _seen = _probe_with(generation(tmp_path), works=lambda _code: True,
                                 tools=["ffmpeg"])
    assert verdict is False


def test_probe_refuses_an_unusable_python_before_running_any_check(tmp_path, monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    with mock.patch.object(bootstrap, "python_ok", return_value=False), \
         mock.patch.object(bootstrap, "works",
                           side_effect=AssertionError("must not probe an unusable python")), \
         mock.patch.object(bootstrap, "check_tools", return_value=[]):
        assert mp.default_probe(generation(tmp_path)) is False
