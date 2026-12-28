"""The shared claim-feed cache holds up across real processes and a killed writer (#5796)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the cache lock is fcntl-based")

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)

# A child process: serves a fixed feed from a JSON file, runs `scans` scans, prints the ids of each.
CHILD = r"""
import json, os, signal, sys, time
from datetime import datetime, timezone
sys.path.insert(0, sys.argv[1] + "/scripts")
import agent
mode, feed_file, scans = sys.argv[2], sys.argv[3], int(sys.argv[4])
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
agent.utcnow = lambda: NOW
agent.FEED_MEMO_S = 0
agent.FEED_SHARED_TTL_S = 0   # no time-based reuse: every scan must read, whatever the wall clock says
rows = json.load(open(feed_file))

def fake(*args):
    query = dict(p.split("=", 1) for p in args[0].split("?", 1)[1].split("&"))
    hit = sorted((c for c in rows if c["updated_at"] >= query["since"]), key=lambda c: (c["created_at"], c["id"]))
    page = int(query.get("page", "1"))
    return hit[(page - 1) * 100:page * 100]

agent.gh = fake
if mode == "die-before-publish":
    def die(src, dst):
        print("armed", flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
    os.replace = die
if mode == "hold":
    with agent._locked_feed_cache(agent._feed_cache_dir()) as got:
        print("held" if got else "refused", flush=True)
        time.sleep(float(sys.argv[5]))
        print(f"released {time.time()}", flush=True)
    sys.exit(0)
for _ in range(scans):
    print(json.dumps([c["id"] for c in agent.recent_comments()]), flush=True)
print(f"done {time.time()}", flush=True)
"""


def stamp(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def world(tmp_path):
    rows = [{"id": i, "created_at": stamp(200 - i), "updated_at": stamp(200 - i), "body": "x"}
            for i in range(1, 140)]            # two pages when read in full
    feed = tmp_path / "feed.json"
    feed.write_text(json.dumps(rows))
    script = tmp_path / "child.py"
    script.write_text(CHILD)
    cache = tmp_path / "cache"
    cache.mkdir()
    return {"rows": rows, "feed": feed, "script": script, "cache": cache,
            "ids": [c["id"] for c in rows]}


def child(world, mode, scans=1, *extra):
    env = {**os.environ, "SC_FEED_CACHE": str(world["cache"])}
    return subprocess.Popen([sys.executable, str(world["script"]), str(ROOT), mode, str(world["feed"]),
                             str(scans), *map(str, extra)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=env)


def scans_of(proc, timeout=120):
    out, err = proc.communicate(timeout=timeout)
    return proc.returncode, [json.loads(x) for x in out.splitlines() if x.startswith("[")], out, err


def cache_file(world):
    names = [p.name for p in world["cache"].iterdir() if p.name.endswith(".json")]
    assert len(names) == 1, names
    return world["cache"] / names[0]


def test_concurrent_processes_all_see_the_same_correct_feed_and_leave_a_valid_cache(world):
    procs = [child(world, "scan", 12) for _ in range(4)]
    for proc in procs:
        code, scans, out, err = scans_of(proc)
        assert code == 0, err
        assert len(scans) == 12 and all(s == world["ids"] for s in scans)
    data = json.loads(cache_file(world).read_text())
    assert sorted(c["id"] for c in data["comments"]) == sorted(world["ids"])
    assert not [p for p in world["cache"].iterdir() if p.name.endswith(".tmp")]   # every writer published or cleaned up


def test_a_scan_waits_for_a_process_holding_the_lock(world):
    holder = child(world, "hold", 0, 1.5)
    assert holder.stdout.readline().strip() == "held"      # the lock is really taken before the scan starts
    scanner = child(world, "scan", 1)
    code, scans, out, err = scans_of(scanner)
    released = float(holder.communicate(timeout=60)[0].split("released ")[1])
    done = float(out.split("done ")[1])
    assert code == 0, err
    assert scans == [world["ids"]]
    assert done >= released - 0.05, "the scan completed while another process still held the lock"


def test_a_writer_killed_before_publishing_leaves_the_old_cache_and_the_next_scan_recovers(world):
    warm = child(world, "scan", 1)
    assert scans_of(warm)[0] == 0
    path = cache_file(world)
    before = path.read_bytes()
    # A feed that gained a comment, so the dying scan has something new to write.
    rows = world["rows"] + [{"id": 900, "created_at": stamp(1), "updated_at": stamp(1), "body": "new"}]
    world["feed"].write_text(json.dumps(rows))
    killer = child(world, "die-before-publish", 1)
    out, err = killer.communicate(timeout=120)
    assert killer.returncode == -9 and "armed" in out        # it really died between the temp write and the rename
    assert path.read_bytes() == before                         # readers still see the previous complete cache
    assert [p for p in world["cache"].iterdir() if p.name.endswith(".tmp")], "expected the orphaned temp file"
    after = child(world, "scan", 1)                            # the dead process's lock died with it
    code, scans, _, err = scans_of(after)
    assert code == 0, err
    assert scans == [world["ids"] + [900]]
    assert 900 in cache_ids_of(path)                           # the recovered cache includes the new comment


def test_child_pins_every_time_based_reuse_window():
    """Fast gate (#7055): a new FEED_*_MEMO_S/_TTL_S reuse window must be pinned by the child scripts.

    A window left unpinned makes these process tests depend on how quickly the machine runs them.
    """
    sys.path.insert(0, str(ROOT / "scripts"))
    import agent
    windows = [n for n in dir(agent) if n.startswith("FEED_") and (n.endswith("_MEMO_S") or n.endswith("_TTL_S"))]
    assert windows, "expected reuse windows to check"
    assert [n for n in windows if f"agent.{n} = 0" not in CHILD] == []


def cache_ids_of(path):
    return [c["id"] for c in json.loads(path.read_text())["comments"]]


def test_a_truncated_cache_file_is_a_full_read_across_processes(world):
    assert scans_of(child(world, "scan", 1))[0] == 0
    path = cache_file(world)
    path.write_text(path.read_text()[:40])                     # a torn file from a crash
    code, scans, _, err = scans_of(child(world, "scan", 1))
    assert code == 0, err
    assert scans == [world["ids"]]
    assert sorted(cache_ids_of(path)) == sorted(world["ids"])
