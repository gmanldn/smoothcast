"""Trusted candidate acquisition (#580): offline Git fixtures, no network."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import managed_source
import update_control
import version

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def run(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args],
                          check=True, capture_output=True, text=True, env=ENV)


@pytest.fixture
def origin(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    run(work, "init", "-q", "-b", "develop")
    (work / "src").mkdir()
    (work / "src" / "version.py").write_bytes(b"PATCH = 1\n")  # LF on every OS
    (work / "src" / "a.py").write_bytes(b"x = 1\n")
    run(work, "add", "-A")
    run(work, "commit", "-qm", "one")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "develop", str(bare)],
                   check=True, capture_output=True, text=True, env=ENV)
    run(work, "push", "-q", str(bare), "develop:refs/heads/develop")
    return bare


@pytest.fixture
def checkout(tmp_path, origin):
    repo = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)],
                   check=True, capture_output=True, text=True, env=ENV)
    return repo


def test_pin_channel_commit_returns_the_exact_pushed_sha(checkout):
    sha = run(checkout, "rev-parse", "refs/remotes/origin/develop").stdout.strip()
    assert managed_source.pin_channel_commit(checkout, "develop") == sha


def test_unknown_channel_is_refused(checkout):
    with pytest.raises(managed_source.SourceError):
        managed_source.pin_channel_commit(checkout, "feature")


def test_candidate_manifest_matches_the_exported_tree(checkout):
    sha = managed_source.pin_channel_commit(checkout, "develop")
    manifest = managed_source.candidate_manifest(checkout, sha, verify=lambda *a: True)
    assert set(manifest) == {"src/a.py", "src/version.py"}
    assert manifest["src/version.py"]["size"] == len("PATCH = 1\n")


def test_unsigned_candidate_is_never_staged(tmp_path, checkout):
    with pytest.raises(managed_source.SourceError):
        managed_source.stage_trusted_candidate(tmp_path / "inst", checkout, channel="develop")


def test_staged_candidate_is_checksum_verified_and_never_activated(tmp_path, checkout):
    sha = managed_source.pin_channel_commit(checkout, "develop")
    root = tmp_path / "inst"
    staged = managed_source.stage_trusted_candidate(root, checkout, channel="develop",
                                                    verify=lambda *a: True)
    assert staged == root / "releases" / sha
    staged_version = staged / "src" / "version.py"
    assert staged_version.read_text(encoding="utf-8") == "PATCH = 1\n"
    assert not (root / "current").exists() and not (root / "previous").exists()


def test_malformed_commit_is_refused(checkout):
    with pytest.raises(managed_source.SourceError):
        managed_source.candidate_manifest(checkout, "not-a-sha", verify=lambda *a: True)
    assert managed_source.signed_provenance(checkout, "not-a-sha") is False


@pytest.mark.skipif(shutil.which("gpg") is None or sys.platform == "win32",
                    reason="needs a native POSIX gpg (Windows gpg is MSYS-pathed)")
def test_signed_commit_passes_the_keyring_trust_policy(request, checkout, monkeypatch):
    # gpg-agent binds a Unix socket inside GNUPGHOME; macOS temp paths exceed the
    # ~104-byte socket path limit, so keep this home short.
    home = Path(tempfile.mkdtemp(prefix="sc-gpg-", dir="/tmp" if Path("/tmp").is_dir() else None))
    request.addfinalizer(lambda: shutil.rmtree(home, ignore_errors=True))
    monkeypatch.setenv("GNUPGHOME", str(home))
    env = {**ENV, "GNUPGHOME": str(home)}
    made = subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-generate-key",
                           "SmoothCast Test <t@t>", "ed25519", "sign", "0"],
                          capture_output=True, text=True, env=env)
    assert made.returncode == 0, made.stderr
    (checkout / "src" / "a.py").write_text("x = 2\n", encoding="utf-8")
    run(checkout, "add", "-A")
    subprocess.run(["git", "-C", str(checkout), "commit", "-qS", "-m", "signed"],
                   check=True, capture_output=True, text=True, env=env)
    sha = run(checkout, "rev-parse", "HEAD").stdout.strip()
    assert managed_source.signed_provenance(checkout, sha) is True


def test_failed_stage_leaves_an_existing_generation_untouched(tmp_path, checkout):
    root = tmp_path / "inst"
    first = managed_source.stage_trusted_candidate(root, checkout, channel="develop",
                                                   verify=lambda *a: True)
    with pytest.raises(managed_source.SourceError):
        managed_source.stage_trusted_candidate(root, tmp_path / "missing", channel="develop",
                                               verify=lambda *a: True)
    assert first.is_dir() and (first / "src" / "version.py").is_file()
    assert not (root / "current").exists() and not (root / "previous").exists()


def test_free_space_check_needs_two_generations(tmp_path, monkeypatch):
    entries = {"a": {"size": 100}, "b": {"size": 50}}
    monkeypatch.setattr(shutil, "disk_usage", lambda p: type("U", (), {"free": 299})())
    with pytest.raises(managed_source.SourceError):
        managed_source.require_free_space(tmp_path / "new", entries)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: type("U", (), {"free": 300})())
    managed_source.require_free_space(tmp_path / "new", entries)


def test_commit_display_date_matches_the_commit_in_its_own_timezone(checkout):
    sha = managed_source.pin_channel_commit(checkout, "develop")
    value = managed_source.commit_display_date(checkout, sha)
    assert value is not None and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{6}", value)
    assert managed_source.commit_display_date(checkout, "0" * 40) is None


def test_staged_candidate_marker_carries_the_commit_time(tmp_path, checkout):
    sha = managed_source.pin_channel_commit(checkout, "develop")
    staged = managed_source.stage_trusted_candidate(tmp_path / "inst", checkout, channel="develop",
                                                    verify=lambda *a: True)
    lines = (staged / "src" / ".smoothcast-build").read_text().splitlines()
    assert lines == [sha, managed_source.commit_display_date(checkout, sha)]


@pytest.mark.parametrize(("value", "expected"), [
    ("2026-11-09T23:30:00-05:00", "2026-11-10 043000"),
    ("2026-11-28T07:06:00Z", "2026-11-28 070600"),
    ("2026-11-28T00:00:00+05:30", "2026-11-27 183000"),
    (None, None),
    ("", None),
    ("2026-02-30T12:30:00Z", None),
    ("2026-11-28T24:00:00Z", None),
    ("2026-11-28T07:60:00Z", None),
    ("2026-11-28T07:26:00+01:60", None),
    ("9999-12-31T23:59:59-00:01", None),
    ("2026-11-28", None),
])
def test_commit_display_date_requires_complete_valid_provenance(
    tmp_path, monkeypatch, value, expected
):
    monkeypatch.setattr(managed_source, "_git_timed", lambda *args: value)
    assert managed_source.commit_display_date(tmp_path, "a" * 40) == expected

def test_git_timeout_is_tolerated_by_normal_metadata_probes(tmp_path, monkeypatch):
    def git(args, *, timeout, **_kwargs):
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(managed_source.subprocess, "run", git)
    assert managed_source.signed_provenance(tmp_path, "a" * 40) is False


def test_trusted_stage_refuses_missing_identity_before_export(tmp_path, checkout, monkeypatch):
    root = tmp_path / "installed"
    first = managed_source.stage_trusted_candidate(root, checkout, channel="develop",
                                                   verify=lambda *a: True)
    marker = first / "src" / ".smoothcast-build"
    original = marker.read_bytes()
    monkeypatch.setattr(managed_source, "commit_display_date", lambda *a: None)

    def unexpected_export(*args):
        pytest.fail("must not export a candidate without a verified date")

    monkeypatch.setattr(managed_source, "export_manifest", unexpected_export)
    with pytest.raises(managed_source.SourceError, match="committer date and time"):
        managed_source.stage_trusted_candidate(root, checkout, channel="develop",
                                               verify=lambda *a: True)
    assert marker.read_bytes() == original
    assert list((root / "releases").iterdir()) == [first]
    assert not (root / "current").exists()


def test_managed_source_git_ignores_inherited_repository_overrides(
        tmp_path, checkout, monkeypatch):
    expected = run(checkout, "rev-parse", "HEAD").stdout.strip()
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    run(foreign, "init", "-q", "-b", "develop")
    (foreign / "foreign.txt").write_text("wrong repository")
    run(foreign, "add", "-A")
    run(foreign, "commit", "-qm", "foreign")
    foreign_sha = run(foreign, "rev-parse", "HEAD").stdout.strip()
    assert foreign_sha != expected
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(foreign))
    monkeypatch.setenv("GIT_INDEX_FILE", str(foreign / ".git" / "index"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(foreign / ".git" / "objects"))
    assert managed_source.pin_channel_commit(checkout, "develop") == expected
    assert managed_source.commit_display_date(checkout, expected) is not None
    manifest = managed_source.candidate_manifest(
        checkout, expected, verify=lambda *args: True)
    assert set(manifest) == {"src/a.py", "src/version.py"}


def test_git_environment_disables_interactive_prompts(monkeypatch):
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.worktree")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "/foreign")
    env = managed_source._git_env()
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ASKPASS"] == "true"
    assert "GIT_CONFIG_COUNT" not in env
    assert "GIT_CONFIG_KEY_0" not in env
    assert "GIT_CONFIG_VALUE_0" not in env



def _timeout_then(monkeypatch, outcomes):
    seen = []

    def fake(repo, args, timeout):
        seen.append(timeout)
        out = outcomes.pop(0)
        if out == "timeout":
            raise managed_source.GitTimeout("slow")
        return out
    monkeypatch.setattr(managed_source, "_git_timed", fake)
    return seen


def test_commit_date_retries_timeouts_with_longer_budgets(monkeypatch, tmp_path):
    seen = _timeout_then(monkeypatch, ["timeout", "timeout", "2026-01-02T03:04:05Z"])
    assert managed_source.commit_display_date(tmp_path, "a" * 40) == "2026-01-02 030405"
    assert seen == [30, 90, 180]


def test_commit_date_persistent_timeout_is_busy_not_provenance(monkeypatch, tmp_path):
    _timeout_then(monkeypatch, ["timeout"] * 3)
    with pytest.raises(managed_source.SourceBusy):
        managed_source.commit_display_date(tmp_path, "a" * 40)


def test_commit_date_malformed_value_is_still_refused(monkeypatch, tmp_path):
    _timeout_then(monkeypatch, ["yesterday"])
    assert managed_source.commit_display_date(tmp_path, "a" * 40) is None


def test_prepare_generation_surfaces_busy_text(monkeypatch, tmp_path):
    import auto_update

    def busy(*a, **k):
        raise managed_source.SourceBusy("machine busy: retry later")
    monkeypatch.setattr(managed_source, "commit_display_date", busy)
    logs = []
    assert auto_update.prepare_generation(tmp_path, tmp_path, "a" * 40, log=logs.append) is False
    assert "machine busy" in logs[0] and "could not be verified" not in logs[0]


@pytest.mark.parametrize("path", ["provenance", "probe", "verified-update"])
def test_tag_fetches_prune_deleted_remote_branches(tmp_path, origin, checkout, path):
    before = run(checkout, "rev-parse", "HEAD").stdout.strip()
    run(checkout, "checkout", "-q", "-b", "main")  # the updater only probes release branches
    run(origin, "branch", "main", "develop")
    run(origin, "branch", "gone", "develop")
    run(checkout, "fetch", "-q", "origin")
    run(origin, "branch", "-q", "-D", "gone")
    if path == "provenance":
        assert not managed_source.signed_provenance(checkout, before)  # unsigned
    elif path == "probe":
        work = tmp_path / "work"
        (work / "src" / "version.py").write_text(
            f"MAJOR = {version.MAJOR}\nMINOR = {version.MINOR}\nPATCH = {version.PATCH + 1}\n",
            encoding="utf-8")
        run(work, "commit", "-qam", "two")
        run(work, "push", "-q", str(origin), "develop")
        assert update_control.find_candidate(checkout, enabled=True, channel="develop")
    else:
        assert update_control.refresh_checkout(checkout, enabled=True, verify=True) is None
    refs = run(checkout, "for-each-ref", "--format=%(refname)", "refs/remotes/origin").stdout.split()
    assert "refs/remotes/origin/gone" not in refs
    assert "refs/remotes/origin/develop" in refs
