"""Actual OS exclusion, crash release and unsafe-path refusal."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from service_lifecycle_fence import reserve

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX lifecycle fence")


@pytest.fixture
def private(tmp_path):
    path = tmp_path.resolve() / "private"
    path.mkdir(mode=0o700)
    return path


def test_same_service_serialises_and_other_service_is_independent(private):
    with reserve(private, "mesh") as first:
        assert first is True
        inode = (private / ".mesh.rollout.lock").stat().st_ino
        with reserve(private, "mesh") as second:
            assert second is False
        with reserve(private, "portal") as other:
            assert other is True
    with reserve(private, "mesh") as next_owner:
        assert next_owner is True
        assert (private / ".mesh.rollout.lock").stat().st_ino == inode


def test_child_crash_releases_fence_without_removing_lock(private):
    script = ("import os,sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
              "from service_lifecycle_fence import reserve\n"
              "with reserve(Path(sys.argv[2]),'mesh') as owned:\n"
              " assert owned; print('ready',flush=True); sys.stdin.read(); os._exit(17)\n")
    argv = [sys.executable, "-u", "-c", script,
            str(Path(__file__).resolve().parents[1] / "src"), str(private)]
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        import select
        assert select.select([child.stdout], [], [], 5)[0]
        assert child.stdout.readline().strip() == "ready"
        with reserve(private, "mesh") as held:
            assert held is False
        child.stdin.close()
        assert child.wait(timeout=5) == 17
        with reserve(private, "mesh") as recovered:
            assert recovered is True
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        if not child.stdin.closed:
            child.stdin.close()
        child.stdout.close()


@pytest.mark.parametrize("fault", ["symlink", "hardlink", "public", "fifo"])
def test_unsafe_lock_is_not_admitted(private, fault):
    path = private / ".mesh.rollout.lock"
    if fault == "symlink":
        path.symlink_to(private / "missing")
    elif fault == "hardlink":
        target = private / "other"
        target.touch(mode=0o600)
        os.link(target, path)
    elif fault == "public":
        path.touch(mode=0o644)
        path.chmod(0o644)
    else:
        os.mkfifo(path, 0o600)
    with pytest.raises(OSError):
        with reserve(private, "mesh"):
            pytest.fail("unsafe lock admitted")


def test_unsafe_directory_or_service_name_refuses(private):
    alias = private.parent / "alias"
    alias.symlink_to(private, target_is_directory=True)
    with pytest.raises(PermissionError), reserve(alias, "mesh"):
        pytest.fail("alias admitted")
    with pytest.raises(ValueError), reserve(private, "../mesh"):
        pytest.fail("invalid service admitted")
    private.chmod(0o755)
    with pytest.raises(PermissionError), reserve(private, "mesh"):
        pytest.fail("public directory admitted")


@pytest.mark.parametrize("flag", ["O_NOFOLLOW", "O_DIRECTORY"])
def test_missing_open_flag_refuses_before_touching_the_directory(private, monkeypatch, flag):
    monkeypatch.delattr(os, flag)
    monkeypatch.setattr(Path, "lstat", lambda self: pytest.fail("directory inspected"))
    with pytest.raises(OSError, match="fence unavailable"), reserve(private, "mesh"):
        pytest.fail("unsupported platform admitted")


@pytest.mark.parametrize("when", ["first_open", "lock_open"])
def test_directory_replacement_cannot_redirect_lock_creation(private, monkeypatch, when):
    original_open = os.open
    moved = private.with_name("moved")
    name = ".mesh.rollout.lock"
    replaced = False

    def swap_on_open(path, flags, mode=0o777, *, dir_fd=None):
        nonlocal replaced
        if not replaced and (when == "first_open" or Path(path).name == name):
            replaced = True
            private.rename(moved)
            private.mkdir(mode=0o700)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", swap_on_open)
    with pytest.raises(OSError), reserve(private, "mesh"):
        pytest.fail("replacement directory admitted")
    assert replaced
    assert not (private / name).exists(), "lock creation escaped the verified directory"
