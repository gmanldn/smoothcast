"""#2353: generation retirement keeps everything something could still need."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import managed_retire as mr

C = [f"{i:040x}" for i in range(1, 10)]


def make(tmp_path, count=9, current=None, previous=None, journal=None):
    root = tmp_path / "install"
    for index in range(count):
        d = root / "releases" / C[index]
        d.mkdir(parents=True)
        (d / "f").write_text("x")
        os.utime(d, (1000 + index, 1000 + index))  # C[0] oldest
    (root / "active.json").write_text(json.dumps({
        "current": current, "previous": previous, "seq": 1, "runtime": None}))
    if journal:
        (root / "journal.json").write_text(json.dumps(journal))
    return root


def test_keeps_current_previous_newest_and_newer_than_current(tmp_path):
    root = make(tmp_path, current=C[3], previous=C[2])
    # newer than current (C[4..8]) are staged-but-unactivated: all kept
    assert mr.retirement_candidates(root, live=set(), keep=0, now=1008) == [C[0], C[1]]


def test_stale_staged_generations_above_current_are_retired(tmp_path):
    """A stalled activation must not let every staged tip pile up forever (#5878)."""
    root = make(tmp_path, count=9, current=C[1], previous=C[0])
    old = mr.STAGED_GRACE_S + 5000
    assert mr.retirement_candidates(root, live=set(), keep=2, now=1008 + old) == C[2:7]
    fresh = mr.retirement_candidates(root, live=set(), keep=2, now=1008 + mr.STAGED_GRACE_S - 3)
    assert fresh == C[2:5]  # a staged build inside the grace window is kept


def test_stalled_install_with_hundreds_of_staged_generations_is_bounded(tmp_path):
    root = tmp_path / "install"
    names = [f"{i:040x}" for i in range(1, 331)]
    for index, name in enumerate(names):
        d = root / "releases" / name
        d.mkdir(parents=True)
        os.utime(d, (1000 + index, 1000 + index))
    (root / "active.json").write_text(json.dumps({
        "current": names[0], "previous": None, "seq": 1, "runtime": None}))
    gone = mr.retire_generations(root, keep=5, live=set(), clock=lambda: 1330 + 2 * mr.STAGED_GRACE_S)
    left = sorted(p.name for p in (root / "releases").iterdir())
    assert names[0] in left and set(names[-5:]) <= set(left)
    assert len(left) == 6 and len(gone) == 324


def test_keep_count_protects_recent_even_below_current(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    assert mr.retirement_candidates(root, live=set(), keep=3) == C[:6]


def test_live_process_generation_is_never_retired(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    assert C[0] not in mr.retirement_candidates(root, live={C[0]}, keep=0)


@pytest.mark.skipif(os.name == "nt", reason="activation flock required")
def test_pending_worker_pin_survives_core_updates_without_process_evidence(tmp_path):
    root = make(tmp_path, current=C[0], previous=None)
    mr.pin_active_generation(root, C[0])
    mr.pin_active_generation(root, C[0])  # same generation idempotent
    (root / "active.json").write_text(json.dumps({
        "current": C[8], "previous": C[7], "seq": 8, "runtime": None}))
    assert mr.pinned_generations(root) == {C[0]}
    assert mr.retire_generations(root, keep=2, live=set()) == C[1:7]
    assert (root / "releases" / C[0] / "f").read_text() == "x"
    with pytest.raises(mr.ma.ActivationError, match="not settled active"):
        mr.pin_active_generation(root, C[1])


@pytest.mark.skipif(os.name == "nt", reason="activation flock required")
def test_pin_published_during_live_scan_survives_final_retirement_check(tmp_path, monkeypatch):
    root = make(tmp_path, current=C[0], previous=None)

    def scan(_root):
        # Model a successful manager submission during the expensive live scan.
        mr.pin_active_generation(root, C[0])
        (root / "active.json").write_text(json.dumps({
            "current": C[8], "previous": C[7], "seq": 8, "runtime": None}))
        return set()

    monkeypatch.setattr(mr, "live_generations", scan)
    assert mr.retire_generations(root, keep=0, clock=lambda: 1008 + 2 * mr.STAGED_GRACE_S) == C[1:7]
    assert (root / "releases" / C[0]).is_dir()


@pytest.mark.skipif(os.name == "nt", reason="activation flock required")
def test_invalid_pin_state_never_authorises_retirement(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    (root / mr.PIN_DIRECTORY).mkdir()
    (root / mr.PIN_DIRECTORY / C[0]).write_text("unexpected")
    assert mr.retire_generations(root, keep=0, live=set()) == []
    assert len(list((root / "releases").iterdir())) == 9


def test_retire_removes_and_leaves_no_partial_directory(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    gone = mr.retire_generations(root, keep=2, live=set())
    assert gone == C[:7]
    assert sorted(p.name for p in (root / "releases").iterdir()) == C[7:]


def test_refuses_during_open_transaction_and_without_live_set(tmp_path, monkeypatch):
    root = make(tmp_path, current=C[8], previous=C[7],
                journal={"txn": "t", "state": "switched", "to": C[8], "from": C[7]})
    assert mr.retire_generations(root, keep=0, live=set()) == []
    assert len(list((root / "releases").iterdir())) == 9
    quiet = make(tmp_path / "q", current=C[8], previous=C[7])
    monkeypatch.setattr(mr, "live_generations", lambda root: None)
    assert mr.retire_generations(quiet, keep=0) == []


def test_live_generations_reads_proc_cmdline_and_unknown_without_proc(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    proc = tmp_path / "proc"
    (proc / "42").mkdir(parents=True)
    script = root / "releases" / C[0] / "src" / "cast_control.py"
    line = b"\0".join((b"python", str(script).encode("utf-8"), b""))
    (proc / "42" / "cmdline").write_bytes(line)
    os.symlink(tmp_path, proc / "42" / "cwd", target_is_directory=True)
    assert mr.live_generations(root, proc) == {C[0]}
    assert mr.live_generations(root, tmp_path / "nope") is None


def test_leftover_retired_directory_is_cleaned(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    stale = root / "releases" / (".retired-" + "a" * 40)
    stale.mkdir()
    mr.retire_generations(root, live=set())
    assert not stale.exists()


def test_default_keeps_current_previous_and_three_rollbacks(tmp_path):
    """#3002: the default retention is current + previous + 3 rollbacks."""
    root = make(tmp_path, current=C[8], previous=C[7])
    assert mr.DEFAULT_KEEP == 5
    kept = set(C) - set(mr.retirement_candidates(root, live=set()))
    assert kept == set(C[4:])


def test_missing_cwd_does_not_discard_live_command_line(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    proc = tmp_path / "proc"
    (proc / "42").mkdir(parents=True)
    script = root / "releases" / C[0] / "src" / "sc_core_daemon.py"
    (proc / "42" / "cmdline").write_bytes(
        b"\0".join((b"python", str(script).encode("utf-8"), b"")))
    assert mr.live_generations(root, proc) == {C[0]}
    assert C[0] not in mr.retirement_candidates(root, live=mr.live_generations(root, proc), keep=0)


def test_cwd_only_protects_live_generation_with_spaces(tmp_path, monkeypatch):
    root = make(tmp_path / "profile with spaces", current=C[8], previous=C[7])
    proc = tmp_path / "proc"
    entry = proc / "42"
    entry.mkdir(parents=True)
    (entry / "cmdline").write_bytes(b"python\0worker.py\0")
    # Model the kernel cwd link independently of Windows symlink privilege.
    real = os.readlink
    def readlink(path):
        if path == entry / "cwd":
            return str(root / "releases" / C[0])
        return real(path)
    monkeypatch.setattr(mr.os, "readlink", readlink)
    live = mr.live_generations(root, proc)
    assert live == {C[0]}
    assert C[0] not in mr.retirement_candidates(root, live=live, keep=0)


def _hidden_cwd(monkeypatch, entry):
    real = os.readlink
    def readlink(path):
        if path == entry / "cwd":
            raise PermissionError(13, "Permission denied")
        return real(path)
    monkeypatch.setattr(mr.os, "readlink", readlink)


def test_hidden_cwd_of_a_system_helper_does_not_disable_retirement(tmp_path, monkeypatch):
    # Real user sessions always have systemd --user, (sd-pam) and ssh-agent (#5144).
    root = make(tmp_path / "install", current=C[8], previous=C[7])
    proc = tmp_path / "proc"
    helper = proc / "7"
    helper.mkdir(parents=True)
    (helper / "cmdline").write_bytes(b"/usr/lib/systemd/systemd\0--user\0")
    _hidden_cwd(monkeypatch, helper)
    live = mr.live_generations(root, proc)
    assert live == set()
    assert mr.retire_generations(root, keep=2, live=live) == C[:7]


def test_hidden_cwd_of_a_possible_smoothcast_process_stays_unknowable(tmp_path, monkeypatch):
    root = make(tmp_path / "install", current=C[8], previous=C[7])
    proc = tmp_path / "proc"
    for name, line in (("8", b"python3\0worker.py\0"), ("9", b"/bin/smoothcast\0--daemon\0")):
        entry = proc / name
        entry.mkdir(parents=True)
        (entry / "cmdline").write_bytes(line)
        _hidden_cwd(monkeypatch, entry)
        assert mr.live_generations(root, proc) is None
        shutil.rmtree(entry)


def test_skipped_scan_never_retires_newly_eligible_live_generation(tmp_path, monkeypatch):
    root = make(tmp_path, count=4, current=C[0])
    candidates = mr.retirement_candidates
    scans = []
    moved = False

    def preflight(*args, **kwargs):
        nonlocal moved
        result = candidates(*args, **kwargs)
        if not moved:
            assert result == []
            moved = True
            # A worker still uses C[0], but a concurrent activation moves
            # the current/previous pointers beyond it after the preliminary check.
            (root / "active.json").write_text(json.dumps({
                "current": C[3], "previous": C[2], "seq": 4, "runtime": None}))
        return result

    def scan(_root):
        scans.append(_root)
        return {C[0]}

    monkeypatch.setattr(mr, "retirement_candidates", preflight)
    monkeypatch.setattr(mr, "live_generations", scan)
    assert mr.retire_generations(root, keep=0, clock=lambda: 1008) == []
    assert scans == []
    assert (root / "releases" / C[0] / "f").is_file()
    # On the next cycle candidates exist, so real live-set evidence is needed.
    assert mr.retire_generations(root, keep=0, clock=lambda: 1008) == [C[1]]
    assert scans == [root]
    assert (root / "releases" / C[0] / "f").is_file()


def test_no_new_candidates_still_cleans_crash_residue_with_evidence(tmp_path, monkeypatch):
    root = make(tmp_path, count=1, current=C[0])
    stale = root / "releases" / (".retired-" + "a" * 40)
    stale.mkdir()
    scans = []

    def scan(_root):
        scans.append(_root)
        return {C[0]}

    monkeypatch.setattr(mr, "live_generations", scan)
    assert mr.retire_generations(root, keep=0, clock=lambda: 1008) == []
    assert scans == [root]
    assert not stale.exists()
    assert (root / "releases" / C[0] / "f").is_file()


@pytest.mark.parametrize("failure", [FileNotFoundError, ProcessLookupError, PermissionError, OSError])
def test_live_pid_with_unreadable_cmdline_blocks_retirement(tmp_path, monkeypatch, failure):
    root = make(tmp_path, current=C[8], previous=C[7])
    proc = tmp_path / "proc"
    entry = proc / "42"
    entry.mkdir(parents=True)
    read = Path.read_bytes

    def unreadable(path):
        if path == entry / "cmdline":
            raise failure("unavailable command line")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", unreadable)
    assert mr.live_generations(root, proc) is None
    scan = mr.live_generations
    monkeypatch.setattr(mr, "live_generations", lambda root: scan(root, proc))
    assert mr.retire_generations(root, keep=0) == []
    assert (root / "releases" / C[0] / "f").is_file()


@pytest.mark.parametrize("failure", [FileNotFoundError, ProcessLookupError])
def test_pid_disappearing_during_scan_does_not_block_retirement(tmp_path, monkeypatch, failure):
    root = make(tmp_path, current=C[8], previous=C[7])
    proc = tmp_path / "proc"
    entry = proc / "42"
    entry.mkdir(parents=True)
    read = Path.read_bytes

    def vanished(path):
        if path == entry / "cmdline":
            entry.rmdir()
            raise failure("process exited")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", vanished)
    assert mr.live_generations(root, proc) == set()
    assert not entry.exists()


def test_unreadable_proc_listing_is_unknown(tmp_path, monkeypatch):
    root = tmp_path / "install"
    proc = tmp_path / "proc"
    proc.mkdir()
    iterate = Path.iterdir

    def denied(path):
        if path == proc:
            raise PermissionError("process listing unavailable")
        return iterate(path)

    monkeypatch.setattr(Path, "iterdir", denied)
    assert mr.live_generations(root, proc) is None


def test_non_ascii_numeric_proc_entry_is_not_a_pid(tmp_path):
    proc = tmp_path / "proc"
    (proc / "²").mkdir(parents=True)
    assert mr.live_generations(tmp_path / "install", proc) == set()


@pytest.mark.parametrize("source", ["cmdline", "cwd"])
def test_live_process_referencing_renamed_generation_preserves_residue(tmp_path, monkeypatch, source):
    root = make(tmp_path, current=C[8], previous=C[7])
    stale = root / "releases" / (".retired-" + C[0])
    (root / "releases" / C[0]).rename(stale)
    proc = tmp_path / "proc"
    entry = proc / "42"
    entry.mkdir(parents=True)
    command = b"python\0" + (os.fsencode(stale / "src/worker.py") if source == "cmdline" else b"worker.py")
    (entry / "cmdline").write_bytes(command)
    readlink = os.readlink

    def cwd(path):
        if path == entry / "cwd":
            return str(stale if source == "cwd" else tmp_path)
        return readlink(path)

    monkeypatch.setattr(mr.os, "readlink", cwd)
    scan = mr.live_generations
    assert scan(root, proc) == {C[0]}
    monkeypatch.setattr(mr, "live_generations", lambda root: scan(root, proc))
    mr.retire_generations(root, keep=0)
    assert (stale / "f").read_text() == "x"


@pytest.mark.parametrize("protection", ["live", "pin", "current", "previous"])
def test_crash_residue_respects_generation_protection(tmp_path, protection):
    root = make(tmp_path, current=C[8], previous=C[7])
    commit = {"current": C[8], "previous": C[7]}.get(protection, C[0])
    stale = root / "releases" / (".retired-" + commit)
    stale.mkdir()
    (stale / "f").write_text("preserve")
    if protection == "pin":
        (root / mr.PIN_DIRECTORY).mkdir()
        (root / mr.PIN_DIRECTORY / commit).touch()
    live = {commit} if protection == "live" else set()
    mr.retire_generations(root, keep=0, live=live)
    assert (stale / "f").read_text() == "preserve"


def test_residue_cleanup_only_accepts_exact_commit_and_does_not_overwrite(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    malformed = root / "releases" / ".retired-unrelated"
    malformed.mkdir()
    (malformed / "f").write_text("preserve")
    stale = root / "releases" / (".retired-" + C[0])
    stale.mkdir()
    # A separate copy of the same commit may have been restaged. Do not
    # overwrite the residue or retire the ordinary generation in this pass.
    assert C[0] not in mr.retire_generations(root, keep=0, live=set())
    assert not stale.exists()
    assert (malformed / "f").read_text() == "preserve"
    assert (root / "releases" / C[0] / "f").is_file()
    assert C[0] in mr.retire_generations(root, keep=0, live=set())


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs a privilege on Windows")
@pytest.mark.parametrize("suffix", ["", "-" + "a" * 32], ids=["legacy", "claimed"])
def test_retired_symlink_is_neither_followed_renamed_nor_removed(tmp_path, suffix):
    """Crash-residue cleanup trusts only ordinary directories (#8855)."""
    root = make(tmp_path, count=3, current=C[2], previous=C[1])
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("mine")
    link = root / "releases" / f".retired-{C[7]}{suffix}"
    link.symlink_to(outside, target_is_directory=True)
    residue = root / "releases" / f".retired-{C[8]}"
    residue.mkdir()
    assert mr.retire_generations(root, keep=0, live=set()) == [C[0]]
    assert not residue.exists()  # ordinary residue in the same pass is cleaned
    assert [p.name for p in (root / "releases").glob(".retired-*")] == [link.name]
    assert link.is_symlink() and link.resolve() == outside.resolve()
    assert (outside / "keep.txt").read_text() == "mine"
