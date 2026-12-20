import os
import stat
from collections import namedtuple

import json

import pytest

import storage_folder as sf

Usage = namedtuple("Usage", "total used free")


def _plenty(_p):
    return Usage(10 ** 12, 0, 10 ** 12)


def test_good_folder_gets_a_private_marked_subfolder(tmp_path):
    out = sf.choose(tmp_path / "data", app_root=tmp_path / "app", disk_usage=_plenty)
    assert out.ok and out.folder == (tmp_path / "data").resolve() / sf.MARKER
    if os.name != "nt":  # POSIX permission bits do not exist on Windows
        assert stat.S_IMODE(out.folder.stat().st_mode) == 0o700
    assert out.warning == ""


def test_low_free_space_is_accepted_with_a_warning(tmp_path):
    out = sf.choose(tmp_path, app_root=tmp_path / "app", disk_usage=lambda _p: Usage(1, 1, 10))
    assert out.ok and "free space" in out.warning


@pytest.mark.parametrize("bad", ["relative/dir", ""])
def test_relative_or_empty_paths_are_rejected(tmp_path, bad):
    out = sf.choose(bad, app_root=tmp_path, disk_usage=_plenty)
    assert not out.ok and out.folder is None and out.reason


def test_symlinked_choice_is_refused_and_target_untouched(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    out = sf.choose(link, app_root=tmp_path / "app", disk_usage=_plenty)
    assert not out.ok and not (real / sf.MARKER).exists()


def test_symlinked_subfolder_is_refused(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    base = tmp_path / "base"
    base.mkdir()
    (base / sf.MARKER).symlink_to(elsewhere)
    assert not sf.choose(base, app_root=tmp_path / "app", disk_usage=_plenty).ok


def test_folder_inside_the_install_is_refused(tmp_path):
    app = tmp_path / "app"
    (app / "cache").mkdir(parents=True)
    out = sf.choose(app / "cache", app_root=app, disk_usage=_plenty)
    assert not out.ok and "install" in out.reason


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_world_writable_folder_is_refused_including_sticky_dirs(tmp_path):
    open_dir = tmp_path / "open"
    open_dir.mkdir()
    open_dir.chmod(0o777)
    assert not sf.choose(open_dir, app_root=tmp_path / "app", disk_usage=_plenty).ok
    sticky = tmp_path / "sticky"
    sticky.mkdir()
    sticky.chmod(0o1777)
    out = sf.choose(sticky, app_root=tmp_path / "app", disk_usage=_plenty)
    assert not out.ok and "writable by everyone" in out.reason


def test_unwritable_parent_is_rejected_without_raising(tmp_path):
    file_in_way = tmp_path / "file"
    file_in_way.write_text("x")
    out = sf.choose(file_in_way / "sub", app_root=tmp_path / "app", disk_usage=_plenty)
    assert not out.ok and out.reason


def test_configured_uses_a_valid_choice_and_ignores_bad_ones(tmp_path):
    cfg = tmp_path / "config.json"
    app = tmp_path / "app"
    assert sf.configured(app, config_file=cfg) is None                       # no file
    cfg.write_text('{"storage_folder": "relative"}')
    assert sf.configured(app, config_file=cfg) is None                       # invalid
    cfg.write_text(json.dumps({"storage_folder": str(tmp_path / "big")}))  # escapes backslashes
    got = sf.configured(app, config_file=cfg)
    assert got == (tmp_path / "big").resolve() / sf.MARKER
    cfg.write_text("[1]")
    assert sf.configured(app, config_file=cfg) is None                       # wrong shape
