"""Removing a worktree stops only proven test processes running out of it (#3640).

Every process here is a directory in a fake /proc and every signal goes to a fake
handle: nothing on the host is scanned or signalled.
"""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import agent
import prune_worktrees as pw
import worktree_reaper as wr

pytestmark = pytest.mark.skipif(os.name == "nt", reason="fake /proc uses symlinks")
MARKED = ["SMOOTHCAST_TEST_CONTEXT=1", "HOME=/x"]


class FakeProc:
    def __init__(self, tmp_path: Path):
        self.proc = tmp_path / "proc"
        (self.proc / "self").mkdir(parents=True)
        self.tree = tmp_path / "wt"
        (self.tree / "src").mkdir(parents=True)
        (self.tree / ".git").write_text("gitdir: x\n")
        self.elsewhere = tmp_path / "home"
        self.elsewhere.mkdir()
        self.sent: list[tuple[int, int]] = []
        self.closed: list[int] = []
        self.dies_on = {signal.SIGTERM, signal.SIGKILL}

    def add(self, pid: int, *, cwd=None, argv=("python3", "sc.py"), env=MARKED,
            started: int = 500) -> int:
        entry = self.proc / str(pid)
        entry.mkdir(exist_ok=True)
        self._stat(pid, "S", started)
        (entry / "cmdline").write_bytes(b"\0".join(str(a).encode() for a in argv) + b"\0")
        (entry / "environ").write_bytes(b"\0".join(e.encode() for e in env) + b"\0")
        (entry / "cwd").unlink(missing_ok=True)
        (entry / "cwd").symlink_to(cwd or self.tree)
        return pid

    def _stat(self, pid: int, state: str, started: int) -> None:
        fields = [state, "1", *["0"] * 17, str(started)]
        (self.proc / str(pid) / "stat").write_text(f"{pid} (py thon) {' '.join(fields)}\n")

    def handle(self, pid: int):
        def send(sig):
            self.sent.append((pid, sig))
            if sig in self.dies_on:
                self._stat(pid, "Z", 500)
        return send, lambda: self.closed.append(pid)

    def reap(self, **kw):
        kw.setdefault("handle", self.handle)
        return wr.reap_under(self.tree, proc=self.proc, grace=0.0, sleep=lambda s: None, **kw)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(wr.os, "getppid", lambda: 1)     # the fake /proc has no real ancestors
    return FakeProc(tmp_path)


def _pids(processes):
    return sorted(p.pid for p in processes)


def test_orphaned_test_processes_with_cwd_inside_are_stopped(fake, tmp_path):
    sibling = tmp_path / "wt-other"
    sibling.mkdir()
    fake.add(900001)
    fake.add(900002, cwd=fake.tree / "src")
    fake.add(900006, cwd=sibling, argv=["python3", f"{sibling}/sc.py"])   # prefix sibling
    fake.add(900007, cwd=fake.elsewhere)                             # unrelated test run
    report = fake.reap()
    assert fake.sent == [(900001, signal.SIGTERM), (900002, signal.SIGTERM)]
    assert _pids(report.stopped) == [900001, 900002] and report.blocking == []
    assert fake.closed == [900001, 900002]


@pytest.mark.parametrize("other", [
    {"env": ["HOME=/home/owner"]},                                   # unmarked
    {"env": ["SMOOTHCAST_TEST_CONTEXT=10"]},                         # not the marker
    {"cwd": "elsewhere", "argv": "names the tree"},
    {"cwd": "deleted"},
])
def test_any_other_user_of_the_tree_keeps_it_and_nothing_is_signalled(fake, other):
    kw = dict(other)
    if kw.get("cwd") == "elsewhere":
        kw.update(cwd=fake.elsewhere, argv=["less", f"{fake.tree}/sc.py"])
    elif kw.get("cwd") == "deleted":
        kw["cwd"] = f"{fake.tree}/src (deleted)"
    fake.add(900001)
    fake.add(900003, **kw)
    report = fake.reap()
    assert fake.sent == [] and report.stopped == []
    assert _pids(report.blocking) == [900001, 900003]


def test_a_marked_ancestor_of_the_caller_is_spared(fake, monkeypatch):
    fake.add(900050)                                 # its stat names ppid 1
    fake.add(900001)
    monkeypatch.setattr(wr.os, "getppid", lambda: 900050)
    assert _pids(fake.reap().stopped) == [900001]
    assert {pid for pid, _ in fake.sent} == {900001}


