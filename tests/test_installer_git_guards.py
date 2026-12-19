"""Mutation-audit guards for setup/installer_git.py (official Git fallback).

Guard only: no behaviour change. Subprocess is faked; no network or real Git.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import installer_git as ig
import managed_fetch as mf

TIP = "a" * 40
OLD = "b" * 40


class FakeGit:
    """Scriptable replacement for subprocess.run recording every call."""

    def __init__(self, *, ancestor_after=None, tip=TIP, stamp=b"1893456000", rc=None, on_archive=None):
        self.calls, self.kwargs = [], []
        self.ancestor_after, self.tip, self.stamp = ancestor_after, tip, stamp
        self.rc = rc or {}
        self.on_archive = on_archive

    def fetches(self):
        return [c for c in self.calls if "fetch" in c]

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        self.kwargs.append(kwargs)
        for word, code in self.rc.items():
            if word in cmd:
                return SimpleNamespace(returncode=code, stdout=b"")
        if "rev-parse" in cmd:
            return SimpleNamespace(returncode=0, stdout=self.tip.encode())
        if "merge-base" in cmd:
            n = len(self.fetches())
            ok = self.ancestor_after is not None and n >= self.ancestor_after
            return SimpleNamespace(returncode=0 if ok else 1, stdout=b"")
        if "show" in cmd:
            return SimpleNamespace(returncode=0, stdout=self.stamp)
        if "archive" in cmd:
            path = next(a.split("=", 1)[1] for a in cmd if a.startswith("--output="))
            with tarfile.open(path, "w:gz") as tar:
                body = b"MAJOR = 2"
                info = tarfile.TarInfo(f"smoothcast-{TIP}/src/version.py")
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
            if self.on_archive:
                self.on_archive(path)
        return SimpleNamespace(returncode=0, stdout=b"")


def _mk(monkeypatch):
    monkeypatch.setattr(ig.shutil, "which", lambda _: "/fake/git")

    def install(fake):
        monkeypatch.setattr(ig.subprocess, "run", fake)
        return fake

    return install


def _acquire(tmp_path, previous=OLD, **kw):
    return ig.acquire(tmp_path, previous, report=lambda _m: None, **kw)


def test_git_environment_drops_git_and_askpass_variables_case_insensitively(monkeypatch):
    for key in ("git_ssl_no_verify", "GIT_DIR", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "CURL_SSL_BACKEND",
                "ssh_askpass", "curl_ssl_backend"):
        monkeypatch.setenv(key, "x")
    monkeypatch.setenv("KEEP_ME", "yes")
    env = ig._environment()
    lowered = {k.upper() for k in env}
    assert "GIT_SSL_NO_VERIFY" not in lowered and "GIT_DIR" not in env
    for key in ("SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "CURL_SSL_BACKEND", "ssh_askpass", "curl_ssl_backend"):
        assert key not in env
    assert env["KEEP_ME"] == "yes"


def test_git_environment_pins_the_safe_settings():
    env = ig._environment()
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ALLOW_PROTOCOL"] == "https"
    assert env["GIT_PROTOCOL_FROM_USER"] == "0"


def test_a_missing_git_executable_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(ig.shutil, "which", lambda _: None)
    with pytest.raises(mf.FetchError, match="Git is not installed"):
        _acquire(tmp_path)


def test_a_non_sha_installed_revision_is_refused_before_any_git_runs(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit())
    with pytest.raises(mf.FetchError, match="not an exact SHA"):
        _acquire(tmp_path, "main")
    assert fake.calls == []


def test_every_command_runs_hardened_unattended_and_bounded(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit(ancestor_after=1))
    _acquire(tmp_path)
    for cmd, kwargs in zip(fake.calls, fake.kwargs):
        assert cmd[0] == "/fake/git"
        assert "credential.helper=" in cmd and "fetch.fsckObjects=true" in cmd
        assert any(a.startswith("core.hooksPath=") and a.endswith("no-hooks") for a in cmd)
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["stdout"] == subprocess.PIPE
        assert kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["check"] is False
        assert 0 < kwargs["timeout"] <= ig.BUDGET_S


def test_the_object_store_is_a_bare_templateless_private_repository(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit(ancestor_after=1))
    _acquire(tmp_path)
    init = fake.calls[0]
    assert "init" in init and "--bare" in init and "--template=" in init
    assert init[-1].endswith("objects.git")

    first = fake.fetches()[0]
    for flag in ("--no-tags", "--no-recurse-submodules", "--depth=1"):
        assert flag in first


def test_a_failed_git_step_names_the_operation_and_exit_code(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    git(FakeGit(rc={"fetch": 7}))
    with pytest.raises(mf.FetchError, match=r"official Git fetch failed \(exit 7\)"):
        _acquire(tmp_path)


def test_a_failed_init_names_init(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    git(FakeGit(rc={"init": 3}))
    with pytest.raises(mf.FetchError, match=r"official Git init failed \(exit 3\)"):
        _acquire(tmp_path)


def test_a_malformed_official_tip_is_refused(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    git(FakeGit(tip="not-a-sha"))
    with pytest.raises(mf.FetchError, match="invalid official commit SHA"):
        _acquire(tmp_path)


def test_no_ancestry_work_is_done_without_a_previous_revision(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit())
    _acquire(tmp_path, None)
    assert not any("merge-base" in c for c in fake.calls)
    assert len(fake.fetches()) == 1


def test_no_ancestry_work_is_done_when_already_on_the_tip(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit())
    _acquire(tmp_path, TIP)
    assert not any("merge-base" in c for c in fake.calls)


def test_the_history_is_deepened_in_steps_and_stops_once_the_ancestor_is_proven(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit(ancestor_after=3))
    _acquire(tmp_path)
    deepen = fake.fetches()[1:]
    assert [next(a for a in c if a.startswith("--depth=")) for c in deepen] == [
        "--depth=64", "--depth=256"]
    assert all("--filter=blob:none" in c and c[-1] == TIP for c in deepen)


def test_an_unproven_ancestor_deepens_through_every_depth_then_refuses(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit())
    with pytest.raises(mf.FetchError, match="not a proven ancestor"):
        _acquire(tmp_path)
    depths = [next(a for a in c if a.startswith("--depth=")) for c in fake.fetches()[1:]]
    assert depths == [f"--depth={d}" for d in ig.DEPTHS]


def test_the_marker_records_the_tip_and_its_utc_commit_time(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        git(FakeGit(ancestor_after=1))
        stage, tip = _acquire(tmp_path)
    finally:
        monkeypatch.undo()
        time.tzset()
    assert tip == TIP and stage == tmp_path / TIP[:12]
    assert (stage / mf.MARKER).read_bytes() == f"{TIP}\n2030-01-01 000000\n".encode("ascii")


def test_an_invalid_commit_timestamp_is_refused(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    git(FakeGit(ancestor_after=1, stamp=b"yesterday"))
    with pytest.raises(mf.FetchError, match="timestamp is invalid"):
        _acquire(tmp_path)


def test_the_archive_is_a_prefixed_tar_of_the_pinned_commit(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit(ancestor_after=1))
    _acquire(tmp_path)
    cmd = next(c for c in fake.calls if "archive" in c)
    assert "--format=tar.gz" in cmd and f"--prefix=smoothcast-{TIP}/" in cmd and cmd[-1] == TIP


def test_an_oversized_archive_is_refused_but_the_exact_limit_is_allowed(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    sizes = []
    git(FakeGit(ancestor_after=1, on_archive=lambda p: sizes.append(os.stat(p).st_size)))
    _acquire(tmp_path / "probe")
    monkeypatch.setattr(mf, "MAX_BYTES", sizes[0])
    _acquire(tmp_path / "exact")
    monkeypatch.setattr(mf, "MAX_BYTES", sizes[0] - 1)
    with pytest.raises(mf.FetchError, match="exceeds the size limit"):
        _acquire(tmp_path / "over")


def test_an_existing_stage_is_verified_and_reused_without_an_archive(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit(ancestor_after=1))
    (tmp_path / TIP[:12]).mkdir()
    seen = []
    monkeypatch.setattr(mf, "verify_stage", lambda path, tip: seen.append((path, tip)))
    stage, tip = _acquire(tmp_path)
    assert (stage, tip) == (tmp_path / TIP[:12], TIP)
    assert seen == [(tmp_path / TIP[:12], TIP)]
    assert not any("archive" in c for c in fake.calls)


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX symlink")
def test_a_dangling_stage_symlink_is_not_treated_as_absent(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit(ancestor_after=1))
    (tmp_path / TIP[:12]).symlink_to(tmp_path / "missing")
    seen = []
    monkeypatch.setattr(mf, "verify_stage", lambda path, tip: seen.append(path))
    _acquire(tmp_path)
    assert seen == [tmp_path / TIP[:12]]
    assert not any("archive" in c for c in fake.calls)


def test_a_stage_that_appears_during_archiving_is_verified_not_overwritten(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    final = tmp_path / TIP[:12]

    def appear(_path):
        final.mkdir()
        (final / "winner.txt").write_text("other process")

    git(FakeGit(ancestor_after=1, on_archive=appear))
    seen = []
    monkeypatch.setattr(mf, "verify_stage", lambda path, tip: seen.append((path, tip)))
    _acquire(tmp_path)
    assert (final / "winner.txt").read_text() == "other process"
    assert seen == [(final, TIP), (final, TIP)]


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX symlink")
def test_a_dangling_stage_symlink_that_appears_during_archiving_is_never_replaced(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    final = tmp_path / TIP[:12]
    git(FakeGit(ancestor_after=1, on_archive=lambda _p: final.symlink_to(tmp_path / "missing")))
    seen = []
    monkeypatch.setattr(mf, "verify_stage", lambda path, tip: seen.append(path))
    _acquire(tmp_path)
    assert final.is_symlink()
    assert len(seen) == 2


def test_the_unpacked_tree_is_published_and_verified_once(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    git(FakeGit(ancestor_after=1))
    seen = []
    monkeypatch.setattr(mf, "verify_stage", lambda path, tip: seen.append((path, tip)))
    stage, _tip = _acquire(tmp_path)
    assert seen == [(stage, TIP)]
    _f = (stage / "src" / "version.py")
    _got = _f.read_text()
    assert _got == "MAJOR = 2"


def test_the_archive_is_unpacked_with_the_commit_prefix_stripped(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    import managed_archive

    git(FakeGit(ancestor_after=1))
    real = managed_archive.unpack_archive
    captured = {}

    def spy(archive, tree, **kwargs):
        captured.update(kwargs)
        return real(archive, tree, **kwargs)

    monkeypatch.setattr(managed_archive, "unpack_archive", spy)
    _acquire(tmp_path)
    assert captured == {"strip_prefix": f"smoothcast-{TIP}"}


def test_an_unsafe_archive_surfaces_as_a_fetch_error(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    import managed_archive
    import managed_generations

    git(FakeGit(ancestor_after=1))

    def boom(*_a, **_k):
        raise managed_generations.StageError("unsafe member")

    monkeypatch.setattr(managed_archive, "unpack_archive", boom)
    with pytest.raises(mf.FetchError, match=r"Git source staging failed \(StageError\)"):
        _acquire(tmp_path)


def test_a_filesystem_failure_surfaces_as_a_fetch_error(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    git(FakeGit(ancestor_after=1))
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    with pytest.raises(mf.FetchError, match=r"Git source staging failed \("):
        ig.acquire(blocker / "stage", OLD, report=lambda _m: None)


def test_an_exhausted_budget_stops_before_running_git(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    fake = git(FakeGit())
    with pytest.raises(mf.FetchError, match="deadline exceeded"):
        _acquire(tmp_path, budget_s=0.0)
    assert fake.calls == []


def test_a_timed_out_git_step_reports_the_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(ig.shutil, "which", lambda _: "/fake/git")

    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(ig.subprocess, "run", hang)
    with pytest.raises(mf.FetchError, match="deadline exceeded"):
        _acquire(tmp_path)


def test_a_git_that_cannot_execute_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(ig.shutil, "which", lambda _: "/fake/git")

    def broken(cmd, **kwargs):
        raise PermissionError("no exec")

    monkeypatch.setattr(ig.subprocess, "run", broken)
    with pytest.raises(mf.FetchError, match="could not execute Git"):
        _acquire(tmp_path)


def test_progress_is_reported_for_each_stage(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    git(FakeGit(ancestor_after=1))
    lines = []
    ig.acquire(tmp_path, OLD, report=lines.append)
    text = "\n".join(lines)
    for fragment in ("Fetching the official develop ref", f"Official develop selected: {TIP[:12]}",
                     f"Verifying installed revision {OLD[:12]}", "Creating and validating the pinned source archive"):
        assert fragment in text


def test_no_scratch_directory_survives_a_failure(tmp_path, monkeypatch):
    git = _mk(monkeypatch)
    git(FakeGit(rc={"fetch": 1}))
    with pytest.raises(mf.FetchError):
        _acquire(tmp_path)
    assert not any(p.name.startswith(".git-install-") for p in tmp_path.iterdir())
