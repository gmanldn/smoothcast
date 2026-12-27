"""#9380 (server side): many people editing Up Next at once never diverges the queue.

Four clients run a seeded 300-action script against one journaled ``RoomService``
through ``command``; each keeps a ``room_store.Replica`` fed by the committed event
stream. Two go offline and return, and the server restarts mid-script. The browser
half (drag, touch, DOM order, long tasks) is not covered here.

``SMOOTHCAST_QUEUE_STRESS_SEEDS=30`` widens the run; ``SMOOTHCAST_STRESS_ARTIFACTS``
names where a failing seed and its client logs are kept.
"""
from __future__ import annotations

import json
import os
import random
import sys
import threading
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import headless_state
import room_service
import room_store as rs

CLIENTS, ACTIONS, BURST = 4, 300, 20
RESTART_BURST, CLEAR_BURST = 7, 11
OFFLINE = {1: range(2, 6), 3: range(5, 10)}  # client -> bursts spent disconnected
SEEDS = range(int(os.environ.get("SMOOTHCAST_QUEUE_STRESS_SEEDS") or 3))


class Client:
    """One person's screen. ``lossy`` is the deliberately broken merge."""

    def __init__(self, number: int, *, lossy: bool = False) -> None:
        self.number, self.lossy, self.log = number, lossy, []
        self.replica = rs.Replica()

    def catch_up(self, store: rs.RoomStore) -> None:
        events = store.events_since(self.replica.revision)
        self.log.append(["catch_up", self.replica.revision, [(e.seq, e.kind, e.item, e.index) for e in events]])
        if self.lossy:
            gone = {e.item for e in events if e.kind == rs.REMOVE}
            last_clear = max((e.seq for e in events if e.kind == rs.CLEAR), default=0)
            for number, event in enumerate(events):
                if event.kind == rs.ADD and event.seq > last_clear and event.item not in gone:
                    assert self.replica.ingest(events[:number])
                    self.replica.revision = event.seq  # the merge swallows this one event
                    events, self.lossy = events[number + 1:], False
                    break
        assert self.replica.ingest(events), f"client {self.number} saw a gap"


def boot(folder: Path):
    """A started daemon: a fresh room restored from what is on disk."""
    owner = SimpleNamespace(room=room_service.RoomService(), has_receiver=False)
    checkpoint = headless_state.QueueCheckpoint(owner, folder / "room-checkpoint.json")
    checkpoint.restore()
    return owner.room, checkpoint


def action(pick: random.Random, visible: list[str], films: list[str]) -> dict:
    """What a person might do next, judged from their own (possibly stale) screen."""
    roll = pick.random()
    if roll < 0.35 or not visible:
        # A quarter of adds are "play next": straight in behind the first row.
        return {"kind": "add", "item": pick.choice(films), "index": 1 if pick.random() < 0.25 else -1}
    if roll < 0.50:
        return {"kind": "remove", "item": pick.choice(visible)}
    item = pick.choice(visible)
    if roll < 0.75:  # a drag to anywhere
        return {"kind": "move", "item": item, "index": pick.randrange(len(visible))}
    step = pick.choice((-1, 1))  # a keyboard move
    return {"kind": "move", "item": item,
            "index": max(0, min(len(visible) - 1, visible.index(item) + step))}


def burst(room, clients, pick, films, number: int) -> list[tuple[dict, dict]]:
    """``BURST`` actions fired together by whoever is connected."""
    online = [c for c in clients if number not in OFFLINE.get(c.number, ())]
    plans = {c.number: [] for c in online}
    for step in range(BURST):
        client = online[step % len(online)]
        payload = action(pick, [item for item, _ in client.replica.queue], films)
        plans[client.number].append({**payload, "key": f"{number}:{step}"})
    if number == CLEAR_BURST:
        plans[online[0].number][0] = {"kind": "clear", "key": f"{number}:0"}
    results: list[tuple[dict, dict]] = []
    barrier = threading.Barrier(len(online))

    def person(client):
        barrier.wait()
        for payload in plans[client.number]:
            result = room.command(payload)
            client.log.append(["command", payload, result])
            results.append((payload, result))

    threads = [threading.Thread(target=person, args=(c,)) for c in online]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
        assert not thread.is_alive(), "a queue edit never answered"
    assert len(results) == BURST
    return results


def check(room, clients, number: int) -> None:
    server = [row["item"] for row in room.snapshot()["queue"]["items"]]
    assert len(server) == len(set(server)), "duplicate row in the server queue"
    for client in clients:
        if number in OFFLINE.get(client.number, ()):
            continue
        client.catch_up(room.queue)
        view = [item for item, _ in client.replica.queue]
        assert len(view) == len(set(view)), f"duplicate row on client {client.number}"
        assert view == server, f"client {client.number} diverged after burst {number}"


def run(folder: Path, seed: int, *, lossy: bool = False) -> set[str]:
    """Run one script; returns the kinds of edit the server acknowledged."""
    kinds: set[str] = set()
    pick = random.Random(seed)
    films = []
    for n in range(40):
        path = folder / f"film{n:02}.mp4"
        path.write_bytes(b"x")
        films.append(str(path))
    clients = [Client(n, lossy=lossy and n == 2) for n in range(CLIENTS)]
    room, checkpoint = boot(folder)
    try:
        for n, path in enumerate(films[:8]):
            assert room.command({"kind": "add", "key": f"seed:{n}", "item": path})["ok"]
        assert checkpoint.save()
        check(room, clients, -1)
        for number in range(ACTIONS // BURST):
            if number == RESTART_BURST:
                acknowledged = room.snapshot()["queue"]["items"]
                room, checkpoint = boot(folder)  # nothing is flushed for the old daemon
                assert room.snapshot()["queue"]["items"] == acknowledged, "a restart lost edits"
                for client in clients:  # a new server run: everyone reloads the whole queue
                    client.replica = rs.Replica()
                check(room, clients, number - 1)
            before = room.queue.revision
            results = burst(room, clients, pick, films, number)
            acked = Counter((p["kind"], p.get("item", "")) for p, r in results
                            if r["ok"] and not r["duplicate"])
            committed = Counter((e.kind, e.item) for e in room.queue.events_since(before))
            assert committed == acked, "acknowledged edits and committed events differ"
            check(room, clients, number)
            kinds.update(kind for kind, _ in acked)
            # A flaky connection redelivers an answered edit: no second effect.
            payload = next(p for p, r in results if r["ok"])
            revision = room.queue.revision
            assert room.command(payload)["duplicate"] and room.queue.revision == revision
    except BaseException:
        keep = Path(os.environ.get("SMOOTHCAST_STRESS_ARTIFACTS") or folder)
        keep.mkdir(parents=True, exist_ok=True)
        (keep / f"queue-stress-seed-{seed}.json").write_text(json.dumps(
            {"seed": seed, "clients": {c.number: c.log for c in clients}}), encoding="utf-8")
        raise
    return kinds


@pytest.mark.parametrize("seed", SEEDS)
def test_every_screen_matches_the_server_after_every_burst(tmp_path, seed):
    # A script that stopped exercising some edit would pass while proving nothing.
    assert run(tmp_path, seed) == {"add", "remove", "move", "clear"}


def test_a_merge_that_drops_one_event_fails_the_suite(tmp_path, monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_STRESS_ARTIFACTS", raising=False)
    with pytest.raises(AssertionError, match="client 2 diverged"):
        run(tmp_path, 0, lossy=True)
    saved = json.loads((tmp_path / "queue-stress-seed-0.json").read_text(encoding="utf-8"))
    assert saved["seed"] == 0 and saved["clients"]["2"]
