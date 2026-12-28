"""One computer updates while another plays from it (#9323).

Real daemons on loopback behind the fault proxy. The updating computer runs the real
gate: ``portal_update_runner.attach_daemon``, ``PersistentStageRunner`` and the owner's
shutdown reservation. Only the candidate is pretend (a file in the sandbox makes it
"ready"), and the test plays the supervisor: it starts the daemon again after its exit.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import media_activity
import mesh_cluster
import test_mesh_play_end_to_end as play
from test_mesh_play_end_to_end import film  # noqa: F401 - the module's fixture

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux loopback aliases")]

SEED = int(os.environ.get("SC_MESH_SEED", "0"))
READY, ASKED = "update-ready", "update-asked.jsonl"
HOOK = '''
import os, threading, time
import portal_update_runner, portal_persistent_update, version
here = os.getcwd()
attach = portal_update_runner.attach_daemon
if os.path.exists("pretend-version"):
    version.__version__ = open("pretend-version").read()

class Candidate:
    channel, tip = "develop", None
    def snapshot(self):
        return {"state": "available" if self.tip else "current", "restart_scope": "core"}
    def check(self):
        self.tip = "c" * 40 if os.path.exists(os.path.join(here, "update-ready")) else None
        return self.snapshot()

def build(cfg, *, root, busy, quit_app, idle_only, page_open):
    runner = portal_persistent_update.PersistentStageRunner(
        Candidate(), lambda: True, bounce=lambda tip: True, busy=busy, quit_app=quit_app,
        restart_required=lambda tip: True, min_uptime=0)
    def ask():
        while True:
            runner.check()
            if runner.runner.tip:
                with open(os.path.join(here, "update-asked.jsonl"), "a") as out:
                    out.write(json.dumps([time.monotonic(), runner._refuse.reason]) + "\\n")
            time.sleep(0.1)
    threading.Thread(target=ask, daemon=True).start()
    return runner

portal_update_runner.attach_daemon = lambda hosted, owner, stop, env: attach(
    hosted, owner, stop, {}, root=here, build=build)
import sc_core_daemon
'''


@pytest.fixture(autouse=True)
def updating_daemon(monkeypatch):
    before, after = mesh_cluster.DRIVER.rsplit("import sc_core_daemon\n", 1)
    monkeypatch.setattr(mesh_cluster, "DRIVER", before + HOOK + after)


def begin(cluster, film: Path) -> None:  # noqa: F811
    """A plays B's film, and its own house copy is already over: only small reads are left."""
    receiver = cluster.nodes[0].receiver
    receiver.follow_live, receiver.fetch_timeout = True, 10.0
    cluster.wait_listed(2)
    cluster.add_file(1, film)
    mesh_cluster.wait_for(lambda: cluster.shared_items(0), "A never listed the film", 40)
    try:
        play.playing(cluster, play.cast(cluster), 120)  # start time is #9319's subject, not this file's
    except AssertionError as late:
        raise AssertionError(f"{late}: {play.why(cluster)}") from late
    mesh_cluster.wait_for(lambda: list(cluster.nodes[0].sandbox.root.glob("cache/*/house/*.mp4")),
                          "the house copy never finished", 30)


def offer_update(cluster, node: int) -> None:
    (cluster.nodes[node].sandbox.root / READY).touch()
    mesh_cluster.wait_for(lambda: asked(cluster, node), "the updater never asked", 10)


def asked(cluster, node: int) -> list:
    """``[monotonic, why it was refused or None]`` for every time the updater asked."""
    path = cluster.nodes[node].sandbox.root / ASKED
    lines = path.read_text().splitlines() if path.exists() else []
    return [json.loads(line) for line in lines]


def up(cluster, node: int) -> bool:
    return cluster.nodes[node].proc.poll() is None


def updated(cluster, node: int, within: float) -> float:
    """The daemon left by itself; start its successor. Returns how long it took to leave."""
    since = time.monotonic()
    mesh_cluster.wait_for(lambda: not up(cluster, node), f"never updated: {asked(cluster, node)[-1:]}", within)
    took = time.monotonic() - since
    assert cluster.nodes[node].proc.returncode == 0, cluster.nodes[node].log()
    (cluster.nodes[node].sandbox.root / READY).unlink()
    cluster.start(node)
    room = cluster.nodes[node].client           # the room answers a moment before its mesh does
    mesh_cluster.wait_for(lambda: room.request("GET", "/api/mesh")[0] == 200,
                          f"its mesh never came back: {cluster.nodes[node].log()}", 30)
    return took


def watched_throughout(cluster, node: int, seconds: float) -> None:
    """The film goes on, from its first LOAD, and every answer to the updater is "busy"."""
    count, until = len(play.segments(cluster)), time.monotonic() + seconds
    while time.monotonic() < until:
        # None is the updater's go-ahead; the daemon stops serving a moment before it exits.
        assert up(cluster, node) and [None] not in [row[1:] for row in asked(cluster, node)], \
            f"it restarted under the film: {asked(cluster, node)[-3:]}"
        assert play.state(cluster)["state"] == "PLAYING", play.why(cluster)
    assert len(play.segments(cluster)) >= count + int(seconds / play.SEGMENT_S) - 2, "the film stalled"
    assert play.loads(cluster) == 1
    assert {why for _at, why in asked(cluster, node)} <= {"prepare_busy", "admission_busy"}


def test_the_holder_updates_only_after_the_film_ends(film):  # noqa: F811
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        begin(cluster, film)
        copied = time.monotonic()
        # Past the hold the finished copy leaves behind, only the film itself keeps B.
        mesh_cluster.wait_for(lambda: time.monotonic() > copied + media_activity.LINGER_SECONDS,
                              "time stopped", media_activity.LINGER_SECONDS + 5)
        offer_update(cluster, 1)
        watched_throughout(cluster, 1, 15)
        cluster.proxy.partition(0, 1)       # the viewer vanishes without a word
        took = updated(cluster, 1, media_activity.LINGER_SECONDS + 15)
        print(f"updated {took:.1f} s after the viewer vanished")
        cluster.proxy.heal()
        cluster.wait_listed(2, timeout=40)
        assert up(cluster, 0) and up(cluster, 1)


def test_the_player_updates_only_after_its_film_ends(film):  # noqa: F811
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        begin(cluster, film)
        offer_update(cluster, 0)
        watched_throughout(cluster, 0, 10)
        cluster.nodes[0].client.action("stop")      # A may leave before it answers another question
        updated(cluster, 0, media_activity.LINGER_SECONDS + 15)
        cluster.wait_listed(2, timeout=40)
        assert play.loads(cluster) == 1     # the updated player did not start the film again


def test_an_updated_computer_plays_from_one_that_is_not_yet(film):  # noqa: F811
    with mesh_cluster.Cluster(2, seed=SEED, deferred=(1,)) as cluster:
        (cluster.nodes[1].sandbox.root / "pretend-version").write_text("2.8.1")
        cluster.start(1)
        cluster.wait_listed(2)
        versions = {row.get("version") for row in cluster.status(0)["nodes"]}
        assert "2.8.1" in versions and len(versions) == 2, versions
        begin(cluster, film)
        play.stop(cluster, play.decoder(cluster))
