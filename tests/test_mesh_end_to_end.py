"""Mesh end to end under faults (#9317): discovery, one library and clean leaving.

Real daemons on loopback behind the fault proxy; multicast is replaced by
``mesh_fake_zeroconf``. ``SC_MESH_SEED`` picks the proxy's loss pattern.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_cluster

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux loopback aliases")]

SEED = int(os.environ.get("SC_MESH_SEED", "0"))
LISTED_WITHIN_S = 30.0          # data/mesh_basics.yml: library
FOUND_WITHIN_S = 3.0            # data/mesh_basics.yml: find, p99
CLEAN_LEAVE_WITHIN_S = 0.5      # data/mesh_basics.yml: leave
CRASH_LEAVE_WITHIN_S = 7.0


def film(directory: Path, title: str, seconds: int) -> Path:
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg to make media")
    path = directory / f"{title}.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"testsrc=duration={seconds}:size=64x64:rate=5", "-pix_fmt", "yuv420p", str(path)],
                   check=True, timeout=30)
    return path


def node_ids(cluster, index: int) -> list[str]:
    try:
        rows = cluster.status(index).get("nodes", [])
    except AssertionError:              # the mesh restarts to take a fresh identity
        return []
    return [row.get("node_id") or row.get("id") for row in rows]


def titles(cluster, index: int) -> list[str]:
    """Titles of other computers' files, one entry per row listed (duplicates show)."""
    return sorted(title for _origin, title in cluster.shared_files(index))


def computers(cluster, index: int) -> list[str]:
    return [o["id"] for o in cluster.library(index)["origins"] if o["id"] != "local"]


def indexed(cluster, index: int, count: int) -> None:
    def local_count():
        return sum(f["count"] for f in cluster.library(index)["origins"][0]["folders"])
    mesh_cluster.wait_for(lambda: local_count() == count, f"node {index} never indexed {count} files", 20)


def wait_titles(cluster, wanted: dict[int, list[str]], deadline: float, what: str) -> None:
    for index, names in wanted.items():
        mesh_cluster.wait_for(lambda i=index, n=names: titles(cluster, i) == n,
                              f"{what}: node {index} lists {titles(cluster, index)}, not {names}",
                              max(0.0, deadline - time.monotonic()))


@pytest.mark.parametrize("fault", ["clean", "loss", "delay"])
def test_three_daemons_find_each_other(fault):
    with mesh_cluster.Cluster(3, seed=SEED, deferred=(2,)) as cluster:
        cluster.wait_listed(2, nodes=(0, 1))
        if fault == "loss":
            cluster.proxy.drop(0.2)
        elif fault == "delay":
            cluster.proxy.delay(200)
        cluster.start(2)
        deadline = time.monotonic() + FOUND_WITHIN_S      # one budget for all three
        for index in range(3):
            mesh_cluster.wait_for(lambda i=index: len(cluster.peers(i)) == 3, f"node {index} never listed 3",
                                  max(0.0, deadline - time.monotonic()))
        assert cluster.peers(0) == cluster.peers(1) == cluster.peers(2)


def test_one_library_gains_and_loses_a_file_on_every_computer(tmp_path):
    source = film(tmp_path, "Alpha Film", 3)
    with mesh_cluster.Cluster(3, seed=SEED) as cluster:
        cluster.wait_listed(3)
        added = cluster.add_file(0, source)
        indexed(cluster, 0, 1)
        deadline = time.monotonic() + LISTED_WITHIN_S
        wait_titles(cluster, {1: ["Alpha Film"], 2: ["Alpha Film"]}, deadline, "added")
        for index in (1, 2):
            (title, duration, size), = cluster.replica_facts(index)
            assert (title, duration, size) == ("Alpha Film", pytest.approx(3, abs=0.5), source.stat().st_size)
            assert [facts[0] for facts in cluster.shared_files(index).values()] == [duration]
        added.unlink()
        indexed(cluster, 0, 0)
        wait_titles(cluster, {1: [], 2: []}, time.monotonic() + LISTED_WITHIN_S, "removed")


