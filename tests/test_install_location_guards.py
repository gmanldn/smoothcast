"""Mutation-audit guards for setup/install_location.py (update/install safety).

Guard only: no product behaviour changes. POSIX-oriented: lock, symlink and
uid checks use os.O_NOFOLLOW/flock/getuid; the Windows branches are not run here.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import install_location as il

posix_only = pytest.mark.skipif(
    os.name == "nt" or not hasattr(os, "O_NOFOLLOW"), reason="POSIX lock/link semantics")


def test_empty_config_environment_values_fall_back_to_the_home_defaults(tmp_path):
    env = {"XDG_CONFIG_HOME": "", "APPDATA": "", "LOCALAPPDATA": ""}
    assert il.config_path("linux", home=tmp_path, env=env) == (
        tmp_path / ".config" / "smoothcast" / "install-location")
    assert il.config_path("windows", home=tmp_path, env=env) == (
        tmp_path / "AppData" / "Roaming" / "SmoothCast" / "install-location")
    assert il.default_directory("windows", home=tmp_path, env=env) == (
        tmp_path / "AppData" / "Local" / "Programs" / "smoothcast")


def test_set_config_environment_values_are_honoured(tmp_path):
    env = {"XDG_CONFIG_HOME": str(tmp_path / "x"), "APPDATA": str(tmp_path / "a"),
           "LOCALAPPDATA": str(tmp_path / "l")}
    assert il.config_path("linux", home=tmp_path, env=env) == (
        tmp_path / "x" / "smoothcast" / "install-location")
    assert il.config_path("windows", home=tmp_path, env=env) == (
        tmp_path / "a" / "SmoothCast" / "install-location")
    assert il.default_directory("windows", home=tmp_path, env=env) == (
        tmp_path / "l" / "Programs" / "smoothcast")


def test_an_unknown_platform_has_no_default_install_directory(tmp_path):
    with pytest.raises(ValueError):
        il.default_directory("plan9", home=tmp_path, env={})


def _pointer(tmp_path, text):
    env = {"XDG_CONFIG_HOME": str(tmp_path / "cfg")}
    pointer = il.config_path("linux", home=tmp_path, env=env)
    pointer.parent.mkdir(parents=True)
    pointer.write_text(text, encoding="utf-8")
    return env


def _set_user_home(monkeypatch, home):
    """Set both POSIX and Windows home variables for pathlib.expanduser()."""
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def test_a_relative_saved_install_path_is_ignored(tmp_path):
    env = _pointer(tmp_path, "relative/smoothcast\n")
    assert il.saved_directory("linux", home=tmp_path, env=env) is None


def test_the_saved_install_path_is_trimmed_and_user_expanded(tmp_path, monkeypatch):
    _set_user_home(monkeypatch, tmp_path / "h")
    env = _pointer(tmp_path, "  ~/apps/smoothcast  \n")
    assert il.saved_directory("linux", home=tmp_path, env=env) == tmp_path / "h" / "apps" / "smoothcast"


# ---- destination selection and validation -------------------------------------

def test_an_explicit_destination_is_never_prompted_for(tmp_path, monkeypatch):
    monkeypatch.setattr(il.sys.stdin, "isatty", lambda: True)
    chosen = il.select_directory("linux", explicit=str(tmp_path / "chosen"), home=tmp_path, env={},
                                 input_fn=lambda _p: pytest.fail("explicit path prompted"))
    assert chosen == tmp_path / "chosen"


def test_a_non_interactive_session_is_never_prompted(tmp_path, monkeypatch):
    monkeypatch.setattr(il.sys.stdin, "isatty", lambda: False)
    chosen = il.select_directory("linux", home=tmp_path, env={},
                                 input_fn=lambda _p: pytest.fail("non-tty prompted"))
    assert chosen == tmp_path / ".local" / "opt" / "smoothcast"


def test_an_interrupted_prompt_keeps_the_default(tmp_path, monkeypatch):
    monkeypatch.setattr(il.sys.stdin, "isatty", lambda: True)

    def eof(_prompt):
        raise EOFError

    chosen = il.select_directory("linux", home=tmp_path, env={}, input_fn=eof)
    assert chosen == tmp_path / ".local" / "opt" / "smoothcast"


def test_a_typed_destination_is_user_expanded(tmp_path, monkeypatch):
    monkeypatch.setattr(il.sys.stdin, "isatty", lambda: True)
    _set_user_home(monkeypatch, tmp_path / "h")
    chosen = il.select_directory("linux", home=tmp_path, env={}, input_fn=lambda _p: " ~/apps ")
    assert chosen == tmp_path / "h" / "apps"


@posix_only
def test_the_selected_destination_keeps_its_terminal_symlink(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    assert il.select_directory("linux", explicit=str(link), home=tmp_path, env={}) == link


def _source(tmp_path, name="source"):
    src = tmp_path / name
    (src / "src").mkdir(parents=True)
    (src / "src" / "app.py").write_text("print('hi')\n")
    (src / "setup").mkdir()
    (src / "setup" / "bootstrap.py").write_text("# bootstrap\n")
    (src / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n')
    return src


def test_a_valid_fresh_destination_is_accepted(tmp_path):
    il.validate_destination(_source(tmp_path), tmp_path / "install")


def test_the_filesystem_root_is_not_an_install_target(tmp_path):
    with pytest.raises(ValueError):
        il.validate_destination(_source(tmp_path), Path(Path.cwd().anchor))


def test_the_home_directory_is_not_an_install_target(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _set_user_home(monkeypatch, home)
    with pytest.raises(ValueError):
        il.validate_destination(_source(tmp_path), home)


def test_the_source_checkout_is_not_an_install_target(tmp_path):
    source = _source(tmp_path)
    with pytest.raises(ValueError):
        il.validate_destination(source, source)


def test_a_destination_inside_the_source_is_refused(tmp_path):
    source = _source(tmp_path)
    with pytest.raises(ValueError):
        il.validate_destination(source, source / "nested" / "install")


def test_a_destination_containing_the_source_is_refused(tmp_path):
    outer = tmp_path / "outer"
    outer.mkdir()
    # Looks like a previous SmoothCast install so only the containment rule can refuse it.
    (outer / "setup").mkdir()
    (outer / "setup" / "bootstrap.py").write_text("# old\n")
    (outer / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n')
    source = _source(outer)
    with pytest.raises(ValueError, match="separate from the source"):
        il.validate_destination(source, outer)


def test_a_destination_that_is_a_file_is_refused(tmp_path):
    target = tmp_path / "install"
    target.write_text("not a directory")
    with pytest.raises(ValueError, match="not a directory"):
        il.validate_destination(_source(tmp_path), target)


def test_an_existing_empty_directory_is_accepted(tmp_path):
    target = tmp_path / "install"
    target.mkdir()
    il.validate_destination(_source(tmp_path), target)


def test_a_non_empty_directory_without_a_manifest_is_refused(tmp_path):
    target = tmp_path / "install"
    target.mkdir()
    (target / "notes.txt").write_text("user files")
    with pytest.raises(ValueError, match="another application or user files"):
        il.validate_destination(_source(tmp_path), target)


def test_a_directory_owned_by_another_application_is_refused(tmp_path):
    target = tmp_path / "install"
    (target / "setup").mkdir(parents=True)
    (target / "setup" / "bootstrap.py").write_text("# someone else\n")
    (target / "pyproject.toml").write_text('[project]\nname = "other-app"\n')
    with pytest.raises(ValueError, match="non-SmoothCast"):
        il.validate_destination(_source(tmp_path), target)


def test_a_manifest_without_the_bootstrap_is_not_an_existing_install(tmp_path):
    target = tmp_path / "install"
    target.mkdir()
    (target / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n')
    with pytest.raises(ValueError, match="non-SmoothCast"):
        il.validate_destination(_source(tmp_path), target)


def test_a_previous_smoothcast_install_may_be_replaced(tmp_path):
    target = tmp_path / "install"
    (target / "setup").mkdir(parents=True)
    (target / "setup" / "bootstrap.py").write_text("# old\n")
    (target / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n')
    il.validate_destination(_source(tmp_path), target)


# ---- source copy transaction -------------------------------------------------

def _install(source, destination):
    with il.installed_sources(source, destination):
        pass


@posix_only
def test_a_symlink_in_the_source_tree_is_refused_and_nothing_is_installed(tmp_path):
    source = _source(tmp_path)
    (source / "src" / "link.py").symlink_to(source / "src" / "app.py")
    destination = tmp_path / "install"
    with pytest.raises(ValueError, match="linked or special"):
        _install(source, destination)
    assert not destination.exists()


@posix_only
def test_a_special_file_in_the_source_tree_is_refused(tmp_path):
    source = _source(tmp_path)
    os.mkfifo(source / "src" / "pipe")
    destination = tmp_path / "install"
    with pytest.raises(ValueError, match="linked or special"):
        _install(source, destination)
    assert not destination.exists()


@posix_only
def test_a_dangling_top_level_symlink_is_refused(tmp_path):
    source = _source(tmp_path)
    (source / "README.md").symlink_to(tmp_path / "missing")
    destination = tmp_path / "install"
    with pytest.raises(ValueError, match="linked or special"):
        _install(source, destination)
    assert not destination.exists()


def test_caches_vcs_data_and_environments_are_not_copied(tmp_path):
    source = _source(tmp_path)
    for name in (".git", ".venv", "__pycache__"):
        (source / "src" / name).mkdir()
        (source / "src" / name / "x").write_text("x")
    (source / "src" / "stale.pyc").write_bytes(b"\0")
    (source / "src" / il.BUILD_MARKER).write_text("forged\n")
    destination = tmp_path / "install"
    with il.installed_sources(source, destination):
        copied = sorted(p.name for p in (destination / "src").iterdir())
    assert copied == ["app.py"]


def test_no_build_marker_is_written_for_a_source_without_its_own_git_metadata(tmp_path):
    import subprocess
    repo = tmp_path / "repo"
    source = _source(repo, "sub")
    git = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], check=True)
    destination = tmp_path / "install"
    with il.installed_sources(source, destination):
        assert not (destination / "src" / il.BUILD_MARKER).exists()


def test_an_unparseable_revision_is_not_recorded(tmp_path, monkeypatch):
    source = _source(tmp_path)
    (source / ".git").mkdir()
    monkeypatch.setattr(il.subprocess, "run", lambda *a, **k: __import__("types").SimpleNamespace(
        stdout="not-a-sha\n", returncode=0))
    assert il._clean_source_revision(source) is None


# ---- source revision provenance ----------------------------------------------

def _git_repo(tmp_path, date=None):
    import subprocess
    repo = tmp_path / "gitrepo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    if date:
        env["GIT_COMMITTER_DATE"] = date
        env["GIT_AUTHOR_DATE"] = date
    (repo / "a.txt").write_text("a")
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env)
    return repo


def test_a_clean_checkout_reports_its_head_revision(tmp_path):
    import subprocess
    repo = _git_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    assert il._clean_source_revision(repo) == head


def test_an_untracked_file_makes_the_checkout_unclean(tmp_path):
    repo = _git_repo(tmp_path)
    (repo / "sub").mkdir()
    (repo / "sub" / "new.txt").write_text("untracked")
    assert il._clean_source_revision(repo) is None


def test_a_malformed_revision_is_not_trusted_even_when_status_is_clean(tmp_path, monkeypatch):
    import types
    (tmp_path / ".git").mkdir()

    def fake(cmd, **_kw):
        out = "not-a-sha\n" if "rev-parse" in cmd else ""
        return types.SimpleNamespace(stdout=out, returncode=0)

    monkeypatch.setattr(il.subprocess, "run", fake)
    assert il._clean_source_revision(tmp_path) is None


def test_the_commit_date_is_recorded_in_utc(tmp_path):
    repo = _git_repo(tmp_path, date="2024-03-05T23:30:00+0200")
    rev = il._clean_source_revision(repo)
    assert il._clean_commit_date(repo, rev) == "2024-03-05 213000"


def test_a_commit_date_without_a_zone_is_not_recorded(tmp_path, monkeypatch):
    import types
    monkeypatch.setattr(il.subprocess, "run", lambda *a, **k: types.SimpleNamespace(
        stdout="2024-03-05T23:30:00\n", returncode=0))
    assert il._clean_commit_date(tmp_path, "a" * 40) is None


def test_the_revision_marker_is_skipped_when_the_copied_tree_has_no_src(tmp_path, monkeypatch):
    monkeypatch.setattr(il, "_clean_source_revision", lambda _s: "a" * 40)
    monkeypatch.setattr(il, "_clean_commit_date", lambda *_a: pytest.fail("date read for a missing tree"))
    destination = tmp_path / "dest"
    destination.mkdir()
    il._record_source_revision(tmp_path, destination, "a" * 40)
    assert list(destination.iterdir()) == []


# ---- transaction lock --------------------------------------------------------

def test_the_lock_name_is_a_stable_32_hex_digest_beside_the_install(tmp_path):
    path = il._lock_path(tmp_path / "install")
    assert path.parent == tmp_path.resolve()
    import re
    assert re.fullmatch(r"\.smoothcast-install-[0-9a-f]{32}\.lock", path.name)
    assert il._lock_path(tmp_path / "install") == path
    assert il._lock_path(tmp_path / "other") != path


@posix_only
def test_a_new_lock_file_is_private_to_the_owner(tmp_path):
    old = os.umask(0o022)
    try:
        with il._transaction_lock(tmp_path / "install"):
            mode = il._lock_path(tmp_path / "install").stat().st_mode & 0o777
    finally:
        os.umask(old)
    assert mode == 0o600


@posix_only
def test_a_symlinked_lock_is_refused_with_a_clear_reason(tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("")
    lock = il._lock_path(tmp_path / "install")
    lock.symlink_to(target)
    with pytest.raises(OSError, match="Refusing linked installation lock"):
        with il._transaction_lock(tmp_path / "install"):
            pass


@posix_only
def test_a_non_regular_lock_file_is_refused(tmp_path):
    os.mkfifo(il._lock_path(tmp_path / "install"))
    with pytest.raises(OSError, match="Invalid installation lock"):
        with il._transaction_lock(tmp_path / "install"):
            pass


@posix_only
def test_a_hard_linked_lock_file_is_refused(tmp_path):
    lock = il._lock_path(tmp_path / "install")
    lock.write_text("")
    os.link(lock, tmp_path / "second-name")
    with pytest.raises(OSError, match="Invalid installation lock"):
        with il._transaction_lock(tmp_path / "install"):
            pass


@posix_only
def test_a_lock_owned_by_another_user_is_refused(tmp_path, monkeypatch):
    lock = il._lock_path(tmp_path / "install")
    lock.write_text("")
    other = os.getuid() + 1
    monkeypatch.setattr(il.os, "getuid", lambda: other)
    with pytest.raises(OSError, match="another user"):
        with il._transaction_lock(tmp_path / "install"):
            pass
