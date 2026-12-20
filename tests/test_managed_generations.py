"""Offline source generation staging never mutates a running installation."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Barrier

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import managed_generations as mg

COMMIT = "a" * 40


def sample(tmp_path):
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    data = b"import sys\nprint('v1')\n"
    (source / "src" / "entry.py").write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    root = tmp_path / "installed"
    root.mkdir(mode=0o700)
    (root / "current").write_text("old-verified-generation")
    (root / "previous").write_text("previous-verified-generation")
    return source, root, {"src/entry.py": {"size": len(data), "sha256": digest}}


def test_stages_immutable_generation_without_touching_active_install(tmp_path):
    source, root, files = sample(tmp_path)
    released = mg.stage_local_snapshot(root, source, COMMIT, files)
    assert released == root / "releases" / COMMIT
    assert (released / "src/entry.py").read_bytes() == (
        source / "src/entry.py"
    ).read_bytes()
    marker = (COMMIT + "\n").encode()
    saved = json.loads((released / "stage-manifest.json").read_text())
    assert saved == {"commit": COMMIT, "files": {
        **files,
        "src/.smoothcast-build": {"size": len(marker),
                                  "sha256": hashlib.sha256(marker).hexdigest()}}}
    assert (released / "src" / ".smoothcast-build").read_bytes() == marker
    assert (root / "current").read_text() == "old-verified-generation"
    assert (root / "previous").read_text() == "previous-verified-generation"
    assert not list((root / "releases").glob(".staging-*"))
    with pytest.raises(mg.StageError, match="already exists"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert (root / "current").read_text() == "old-verified-generation"


@pytest.mark.parametrize(("limit", "message"), [
    ("MAX_MANIFEST_BYTES", "manifest exceeds"),
    ("MAX_FILES", "oversized generation manifest"),
    ("MAX_TOTAL_BYTES", "staging byte budget"),
])
def test_checks_complete_manifest_before_publication(tmp_path, monkeypatch, limit, message):
    source, root, files = sample(tmp_path)
    source_bytes = files["src/entry.py"]["size"]
    monkeypatch.setattr(mg, limit, source_bytes if limit == "MAX_TOTAL_BYTES" else 1)
    with pytest.raises(mg.StageError, match=message):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert not (root / "releases").exists()
    assert (root / "current").read_text() == "old-verified-generation"


def test_concurrent_staging_of_same_commit_publishes_only_one_generation(
        tmp_path, monkeypatch):
    source, root, files = sample(tmp_path)
    barrier = Barrier(2)
    copy_one = mg._copy_one

    def synchronized_copy(*args):
        copy_one(*args)
        barrier.wait(timeout=5)

    monkeypatch.setattr(mg, "_copy_one", synchronized_copy)

    def stage():
        try:
            return mg.stage_local_snapshot(root, source, COMMIT, files)
        except Exception as exc:  # one racing publisher must fail closed
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _index: stage(), range(2)))

    published = [outcome for outcome in outcomes if isinstance(outcome, Path)]
    rejected = [outcome for outcome in outcomes if isinstance(outcome, Exception)]
    assert published == [root / "releases" / COMMIT]
    assert len(rejected) == 1
    assert (published[0] / "src" / "entry.py").read_bytes() == (
        source / "src" / "entry.py"
    ).read_bytes()
    assert (root / "current").read_text() == "old-verified-generation"
    assert (root / "previous").read_text() == "previous-verified-generation"
    assert list((root / "releases").iterdir()) == [published[0]]


@pytest.mark.parametrize("separator", [b"\n", b"\r\n"])
def test_archive_build_marker_line_endings_canonicalised(tmp_path, separator):
    source, root, files = sample(tmp_path)
    date = "2026-12-03 090000"
    canonical = f"{COMMIT}\n{date}\n".encode("ascii")
    supplied = canonical.replace(b"\n", separator)
    (source / "src" / ".smoothcast-build").write_bytes(supplied)
    files = {**files, "src/.smoothcast-build": {
        "size": len(supplied), "sha256": hashlib.sha256(supplied).hexdigest()}}
    released = mg.stage_local_snapshot(root, source, COMMIT, files, commit_date=date)
    assert (released / "src" / ".smoothcast-build").read_bytes() == canonical
    manifest = json.loads((released / "stage-manifest.json").read_text())
    assert manifest["files"]["src/.smoothcast-build"] == {
        "size": len(canonical), "sha256": hashlib.sha256(canonical).hexdigest()}


def test_rejects_candidate_supplied_build_marker(tmp_path):
    source, root, files = sample(tmp_path)
    data = b"forged\n"
    (source / "src" / ".smoothcast-build").write_bytes(data)
    files = {**files, "src/.smoothcast-build": {
        "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}}
    with pytest.raises(mg.StageError, match="reserved build marker"):
        mg.stage_local_snapshot(root, source, COMMIT, files)


@pytest.mark.parametrize("name", [
    "../escape", "/absolute", "src/../escape", "src//bad", "src/./bad",
    "C:/windows", "src\\bad", "stage-manifest.json/../overwrite",
])
def test_rejects_unsafe_manifest_paths_before_creating_release(tmp_path, name):
    source, root, files = sample(tmp_path)
    files[name] = next(iter(files.values()))
    with pytest.raises(mg.StageError):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert not (root / "releases" / COMMIT).exists()
    assert (root / "current").read_text() == "old-verified-generation"


def test_rejects_non_nfc_unicode_from_direct_manifest_before_staging(tmp_path):
    source, root, files = sample(tmp_path)
    files["src/cafe\u0301.py"] = next(iter(files.values()))

    with pytest.raises(mg.StageError, match="not NFC-normalised"):
        mg.stage_local_snapshot(root, source, COMMIT, files)

    assert (root / "current").read_text() == "old-verified-generation"
    assert (root / "previous").read_text() == "previous-verified-generation"
    assert not (root / "releases").exists()


def test_rejects_case_collisions_and_invalid_digest(tmp_path):
    source, root, files = sample(tmp_path)
    files["SRC/ENTRY.py"] = next(iter(files.values()))
    with pytest.raises(mg.StageError, match="case-colliding"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    files.pop("SRC/ENTRY.py")
    files["src/entry.py"]["sha256"] = "0" * 64
    with pytest.raises(mg.StageError, match="SHA-256"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert not list((root / "releases").glob(".staging-*"))
    assert (root / "current").read_text() == "old-verified-generation"


def test_staging_refuses_symlink_without_copying_private_target(tmp_path):
    if not hasattr(os, "symlink"):
        pytest.skip("symlinks are unavailable")
    source, root, files = sample(tmp_path)
    victim = tmp_path / "private"
    victim.write_text("secret")
    (source / "src/entry.py").unlink()
    try:
        (source / "src/entry.py").symlink_to(victim)
    except OSError:
        pytest.skip("symlink creation is not permitted on this runner")
    with pytest.raises(mg.StageError, match="symbolic-link"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert victim.read_text() == "secret"
    assert not (root / "releases" / COMMIT).exists()


def test_staging_refuses_hard_link_without_copying_private_target(tmp_path):
    source, root, files = sample(tmp_path)
    victim = tmp_path / "private"
    victim.write_text("private content")
    target = source / "src/entry.py"
    target.unlink()
    try:
        os.link(victim, target)
    except (OSError, NotImplementedError):
        pytest.skip("hard-link creation is unavailable")

    with pytest.raises(mg.StageError, match="hard link|ordinary private file"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert victim.read_text() == "private content"
    assert not (root / "releases" / COMMIT).exists()
    assert not list((root / "releases").glob(".staging-*"))


def test_windows_reparse_component_guard_is_exercised_off_windows(tmp_path, monkeypatch):
    from types import SimpleNamespace

    source = tmp_path / "source" / "src" / "entry.py"
    source.parent.mkdir(parents=True)
    source.write_text("private content")
    reparse_directory = source.parent
    monkeypatch.setattr(mg, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(type(source), "is_symlink", lambda _path: False)

    def fake_lstat(path):
        if path == reparse_directory:
            return SimpleNamespace(st_file_attributes=0x400)
        return SimpleNamespace(st_file_attributes=0)

    monkeypatch.setattr(type(source), "lstat", fake_lstat)
    with pytest.raises(mg.StageError, match="symbolic-link component"):
        mg._copy_one(source, tmp_path / "out" / "entry.py",
                     len(b"private content"), hashlib.sha256(b"private content").hexdigest())


@pytest.mark.skipif(os.name != "nt", reason="Windows junction regression")
def test_staging_refuses_windows_reparse_directory(tmp_path):
    source, root, files = sample(tmp_path)
    source_dir = source / "src"
    shutil.rmtree(source_dir)
    private = tmp_path / "private-source"
    private.mkdir()
    victim = private / "entry.py"
    victim.write_text("private content")
    result = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(source_dir), str(private)],
        check=False, capture_output=True, text=True,
    )
    if result.returncode:
        pytest.skip("Windows junction creation is unavailable")
    try:
        with pytest.raises(mg.StageError, match="symbolic-link component"):
            mg.stage_local_snapshot(root, source, COMMIT, files)
        assert victim.read_text() == "private content"
        assert not (root / "releases" / COMMIT).exists()
    finally:
        source_dir.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows file reparse regression")
def test_staging_refuses_windows_reparse_file(tmp_path):
    source, root, files = sample(tmp_path)
    candidate = source / "src" / "entry.py"
    candidate.unlink()
    victim = tmp_path / "private-entry.py"
    victim.write_text("private content")
    try:
        os.symlink(victim, candidate)
    except (OSError, NotImplementedError):
        pytest.skip("Windows symbolic-link creation is unavailable")

    with pytest.raises(mg.StageError, match="reparse point|symbolic-link"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert victim.read_text() == "private content"
    assert not (root / "releases" / COMMIT).exists()
    assert not list((root / "releases").glob(".staging-*"))


def test_oversize_and_invalid_commit_are_rejected(tmp_path):
    source, root, files = sample(tmp_path)
    with pytest.raises(mg.StageError, match="immutable"):
        mg.stage_local_snapshot(root, source, "develop", files)
    files["src/entry.py"]["size"] = mg.MAX_FILE_BYTES + 1
    with pytest.raises(mg.StageError, match="file size"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert (root / "current").read_text() == "old-verified-generation"


def test_fails_closed_on_unprivileged_install_directory(tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX directory mode is required")
    source, root, files = sample(tmp_path)
    root.chmod(0o755)
    with pytest.raises(mg.StageError, match="owned and private"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert not (root / "releases" / COMMIT).exists()


def test_rejects_directory_case_collisions_and_reserved_manifest(tmp_path):
    source, root, files = sample(tmp_path)
    files["SRC/another.py"] = next(iter(files.values()))
    with pytest.raises(mg.StageError, match="Directory names collide"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    files.pop("SRC/another.py")
    files["stage-manifest.json"] = next(iter(files.values()))
    with pytest.raises(mg.StageError, match="reserved"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert (root / "current").read_text() == "old-verified-generation"


def test_disk_space_refusal_does_not_touch_live_generation(tmp_path, monkeypatch):
    from types import SimpleNamespace

    source, root, files = sample(tmp_path)
    monkeypatch.setattr(mg.shutil, "disk_usage", lambda _path: SimpleNamespace(free=0))
    with pytest.raises(mg.StageError, match="Insufficient free space"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert (root / "current").read_text() == "old-verified-generation"
    assert not list((root / "releases").glob(".staging-*"))


def test_write_sync_failure_cleans_private_staging(tmp_path, monkeypatch):
    source, root, files = sample(tmp_path)

    def fail_sync(_fd):
        raise OSError("disk I/O failed")

    monkeypatch.setattr(mg.os, "fsync", fail_sync)
    with pytest.raises(mg.StageError, match="Cannot stage"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert (root / "current").read_text() == "old-verified-generation"
    assert not (root / "releases" / COMMIT).exists()
    assert not list((root / "releases").glob(".staging-*"))


def test_failed_publication_directory_sync_removes_new_generation(tmp_path, monkeypatch):
    source, root, files = sample(tmp_path)
    original = mg._sync_dir

    def fail_publication(path):
        if path == root / "releases":
            raise OSError("parent directory fsync failed")
        return original(path)

    monkeypatch.setattr(mg, "_sync_dir", fail_publication)
    with pytest.raises(OSError, match="parent directory"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert (root / "current").read_text() == "old-verified-generation"
    assert not (root / "releases" / COMMIT).exists()
    assert not list((root / "releases").glob(".staging-*"))

def test_build_marker_fsync_failure_prevents_generation_publication(tmp_path, monkeypatch):
    source, root, files = sample(tmp_path)
    original = mg.os.fsync
    marker_synced = []

    def fail_marker(fd):
        # Identify the marker by its exact bytes, without relying on /proc.
        info = os.fstat(fd)
        if info.st_size == len(COMMIT) + 1:
            marker_synced.append(True)
            raise OSError("build marker fsync failed")
        original(fd)

    monkeypatch.setattr(mg.os, "fsync", fail_marker)
    with pytest.raises(OSError, match="build marker fsync failed"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert marker_synced
    assert not (root / "releases" / COMMIT).exists()
    assert not list((root / "releases").glob(".staging-*"))
    assert (root / "current").read_text() == "old-verified-generation"


def test_fifo_source_is_rejected_without_waiting_for_a_writer(tmp_path, monkeypatch):
    if not hasattr(os, "mkfifo") or not hasattr(os, "O_NONBLOCK"):
        pytest.skip("POSIX named pipes are unavailable")
    source, root, files = sample(tmp_path)
    fifo = source / "src/entry.py"
    fifo.unlink()
    os.mkfifo(fifo)
    original = mg.os.open

    def guarded_open(path, flags, *args, **kwargs):
        if Path(path) == fifo:
            # Fail immediately on a regression instead of hanging pytest.
            assert flags & os.O_NONBLOCK
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(mg.os, "open", guarded_open)
    with pytest.raises(mg.StageError, match="ordinary private file"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert (root / "current").read_text() == "old-verified-generation"
    assert not (root / "releases" / COMMIT).exists()
    assert not list((root / "releases").glob(".staging-*"))

@pytest.mark.parametrize("name", [
    "src/CON.txt", "src/aux", "src/COM1.py", "src/LPT².log",
    "src/file.", "src/dir /file.py", "src/bad?.py", "src/bad|name",
    "src/bad\x01name", "STAGE-MANIFEST.JSON", "stage-manifest.json/child",
    "src/.SMOOTHCAST-BUILD", "src/.smoothcast-build/child",
])
def test_nonportable_or_reserved_paths_rejected_before_staging(tmp_path, monkeypatch, name):
    source, root, files = sample(tmp_path)
    files[name] = next(iter(files.values()))

    def no_io(_path):
        pytest.fail("invalid manifest reached staging directory creation")

    monkeypatch.setattr(mg, "_directory", no_io)
    with pytest.raises(mg.StageError):
        mg.stage_local_snapshot(root, source, COMMIT, files)


@pytest.mark.parametrize("names", [
    ("folder", "folder/file.py"), ("folder/file.py", "folder"),
    ("folder", "FOLDER/file.py"),
])
def test_manifest_refuses_file_directory_collisions_in_either_order(names):
    metadata = {"size": 0, "sha256": hashlib.sha256(b"").hexdigest()}
    with pytest.raises(mg.StageError, match="collides with a directory"):
        mg._manifest({name: metadata for name in names})


def test_manifest_cannot_replace_build_marker_parent(tmp_path, monkeypatch):
    source, root, files = sample(tmp_path)
    metadata = next(iter(files.values()))
    monkeypatch.setattr(mg, "_directory", lambda _path: pytest.fail("unexpected staging I/O"))
    for name in ("src", "SRC/entry.py"):
        with pytest.raises(mg.StageError, match="reserved build marker"):
            mg.stage_local_snapshot(root, source, COMMIT, {name: metadata})


def test_marker_records_the_commit_time_so_the_installed_app_can_show_it(tmp_path):
    source, root, files = sample(tmp_path)
    released = mg.stage_local_snapshot(root, source, COMMIT, files, commit_date="2026-11-28 0157")
    marker = (released / "src" / ".smoothcast-build").read_text()
    assert marker == COMMIT + "\n2026-11-28 0157\n"
    saved = json.loads((released / "stage-manifest.json").read_text())
    body = marker.encode()
    assert saved["files"]["src/.smoothcast-build"] == {
        "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    import commit_identity
    assert commit_identity.read_checkout_commit_date(released, COMMIT) == "2026-11-28 0157"
    label = commit_identity.display_label("v2.3.1", COMMIT, "2026-11-28 0157")
    assert label == f"v2.3.1 - 2026-11-28 0157 - {commit_identity.release_codename('v2.3.1', COMMIT)}"


@pytest.mark.parametrize("bad", ["2026-11-28", "yesterday", "2026-11-28 01:57", "2026-11-28 0157\nx", 5])
def test_malformed_commit_date_is_dropped_never_invented(tmp_path, bad):
    source, root, files = sample(tmp_path)
    released = mg.stage_local_snapshot(root, source, COMMIT, files, commit_date=bad)
    assert (released / "src" / ".smoothcast-build").read_text() == COMMIT + "\n"


def test_marker_preserves_second_precision(tmp_path):
    source, root, files = sample(tmp_path)
    stamp = "2026-12-01 031501"
    released = mg.stage_local_snapshot(root, source, COMMIT, files, commit_date=stamp)
    assert (released / "src" / ".smoothcast-build").read_text() == COMMIT + "\n" + stamp + "\n"


def test_build_marker_opened_with_o_binary(tmp_path, monkeypatch):
    # Windows text-mode fds rewrite the marker's trailing 0x0A and break its digest (#2400).
    monkeypatch.setattr(mg.os, "O_BINARY", 0x8000, raising=False)
    original, seen = mg.os.open, []

    def spy(path, flags, *rest, **kw):
        seen.append((os.fspath(path), flags))
        return original(path, flags & ~0x8000, *rest, **kw)

    monkeypatch.setattr(mg.os, "open", spy)
    source, root, files = sample(tmp_path)
    mg.stage_local_snapshot(root, source, COMMIT, files)
    flags = [f for p, f in seen if p.endswith(".smoothcast-build")]
    assert flags and all(f & 0x8000 for f in flags)


def _two_files(tmp_path):
    source, root, files = sample(tmp_path)
    extra = b"print('second')\n"
    (source / "src" / "second.py").write_bytes(extra)
    files["src/second.py"] = {"size": len(extra), "sha256": hashlib.sha256(extra).hexdigest()}
    return source, root, files


def test_injected_read_failure_midway_leaves_no_generation_or_scratch(tmp_path, monkeypatch):
    source, root, files = _two_files(tmp_path)
    good = mg.stage_local_snapshot(root, source, "b" * 40, files)
    before = (good / "stage-manifest.json").read_bytes()
    real_open = mg._open_source_file

    def flaky(path):
        if path.name == "second.py":
            raise OSError(5, "Input/output error")
        return real_open(path)

    monkeypatch.setattr(mg, "_open_source_file", flaky)
    with pytest.raises(mg.StageError, match="Cannot stage"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert not (root / "releases" / COMMIT).exists()
    assert not list((root / "releases").glob(".staging-*"))
    assert (good / "stage-manifest.json").read_bytes() == before
    assert (root / "current").read_text() == "old-verified-generation"


def test_injected_write_failure_enospc_leaves_no_generation_or_scratch(tmp_path, monkeypatch):
    import errno
    source, root, files = _two_files(tmp_path)
    real_copy = mg._copy_one
    calls = []

    def full_disk(src, dest, size, digest):
        calls.append(dest.name)
        if len(calls) == 2:
            raise mg.StageError("Cannot stage candidate file: " + os.strerror(errno.ENOSPC))
        return real_copy(src, dest, size, digest)

    monkeypatch.setattr(mg, "_copy_one", full_disk)
    with pytest.raises(mg.StageError, match="Cannot stage"):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert len(calls) == 2
    assert not (root / "releases" / COMMIT).exists()
    assert not list((root / "releases").glob(".staging-*"))
    assert (root / "previous").read_text() == "previous-verified-generation"


def test_corrupted_source_after_manifest_is_refused_and_cleaned(tmp_path):
    source, root, files = _two_files(tmp_path)
    (source / "src" / "second.py").write_bytes(b"print('tampered')\n")
    with pytest.raises(mg.StageError):
        mg.stage_local_snapshot(root, source, COMMIT, files)
    assert not (root / "releases" / COMMIT).exists()
    assert not list((root / "releases").glob(".staging-*"))


def test_high_concurrency_distinct_and_duplicate_commits_stay_isolated(tmp_path):
    source, root, files = sample(tmp_path)
    commits = [f"{i:x}" * 40 for i in range(1, 7)] * 2  # each commit raced twice
    barrier = Barrier(len(commits))

    def stage(commit):
        barrier.wait(timeout=10)
        try:
            return mg.stage_local_snapshot(root, source, commit, files)
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(max_workers=len(commits)) as pool:
        outcomes = list(pool.map(stage, commits))

    published = sorted(o for o in outcomes if isinstance(o, Path))
    assert published == sorted({root / "releases" / c for c in commits})
    for path in published:
        manifest = json.loads((path / "stage-manifest.json").read_text())
        assert manifest["commit"] == path.name
        assert (path / "src" / "entry.py").read_bytes() == (source / "src" / "entry.py").read_bytes()
    assert sorted(p.name for p in (root / "releases").iterdir()) == sorted({c for c in commits})
    assert (root / "current").read_text() == "old-verified-generation"


def test_accepts_only_the_byte_identical_build_marker(tmp_path):
    """A downloaded stage's own exact marker is regenerated, never trusted (#2834)."""
    source, root, files = sample(tmp_path)
    data = (COMMIT + "\n2026-12-03 090000\n").encode("ascii")
    (source / "src" / ".smoothcast-build").write_bytes(data)
    files = {**files, "src/.smoothcast-build": {
        "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}}
    release = mg.stage_local_snapshot(root, source, COMMIT, files, commit_date="2026-12-03 090000")
    assert (release / "src" / ".smoothcast-build").read_bytes() == data


def test_staged_generation_can_be_verified_and_activated_on_native_platform(tmp_path):
    import managed_activation as ma

    source, root, files = sample(tmp_path)
    released = mg.stage_local_snapshot(root, source, COMMIT, files)
    ma.verify_release(root, COMMIT)
    txn = ma.activate(root, COMMIT, probe=lambda path: path == released)
    assert ma.acknowledge(root, txn, COMMIT) == "acked"
    assert ma.read_active(root)["current"] == COMMIT
    second = "b" * 40
    mg.stage_local_snapshot(root, source, second, files)
    ma.activate(root, second, probe=lambda _path: True, clock=lambda: 100.0)
    assert ma.recover(root, clock=lambda: 10000.0) == "rolled_back"
    assert ma.read_active(root)["current"] == COMMIT


@pytest.mark.parametrize("filename", ["src/entry.py", "stage-manifest.json"])
def test_native_verification_rejects_hardlinked_release(tmp_path, filename):
    import managed_activation as ma

    source, root, files = sample(tmp_path)
    released = mg.stage_local_snapshot(root, source, COMMIT, files)
    os.link(released / filename, tmp_path / "alias")
    with pytest.raises(ma.ActivationError, match="link|ordinary private file"):
        ma.verify_release(root, COMMIT)
    assert ma.read_active(root)["current"] is None
