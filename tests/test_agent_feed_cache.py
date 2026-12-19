"""The claim-feed scan is incremental, and exactly as correct as a full read (#5667)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def stamp(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def make(cid, created_ago, updated_ago=None, body="x"):
    return {"id": cid, "created_at": stamp(created_ago),
            "updated_at": stamp(created_ago if updated_ago is None else updated_ago), "body": body}


class FakeGitHub:
    """Serves the global comment feed with GitHub's ``since`` (updated_at) filter and pagination."""

    def __init__(self, comments):
        self.comments = {c["id"]: c for c in comments}
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, *args):
        path = args[0]
        assert "/issues/comments?" in path and not {"-X", "-f"} & set(args), path
        query = dict(p.split("=", 1) for p in path.split("?", 1)[1].split("&"))
        with self.lock:
            self.calls.append(path)
            rows = sorted((c for c in self.comments.values() if c["updated_at"] >= query["since"]),
                          key=lambda c: (c["created_at"], c["id"]))
        page = int(query.get("page", "1"))
        return [dict(c) for c in rows[(page - 1) * 100:page * 100]]


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("SC_FEED_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    agent._feed_memo.clear()
    agent._feed_dir_cache.clear()
    monkeypatch.setattr(agent, "FEED_MEMO_S", 0)      # each test decides when the memo applies
    monkeypatch.setattr(agent, "FEED_SHARED_TTL_S", 0)  # ... and when other processes' scans are reused
    return tmp_path / "cache"


def serve(monkeypatch, comments):
    fake = FakeGitHub(comments)
    monkeypatch.setattr(agent, "gh", fake)
    return fake


def ids(rows):
    return [c["id"] for c in rows]


def test_the_first_scan_is_full_and_a_repeat_scan_reads_one_page(cache, monkeypatch):
    fake = serve(monkeypatch, [make(i, 200 - i) for i in range(1, 160)])    # 159 comments: two pages when full
    assert len(agent.recent_comments()) == 159 and len(fake.calls) == 2
    fake.calls.clear()
    assert len(agent.recent_comments()) == 159
    assert len(fake.calls) == 1, fake.calls                  # was 2 pages every time; now one small page


def test_a_full_read_is_the_baseline_cost_without_the_cache(monkeypatch):
    monkeypatch.setenv("SC_FEED_CACHE", "off")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    fake = serve(monkeypatch, [make(i, 200 - i) for i in range(1, 160)])
    agent.recent_comments()
    agent.recent_comments()
    assert len(fake.calls) == 4                              # cache off: two pages per scan, as before


def test_a_new_comment_is_seen_by_the_next_scan(cache, monkeypatch):
    fake = serve(monkeypatch, [make(1, 60)])
    assert ids(agent.recent_comments()) == [1]
    fake.comments[2] = make(2, 1)
    assert ids(agent.recent_comments()) == [1, 2]


def test_an_edited_comment_is_seen_even_when_it_is_old(cache, monkeypatch):
    fake = serve(monkeypatch, [make(1, 90, body="Claim: old"), make(2, 5)])
    assert agent.recent_comments()[0]["body"] == "Claim: old"
    fake.comments[1] = dict(fake.comments[1], body="Released: edited", updated_at=stamp(0))
    assert [c["body"] for c in agent.recent_comments() if c["id"] == 1] == ["Released: edited"]


def test_a_deleted_provisional_claim_is_not_live(cache, monkeypatch):
    fake = serve(monkeypatch, [make(1, 60), make(7, 2, body="provisional claim")])
    assert 7 in ids(agent.recent_comments())
    del fake.comments[7]                                      # the loser withdraws its claim
    assert ids(agent.recent_comments()) == [1]


def test_a_cached_claim_never_hides_a_live_one_when_the_feed_moves_on(cache, monkeypatch):
    fake = serve(monkeypatch, [make(1, 60)])
    agent.recent_comments()
    fake.comments[9] = make(9, 0, body="rival claim")
    del fake.comments[1]
    assert ids(agent.recent_comments()) == [9]


def test_a_full_refresh_catches_a_deletion_older_than_the_recheck_window(cache, monkeypatch):
    fake = serve(monkeypatch, [make(1, 120), make(2, 119), make(3, 1)])
    agent.recent_comments()
    del fake.comments[1]                                      # too old for the cheap recheck
    assert ids(agent.recent_comments()) == [1, 2, 3]       # bounded staleness ...
    state = json.loads((cache / "sc-feed-cache.json").read_text())
    state["full_at"] -= agent.FEED_FULL_REFRESH_S + 5         # ... until the periodic full read
    (cache / "sc-feed-cache.json").write_text(json.dumps(state))
    assert ids(agent.recent_comments()) == [2, 3]


def test_a_corrupt_cache_means_a_full_read_not_an_empty_feed(cache, monkeypatch):
    fake = serve(monkeypatch, [make(1, 60), make(2, 30)])
    agent.recent_comments()
    for junk in ("{not json", "[]", json.dumps({"repo": agent.ISSUE_REPO}), ""):
        (cache / "sc-feed-cache.json").write_text(junk)
        fake.calls.clear()
        assert ids(agent.recent_comments()) == [1, 2]
        assert fake.calls                                    # it went back to GitHub


def test_a_cache_for_another_repository_is_not_used(cache, monkeypatch):
    serve(monkeypatch, [make(1, 60)])
    agent.recent_comments()
    monkeypatch.setattr(agent, "ISSUE_REPO", "someone/else")
    fake = serve(monkeypatch, [make(5, 30)])
    assert ids(agent.recent_comments()) == [5] and fake.calls


def test_a_wider_window_than_the_cached_one_is_read_in_full(cache, monkeypatch):
    fake = serve(monkeypatch, [make(1, 60), make(2, 600)])
    assert ids(agent.recent_comments(hours=2)) == [1]
    fake.calls.clear()
    assert ids(agent.recent_comments(hours=12)) == [2, 1]
    assert fake.calls


def test_saturation_still_fails_closed_incrementally_and_in_full(cache, monkeypatch):
    serve(monkeypatch, [make(i, 100 - i // 10) for i in range(1, 230)])
    with pytest.raises(agent.td.DigestError, match="incomplete conflict check"):
        agent.recent_comments(pages=2)
    fake = serve(monkeypatch, [make(1, 60)])
    agent.recent_comments(pages=2)
    fake.comments.update({i: make(i, 2) for i in range(10, 330)})
    with pytest.raises(agent.td.DigestError, match="incomplete conflict check"):
        agent.recent_comments(pages=2)


def test_an_invalid_response_fails_closed_and_leaves_the_cache_intact(cache, monkeypatch):
    serve(monkeypatch, [make(1, 60)])
    agent.recent_comments()
    before = (cache / "sc-feed-cache.json").read_text()
    monkeypatch.setattr(agent, "gh", lambda *a: None)
    with pytest.raises(agent.td.DigestError, match="invalid global claim feed"):
        agent.recent_comments()
    assert (cache / "sc-feed-cache.json").read_text() == before


def test_the_memo_serves_back_to_back_scans_but_never_across_a_write(cache, monkeypatch):
    real_gh = agent.gh
    fake = serve(monkeypatch, [make(1, 60)])
    monkeypatch.setattr(agent, "FEED_MEMO_S", 60)
    agent.recent_comments()
    agent.recent_comments()
    assert len(fake.calls) == 1                               # second scan: no request at all
    posted = []
    monkeypatch.setattr(agent.td, "_run_gh", lambda argv: (posted.append(argv), "{}")[1])
    real_gh("-X", "POST", "repos/x/y/issues/1/comments", "-f", "body=claim")
    assert posted and agent._feed_memo == {}
    fake.comments[2] = make(2, 0, body="my claim")
    assert 2 in ids(agent.recent_comments())                  # the post-claim confirmation read is fresh


def test_two_processes_racing_on_the_cache_never_corrupt_it(cache, monkeypatch):
    serve(monkeypatch, [make(i, 80 - i) for i in range(1, 40)])
    monkeypatch.setattr(agent, "FEED_MEMO_S", 0)
    errors, results = [], []

    def scan():
        try:
            for _ in range(6):
                results.append(len(agent.recent_comments()))
        except Exception as exc:      # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=scan) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors and set(results) == {39}
    assert len(json.loads((cache / "sc-feed-cache.json").read_text())["comments"]) == 39
    assert not list(cache.glob("*.tmp"))


def test_an_unlockable_cache_directory_falls_back_to_a_full_read(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("SC_FEED_CACHE", str(blocker / "cache"))
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    agent._feed_memo.clear()
    fake = serve(monkeypatch, [make(1, 60)])
    assert ids(agent.recent_comments()) == [1] and ids(agent.recent_comments()) == [1]
    assert len(fake.calls) == 2


# --- stale temp files from an interrupted write (#5805) -------------------------------------------------

def _dead_pid():
    import subprocess
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _tmp(cache, pid, age_s):
    import os
    import time
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"sc-feed-cache.json.{pid}.tmp"
    path.write_text("{")
    old = time.time() - age_s
    os.utime(path, (old, old))
    return path


def test_a_scan_sweeps_old_temp_files_of_dead_writers_only(cache, monkeypatch):
    import os
    serve(monkeypatch, [make(1, 30)])
    stale = _tmp(cache, _dead_pid(), 3600)
    recent_dead = _tmp(cache, _dead_pid() + 1, 5)          # a writer may have just died: leave it a few minutes
    alive_old = _tmp(cache, os.getppid(), 3600)            # the pid is alive: never touch it
    junk = cache / "sc-feed-cache.json.notapid.tmp"
    junk.write_text("x")
    assert ids(agent.recent_comments()) == [1]
    assert not stale.exists()
    assert recent_dead.exists() and alive_old.exists() and junk.exists()
    assert (cache / "sc-feed-cache.json").exists()           # the cache itself is untouched by the sweep


def test_a_failing_sweep_never_changes_the_scan_result(cache, monkeypatch):
    serve(monkeypatch, [make(1, 30)])
    _tmp(cache, _dead_pid(), 3600)
    monkeypatch.setattr(agent.Path, "unlink", lambda *a, **k: (_ for _ in ()).throw(PermissionError("no")))
    assert ids(agent.recent_comments()) == [1]


# --- Windows: no fcntl, no signalling probe (#6116) -----------------------------------------------------

def test_the_sweep_asks_the_query_only_liveness_probe_never_a_signal(cache, monkeypatch):
    import os
    serve(monkeypatch, [make(1, 30)])
    probed = []
    monkeypatch.setattr(agent.agent_leases, "pid_alive", lambda pid, started=None: probed.append(pid) or False)
    monkeypatch.setattr(os, "kill", lambda *a: (_ for _ in ()).throw(AssertionError("signalled a process")))
    old = _tmp(cache, 424242, 3600)
    assert ids(agent.recent_comments()) == [1]
    assert probed == [424242] and not old.exists()


def test_the_cache_lock_works_through_msvcrt_when_fcntl_is_missing(cache, monkeypatch):
    # The test backs the fake msvcrt with the real fcntl, so it can only run where fcntl exists;
    # on Windows the real msvcrt path is what every other test in this file already drives.
    fcntl = pytest.importorskip("fcntl", reason="emulates the Windows lock on POSIX via fcntl.flock")
    import types
    calls = []

    def locking(fd, mode, nbytes):
        calls.append(mode)
        if mode == 2:           # LK_NBLCK
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:                   # LK_UNLCK
            fcntl.flock(fd, fcntl.LOCK_UN)

    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking))
    monkeypatch.setitem(sys.modules, "fcntl", None)           # import fcntl -> ImportError, as on Windows
    fake = serve(monkeypatch, [make(1, 60)])
    assert ids(agent.recent_comments()) == [1]
    fake.calls.clear()
    assert ids(agent.recent_comments()) == [1] and len(fake.calls) == 1     # the incremental cache engaged
    assert calls.count(2) == 2 and calls.count(0) == 2                      # every lock was released


def test_a_fresh_scan_by_another_process_is_reused_without_a_read(cache, monkeypatch):
    """Forty worker slots share one claim-feed read per few seconds (#6931)."""
    monkeypatch.setattr(agent, "FEED_SHARED_TTL_S", 8)
    fake = serve(monkeypatch, [make(1, 5), make(2, 3)])
    assert ids(agent.recent_comments()) == [1, 2] and len(fake.calls) == 1
    agent._feed_memo.clear()                      # a different process has no memo of its own
    assert ids(agent.recent_comments()) == [1, 2] and len(fake.calls) == 1


def test_an_expired_shared_scan_reads_again(cache, monkeypatch):
    monkeypatch.setattr(agent, "FEED_SHARED_TTL_S", 8)
    fake = serve(monkeypatch, [make(1, 5)])
    agent.recent_comments()
    state = json.loads((cache / "sc-feed-cache.json").read_text())
    state["scanned_at"] -= 9
    (cache / "sc-feed-cache.json").write_text(json.dumps(state))
    agent._feed_memo.clear()
    agent.recent_comments()
    assert len(fake.calls) == 2


def test_a_write_by_any_process_makes_the_shared_scan_stale(cache, monkeypatch):
    """A claim just posted must be seen by the very next read: live fences stay live."""
    monkeypatch.setattr(agent, "FEED_SHARED_TTL_S", 8)
    real_gh = agent.gh
    fake = serve(monkeypatch, [make(1, 5)])
    agent.recent_comments()
    monkeypatch.setattr(agent.td, "_run_gh", lambda argv: "{}")
    real_gh("repos/x/y/issues/1/comments", "-f", "body=claim")
    agent._feed_memo.clear()
    agent.recent_comments()
    assert len(fake.calls) == 2


def test_a_cache_without_a_scan_stamp_is_read_not_trusted(cache, monkeypatch):
    monkeypatch.setattr(agent, "FEED_SHARED_TTL_S", 8)
    fake = serve(monkeypatch, [make(1, 5)])
    agent.recent_comments()
    state = json.loads((cache / "sc-feed-cache.json").read_text())
    state.pop("scanned_at")
    (cache / "sc-feed-cache.json").write_text(json.dumps(state))
    agent._feed_memo.clear()
    agent.recent_comments()
    assert len(fake.calls) == 2
