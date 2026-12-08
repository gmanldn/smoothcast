"""#2353: generation retirement keeps everything something could still need."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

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
    assert mr.retirement_candidates(root, live=set(), keep=0) == [C[0], C[1]]


def test_keep_count_protects_recent_even_below_current(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    assert mr.retirement_candidates(root, live=set(), keep=3) == C[:6]


def test_live_process_generation_is_never_retired(tmp_path):
    root = make(tmp_path, current=C[8], previous=C[7])
    assert C[0] not in mr.retirement_candidates(root, live={C[0]}, keep=0)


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


def test_live_generations_reads_proc_cmdline_and_unknown_without_proc(tmp_path, monkeypatch):
    root = make(tmp_path, current=C[8], previous=C[7])
    proc = tmp_path / "proc"
    (proc / "42").mkdir(parents=True)
    script = root / "releases" / C[0] / "src" / "cast_control.py"
    line = b"python\0" + os.fsencode(script) + b"\0"
    (proc / "42" / "cmdline").write_bytes(line)
    cwd = proc / "42" / "cwd"
    try:
        os.symlink(tmp_path, cwd, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        readlink = os.readlink
        monkeypatch.setattr(os, "readlink", lambda path: str(tmp_path) if path == cwd else readlink(path))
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
    (proc / "42" / "cmdline").write_bytes(
        b"python\0" + os.fsencode(root / "releases" / C[0] / "src" / "sc_core_daemon.py") + b"\0")
    assert mr.live_generations(root, proc) == {C[0]}
    assert C[0] not in mr.retirement_candidates(root, live=mr.live_generations(root, proc), keep=0)
