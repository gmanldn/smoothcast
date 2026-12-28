"""Exact and resumable copies between two real daemons (#9318).

The fault proxy holds A's answer at a chosen byte, so each fault lands at a
known point of the transfer. ``SC_MESH_SEED`` picks the file's contents.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import random
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_cluster

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux loopback aliases")]

SEED = int(os.environ.get("SC_MESH_SEED", "0"))
SIZE = 64 * 1024 * 1024
BLOCK = 1024 * 1024             # house_fetch.CHUNK
LINK = (1, 0)                   # B reading from A


OFFERED: set[str] = set()       # SHA-256 of every film A held in the running test


def seeded(path: Path, size: int = SIZE, seed: int = SEED) -> str:
    data = random.Random(seed).randbytes(size)
    path.write_bytes(data)
    OFFERED.add(digest := hashlib.sha256(data).hexdigest())
    return digest


def house(cluster) -> Path:
    replicas, = cluster.nodes[1].sandbox.root.glob("cache/*/replicas.sqlite3")
    return replicas.parent / "house"


def files(cluster, pattern: str = "*.mp4*") -> list[Path]:
    return sorted(house(cluster).glob(pattern)) if house(cluster).exists() else []


def copies(cluster) -> dict[str, str]:
    """Title -> stage of B's copy receipts, as the room publishes them."""
    time.sleep(0.5)                     # the room rate-limits status polls
    status, data, _ = cluster.nodes[1].client.request("GET", "/api/status")
    for _attempt in range(10):
        if status != 429:
            break
        time.sleep(1.0)
        status, data, _ = cluster.nodes[1].client.request("GET", "/api/status")
    assert status == 200, data
    return {row["title"]: row["stage"] for row in data["state"].get("library_copies", [])}


def stage_is(cluster, title: str, stage: str, timeout: float = 30.0) -> None:
    mesh_cluster.wait_for(lambda: copies(cluster).get(title) == stage,
                          f"{title} is {copies(cluster)}, not {stage}: {cluster.nodes[1].log()}", timeout)


def offer(cluster, path_name: str, title: str, size: int = SIZE, seed: int = SEED) -> str:
    """Put a film on A and wait until B's library has it; returns its SHA-256."""
    digest = seeded(cluster.nodes[0].share / path_name, size, seed)
    mesh_cluster.wait_for(lambda: title in {t for _o, t in cluster.shared_files(1)},
                          f"B never listed {title}", 40)
    return digest


def copy(cluster, title: str, again: bool = False) -> None:
    key, = {item for _origin, name, item in cluster.shared_items(1) if name == title}
    room = cluster.nodes[1].client
    _code, reply, _ = room.request("GET", "/api/status")
    state = reply.get("state", {})
    status, data, _ = room.request("POST", "/api/action", {
        "action": "queue_add_key", "key": key, "queue_revision": state.get("queue_revision", 0),
        "queue_command_id": f"copy-{key.replace(':', '-')}{'-again' if again else ''}"})
    assert status == 202, data


def finished(cluster, title: str, digest: str) -> None:
    stage_is(cluster, title, "ready", 60)
    got = {hashlib.sha256(path.read_bytes()).hexdigest() for path in files(cluster, "*.mp4")}
    assert digest in got and not files(cluster, "*.part*")


def held_at(cluster, fraction: float) -> int:
    """Stall A's answer there, and return how much B has safely written."""
    mesh_cluster.wait_for(lambda: cluster.proxy.sent[LINK] >= SIZE * fraction and files(cluster, "*.part")
                          and files(cluster, "*.part")[0].stat().st_size >= SIZE * fraction - 4 * BLOCK,
                          f"the copy never reached {fraction:.0%}", 30)
    return files(cluster, "*.part")[0].stat().st_size


@pytest.fixture
def cluster():
    OFFERED.clear()
    with mesh_cluster.Cluster(2, seed=SEED) as running:
        running.wait_listed(2)
        yield running
        # Whatever the test did, B lists nothing that differs from A's bytes.
        assert {hashlib.sha256(path.read_bytes()).hexdigest() for path in files(running, "*.mp4")} <= OFFERED


def test_a_copy_is_exact_and_listed_only_once_verified(cluster):
    digest = offer(cluster, "Alpha Film.mp4", "Alpha Film")
    cluster.proxy.stall(LINK, int(SIZE * 0.5))
    copy(cluster, "Alpha Film")
    held_at(cluster, 0.5)
    assert not files(cluster, "*.mp4") and copies(cluster)["Alpha Film"] == "copying"
    cluster.proxy.release(LINK)
    finished(cluster, "Alpha Film", digest)


