"""On Windows, user data lives in the profile, never in the MSI install tree (#533)."""
import os
import sys
from pathlib import Path

import pytest

import paths

# A drive-less path is not absolute on a real Windows runner, so qualify it there.
WIN = "C:/win" if os.name == "nt" else "/win"
INSTALL = Path(f"{WIN}/Program Files/SmoothCast")


@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", f"{WIN}/Users/Zoë Müller/AppData/Roaming")
    monkeypatch.setenv("LOCALAPPDATA", f"{WIN}/Users/Zoë Müller/AppData/Local")


@pytest.mark.parametrize("fn", [
    paths.config_dir, paths.cache_dir, paths.data_dir, paths.state_dir, paths.runtime_dir,
])
def test_user_dirs_are_outside_the_install_tree_and_keep_unicode(win, fn):
    d = fn()
    assert INSTALL not in (d, *d.parents)
    assert "Zoë Müller" in d.parts and "AppData" in d.parts


def test_relative_profile_variables_are_ignored(win, monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", "relative\\dir")
    monkeypatch.setenv("LOCALAPPDATA", "")
    home = tmp_path / "home"
    assert paths.config_dir(home) == home / "AppData" / "Roaming" / paths.APP_DIR
    assert paths.data_dir(home) == home / "AppData" / "Local" / paths.APP_DIR
    assert paths.state_dir(home) == home / "AppData" / "Roaming" / paths.APP_DIR
    assert paths.runtime_dir(home) == home / "AppData" / "Local" / paths.APP_DIR / "runtime"


def test_working_directory_does_not_move_user_data(win, tmp_path, monkeypatch):
    before = paths.config_dir()
    monkeypatch.chdir(tmp_path)
    assert paths.config_dir() == before