def test_sigterm_survivor_is_killed_and_an_unkillable_one_blocks(fake):
    fake.add(900001)
    fake.dies_on = {signal.SIGKILL}
    assert _pids(fake.reap().stopped) == [900001]
    assert fake.sent == [(900001, signal.SIGTERM), (900001, signal.SIGKILL)]
    fake.add(900002)
    fake.dies_on = set()
    report = fake.reap()
    assert _pids(report.blocking) == [900002] and report.stopped == []


@pytest.mark.parametrize("change", [{"started": 999}, {"env": ["HOME=/x"]}, {"cwd": "elsewhere"}])
def test_proof_is_repeated_immediately_before_each_signal(fake, change):
    """A reused pid, a dropped marker or a moved cwd between scan and signal is left alone."""
    fake.add(900001)

    def handle(pid):
        swapped = dict(change)
        if "cwd" in swapped:
            swapped["cwd"] = fake.elsewhere
        fake.add(pid, **swapped)
        return fake.handle(pid)

    fake.reap(handle=handle)
    assert fake.sent == []


def test_no_pidfd_means_no_signal_and_the_tree_is_kept(fake):
    fake.add(900001)

    def refuse(pid):
        raise OSError("pidfd unavailable")

    assert _pids(fake.reap(handle=refuse).blocking) == [900001]
    assert fake.sent == []


def test_dry_run_and_non_worktrees_signal_nothing(fake, tmp_path):
    fake.add(900001)
    assert _pids(fake.reap(dry_run=True).stopped) == [900001]
    (fake.tree / ".git").unlink()
    (fake.tree / ".git").mkdir()                 # a primary checkout
    assert fake.reap().verified is False
    assert wr.reap_under(Path("/"), proc=fake.proc).verified is False
    assert wr.reap_under(fake.tree, proc=tmp_path / "none").verified is False
    assert fake.sent == []


def test_caller_and_unreadable_ancestry_are_never_signalled(fake, monkeypatch):
    fake.add(os.getpid())
    fake.add(900001)
    monkeypatch.setattr(wr.os, "getppid", lambda: 900099)    # ancestor with no /proc entry
    assert _pids(fake.reap().blocking) == [900001]
    assert fake.sent == []


@pytest.mark.parametrize("blocked", [True, False])
def test_ci_prune_keeps_a_worktree_the_reaper_reports_in_use(tmp_path, monkeypatch, blocked):
    calls: list = []
    tree = tmp_path / "wt"
    monkeypatch.setattr(pw, "worktrees", lambda root: [tmp_path, tree])
    monkeypatch.setattr(pw, "pr_index", lambda root: {})
    monkeypatch.setattr(pw, "classify", lambda *a, **k: ("merged", "merged"))
    monkeypatch.setattr(pw, "_run", lambda root, *a: calls.append(a) or type("R", (), {"returncode": 0})())
    used = [wr.Process(900001, "x", "1", False)] if blocked else []
    monkeypatch.setattr(pw.worktree_reaper, "reap_under",
                        lambda path, dry_run: wr.Report(str(path), blocking=used))
    report = pw.prune(tmp_path, apply=True, here=tmp_path, live=set())
    assert (("worktree", "remove", str(tree)) in calls) is not blocked
    assert report[0][1] == ("keep" if blocked else "merged")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


@pytest.mark.parametrize("blocked", [True, False])
def test_agent_prune_asks_the_reaper_before_removing(tmp_path, monkeypatch, blocked):
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q")
    _git(main, "config", "user.email", "a@b.c")
    _git(main, "config", "user.name", "t")
    _git(main, "commit", "-qm", "base", "--allow-empty")
    tree = tmp_path / "smoothcast-issue-7-aaaa1111"
    _git(main, "worktree", "add", "-q", "--detach", str(tree))
    monkeypatch.setattr(agent, "ROOT", main)
    used = [wr.Process(900001, "x", "1", False)] if blocked else []
    seen: list = []

    def reap(path, dry_run):
        seen.append((Path(path).name, Path(path).exists()))
        return wr.Report(str(path), blocking=used)

    monkeypatch.setattr(agent.worktree_reaper, "reap_under", reap)
    monkeypatch.chdir(main)
    agent.prune_merged_worktrees(_git(main, "rev-parse", "HEAD"), here=main.resolve(), live=set())
    assert seen == [(tree.name, True)]
    assert tree.exists() is blocked