@pytest.mark.parametrize("fraction", [0.3, 0.8])
def test_a_cut_link_resumes_where_it_stopped(cluster, fraction):
    digest = offer(cluster, "Alpha Film.mp4", "Alpha Film")
    cluster.proxy.stall(LINK, int(SIZE * fraction))
    copy(cluster, "Alpha Film")
    held_at(cluster, fraction)
    cluster.proxy.partition(0, 1)
    stage_is(cluster, "Alpha Film", "waiting")
    saved = files(cluster, "*.part")[0].stat().st_size
    before = cluster.proxy.sent[LINK]
    cluster.proxy.release(LINK)
    cluster.proxy.heal()
    finished(cluster, "Alpha Film", digest)
    assert cluster.proxy.sent[LINK] - before < SIZE - saved + BLOCK


def test_a_restarted_receiver_resumes_from_its_journal(cluster):
    digest = offer(cluster, "Alpha Film.mp4", "Alpha Film")
    cluster.proxy.stall(LINK, int(SIZE * 0.5))
    copy(cluster, "Alpha Film")
    held_at(cluster, 0.5)
    cluster.kill(1)
    saved = files(cluster, "*.part")[0].stat().st_size
    assert json.loads((house(cluster) / "pending-copies.json").read_text())
    cluster.proxy.release(LINK)
    before = cluster.proxy.sent[LINK]
    cluster.start(1)
    mesh_cluster.wait_for(lambda: files(cluster, "*.mp4"), "the copy was not resumed", 90)
    finished(cluster, "Alpha Film", digest)
    assert cluster.proxy.sent[LINK] - before < SIZE - saved + BLOCK


def test_a_vanished_holder_is_waited_for(cluster):
    digest = offer(cluster, "Alpha Film.mp4", "Alpha Film")
    cluster.proxy.stall(LINK, int(SIZE * 0.5))
    copy(cluster, "Alpha Film")
    held_at(cluster, 0.5)
    cluster.kill(0)
    cluster.proxy.release(LINK)
    stage_is(cluster, "Alpha Film", "waiting")
    assert files(cluster, "*.part") and not files(cluster, "*.mp4")
    cluster.start(0)
    finished(cluster, "Alpha Film", digest)


def test_a_block_damaged_in_transit_is_never_accepted(cluster):
    offer(cluster, "Alpha Film.mp4", "Alpha Film")
    cluster.proxy.corrupt(LINK, 10 * BLOCK)      # outside every window the content key samples
    copy(cluster, "Alpha Film")
    stage_is(cluster, "Alpha Film", "failed", 60)
    assert cluster.proxy.corrupted == 1 and files(cluster) == []


def test_damage_before_a_restart_is_still_caught_and_a_new_copy_is_exact(cluster):
    """The part on disk is damaged, and the resumed rest is not: the whole file is still checked."""
    digest = offer(cluster, "Alpha Film.mp4", "Alpha Film")
    cluster.proxy.corrupt(LINK, 10 * BLOCK)      # outside every window the content key samples
    cluster.proxy.stall(LINK, int(SIZE * 0.5))
    copy(cluster, "Alpha Film")
    held_at(cluster, 0.5)
    assert cluster.proxy.corrupted == 1
    cluster.kill(1)
    cluster.proxy.release(LINK)
    cluster.start(1)
    mesh_cluster.wait_for(lambda: not files(cluster), f"the damaged copy was kept: {files(cluster)}", 90)
    stage_is(cluster, "Alpha Film", "failed")
    copy(cluster, "Alpha Film", again=True)
    finished(cluster, "Alpha Film", digest)


def test_a_full_cache_never_evicts_the_unfinished_copy_or_its_journal(cluster):
    config = cluster.nodes[1].sandbox.root / "config"
    path, = config.glob("*/config.json")
    path.write_text(json.dumps({**json.loads(path.read_text()), "mesh_cache_gb": 0}))
    digest = offer(cluster, "Alpha Film.mp4", "Alpha Film")
    offer(cluster, "Bravo Film.mp4", "Bravo Film", 2 * BLOCK, SEED + 1)
    cluster.proxy.stall(LINK, int(SIZE * 0.5))
    copy(cluster, "Alpha Film")
    held_at(cluster, 0.5)
    copy(cluster, "Bravo Film")                  # completes and trims the cache to nothing
    stage_is(cluster, "Bravo Film", "ready")
    assert files(cluster, "*.part")
    wanted = json.loads((house(cluster) / "pending-copies.json").read_text())
    assert len(wanted) == 1, f"the unfinished copy left the journal: {wanted}"
    assert not [p for p in files(cluster, "*.mp4") if p.stat().st_size == SIZE]
    cluster.proxy.release(LINK)
    finished(cluster, "Alpha Film", digest)