def test_a_partitioned_computer_converges_after_healing(tmp_path):
    ours, theirs = film(tmp_path, "Alpha Film", 2), film(tmp_path, "Bravo Film", 3)
    with mesh_cluster.Cluster(3, seed=SEED) as cluster:
        cluster.wait_listed(3)
        mesh_cluster.wait_for(lambda: all(len(computers(cluster, i)) == 2 for i in range(3)),
                              "room presence never listed all three", 20)
        cluster.proxy.partition(0, 1)
        cluster.proxy.partition(0, 2)
        cluster.wait_listed(1, nodes=(0,), timeout=20)
        cluster.add_file(0, ours)
        cluster.add_file(1, theirs)
        indexed(cluster, 0, 1)
        indexed(cluster, 1, 1)
        wait_titles(cluster, {2: ["Bravo Film"]}, time.monotonic() + LISTED_WITHIN_S, "same side")
        cut = {(0, 1), (1, 0), (0, 2), (2, 0)}       # a library poll has failed each way
        mesh_cluster.wait_for(lambda: cluster.proxy.cut_rooms >= cut,
                              f"polls refused only on {cluster.proxy.cut_rooms}", 25)
        assert titles(cluster, 0) == [] and titles(cluster, 2) == ["Bravo Film"]
        cluster.proxy.heal()
        deadline = time.monotonic() + LISTED_WITHIN_S
        wait_titles(cluster, {0: ["Bravo Film"], 1: ["Alpha Film"], 2: ["Alpha Film", "Bravo Film"]},
                    deadline, "healed")


def test_leaving_is_clean_and_returning_adds_no_duplicate(tmp_path):
    only_b, only_c = film(tmp_path, "Bravo Film", 2), film(tmp_path, "Charlie Film", 3)
    with mesh_cluster.Cluster(3, seed=SEED) as cluster:
        cluster.wait_listed(3)
        cluster.add_file(1, only_b)
        cluster.add_file(2, only_c)
        wait_titles(cluster, {0: ["Bravo Film", "Charlie Film"]},
                    time.monotonic() + LISTED_WITHIN_S + 10, "before leaving")
        first = sorted(computers(cluster, 0))

        cluster.nodes[1].proc.send_signal(signal.SIGTERM)
        started = time.monotonic()
        cluster.wait_listed(2, nodes=(0, 2), timeout=5)
        clean = time.monotonic() - started
        cluster.stop(1)
        cluster.kill(2)
        started = time.monotonic()
        cluster.wait_listed(1, nodes=(0,), timeout=CRASH_LEAVE_WITHIN_S)
        assert clean <= CLEAN_LEAVE_WITHIN_S, clean
        print(f"clean leave seen after {clean:.2f} s, crash after {time.monotonic() - started:.2f} s")

        cluster.start(1)
        cluster.start(2)
        cluster.wait_listed(3, timeout=10)
        for index in range(3):
            ids = node_ids(cluster, index)
            assert len(ids) == len(set(ids)) == 3, ids
        wait_titles(cluster, {0: ["Bravo Film", "Charlie Film"], 1: ["Charlie Film"], 2: ["Bravo Film"]},
                    time.monotonic() + LISTED_WITHIN_S, "after return")
        assert sorted(computers(cluster, 0)) == first
        for index in range(3):
            assert len(computers(cluster, index)) == 2, cluster.library(index)


def test_a_cloned_identity_is_given_a_fresh_one():
    with mesh_cluster.Cluster(3, seed=SEED, deferred=(2,)) as cluster:
        cluster.wait_listed(2, nodes=(0, 1))
        original = mesh_cluster.identity_path(cluster.nodes[1])
        copy = mesh_cluster.identity_path(cluster.nodes[2])
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(original, copy)
        cluster.start(2)
        mesh_cluster.wait_for(
            lambda: all(len(set(node_ids(cluster, i))) == 3 for i in range(3)),
            "the clone was never told apart", 30)
        assert copy.read_bytes() != original.read_bytes(), "the later copy keeps the original identity"
