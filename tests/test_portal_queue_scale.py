"""Web room status stays cheap and coherent with a 1,000-item shared queue (#462)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_portal import PortalRig, decode, login  # noqa: E402

ITEMS = 1000
CLIENTS = 32
# Generous per-request ceiling: catches accidental O(n^2) work, not CI jitter.
BUDGET_SECONDS = 2.0


def _queue():
    return [{"id": f"item{i:04d}", "title": f"Track {i}", "path": f"/m/{i}.mp3"}
            for i in range(ITEMS)]


def test_status_with_1000_items_is_ordered_and_fast_for_many_clients():
    rig = PortalRig(queue=_queue())
    try:
        cookies = []
        for n in range(CLIENTS):
            status, _data, cookie = login(rig, name=f"Guest{n}")
            assert status == 200
            cookies.append(cookie)

        def poll(cookie):
            started = time.perf_counter()
            status, body, _ = rig.request("GET", "/api/status", cookie=cookie)
            return status, decode(body), time.perf_counter() - started

        with ThreadPoolExecutor(max_workers=CLIENTS) as pool:
            results = list(pool.map(poll, cookies))

        expected = [f"item{i:04d}" for i in range(ITEMS)]
        for status, payload, elapsed in results:
            assert status == 200
            assert [row["id"] for row in payload["state"]["queue"]] == expected
            assert elapsed < BUDGET_SECONDS * 5
        # A single uncontended read stays well inside the budget.
        _status, _payload, elapsed = poll(cookies[0])
        assert elapsed < BUDGET_SECONDS
    finally:
        rig.close()


def test_remove_in_1000_item_room_queue_is_exact_and_bounded():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    import room_events
    import room_service
    from cast_portal_queue import portal_queue_id
    from test_portal_queue import QueueHost

    host = QueueHost(with_room_service=True)
    host.queue[:] = [f"/m/{i}.mp3" for i in range(ITEMS)]
    host._room_service = room_service.RoomService(
        queue_store=room_events.QueueStore(host.queue))
    revision = host._portal_observe_queue()
    target = host.queue[500]
    started = time.perf_counter()
    host._portal_queue_action("queue_remove", {
        "id": portal_queue_id(target), "queue_revision": revision})
    elapsed = time.perf_counter() - started

    assert elapsed < BUDGET_SECONDS
    assert len(host.queue) == ITEMS - 1
    assert target not in host.queue
    assert room_events.replay(host._room_service.queue.log).items == host.queue
