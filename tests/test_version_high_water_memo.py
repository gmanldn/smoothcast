"""Published-version high-water scan cost (#5551). Local git only, no network.

The coordinator re-parsed every historical version file on every pass. These
cases pin that a blob is parsed once per process, and that the scan still fails
closed exactly as before.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import check_version_history as vh


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "t")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "t@example.invalid")
    _git(tmp_path, "init", "-q", "-b", "develop")
    (tmp_path / "src").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(vh, "_blob_versions", {})
    parses = []
    real = vh.parse_version
    monkeypatch.setattr(vh, "parse_version", lambda source: parses.append(source) or real(source))

    def publish(patch, text=None):
        (tmp_path / vh.VERSION_FILE).write_text(text or f"MAJOR = 1\nMINOR = 2\nPATCH = {patch}\n", encoding="utf-8")
        _git(tmp_path, "add", vh.VERSION_FILE)
        _git(tmp_path, "commit", "-q", "-m", f"v{patch}")
        return _git(tmp_path, "rev-parse", "HEAD")

    return publish, parses


def test_each_historical_version_blob_is_parsed_once_per_process(repo):
    publish, parses = repo
    for patch in (5, 9, 7):          # the peak is not the tip
        base = publish(patch)
    assert vh.first_parent_peak(base) == (1, 2, 9)
    first = len(parses)
    assert first == 4                # three history blobs and the base itself
    assert vh.first_parent_peak(base) == (1, 2, 9)
    assert vh.recovery_version(base) == (1, 2, 10)
    # Both public entry points read the base only once per call.
    assert len(parses) == first + 2
    newer = publish(8)
    assert vh.first_parent_peak(newer) == (1, 2, 9)
    assert len(parses) == first + 2 + 2, "one new blob, plus the new base"


def test_a_malformed_historical_version_is_refused_on_every_call_and_never_remembered(repo):
    publish, _parses = repo
    publish(5)
    publish(6, text="invalid version source!")
    base = publish(7)
    for _ in range(2):
        with pytest.raises(vh.VersionHistoryError):
            vh.first_parent_peak(base)
    assert vh._blob_versions == {}, "a refused scan teaches nothing"


def test_object_existence_is_still_checked_against_the_repository_each_call(repo, monkeypatch):
    publish, _parses = repo
    publish(5)
    base = publish(6)
    assert vh.first_parent_peak(base) == (1, 2, 6)
    real = subprocess.run

    def missing(cmd, *args, **kwargs):
        result = real(cmd, *args, **kwargs)
        if cmd[:2] == ["git", "cat-file"] and any(str(c).startswith("--batch-check") for c in cmd):
            result.stdout = b"\n".join(line.split(b" ")[0] + b" commit" for line in result.stdout.splitlines()) + b"\n"
        return result

    monkeypatch.setattr(vh.subprocess, "run", missing)
    with pytest.raises(vh.VersionHistoryError, match="invalid published version object"):
        vh.first_parent_peak(base)


def test_the_memo_is_bounded(repo, monkeypatch):
    publish, _parses = repo
    publish(5)
    base = publish(6)
    monkeypatch.setattr(vh, "_BLOB_VERSION_LIMIT", 1)
    assert vh.first_parent_peak(base) == (1, 2, 6)
    assert len(vh._blob_versions) == 2          # cleared, then refilled by this scan
    newer = publish(7)
    assert vh.first_parent_peak(newer) == (1, 2, 7)
    assert len(vh._blob_versions) == 1, "overflow drops the old entries instead of growing"


def test_recovery_revalidates_base_on_every_call(repo, monkeypatch):
    publish, _parses = repo
    publish(9)
    base = publish(7)
    reads = []
    real = vh.revision_version

    def read(revision):
        reads.append(revision)
        return real(revision)

    monkeypatch.setattr(vh, "revision_version", read)
    assert vh.recovery_version(base) == (1, 2, 10)
    assert vh.recovery_version(base) == (1, 2, 10)
    assert reads == [base, base]
