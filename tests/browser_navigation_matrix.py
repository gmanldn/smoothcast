"""Shared served-browser harness for cross-pane journey coverage."""
from __future__ import annotations

from collections import defaultdict
from itertools import permutations

import pytest
import ui_tokens
from browser_journeys import Guest, Room, chromium

PANES = tuple(sorted(row["web"] for row in ui_tokens.ROOM_SECTIONS
                     if row["web"] and row.get("web_nav", True)))
TRACKS = [f"/private/navigation-matrix/track{i}.mp3" for i in range(3)]
VIEWPORTS = {"desktop": (1280, 900), "phone": (390, 844)}
STATES = ("STOPPED", "PLAYING", "PAUSED")
READ_ONLY = {"settings_read", "host_playback", "host_folders"}
TRIPLE_BATCH = 48


def covering_walk(panes: tuple[str, ...], length: int) -> tuple[str, ...]:
    """Deterministic Euler trail: graph edges are distinct ordered journeys."""
    if not 2 <= length < len(panes) or len(set(panes)) != len(panes):
        raise ValueError("invalid journey alphabet or length")
    graph = defaultdict(list)
    for edge in permutations(panes, length):
        graph[edge[:-1]].append(edge[1:])
    for targets in graph.values():
        targets.reverse()
    stack = [tuple(panes[:length - 1])]
    reverse = []
    while stack:
        node = stack[-1]
        if graph[node]:
            stack.append(graph[node].pop())
        else:
            reverse.append(stack.pop())
    nodes = reverse[::-1]
    return nodes[0] + tuple(node[-1] for node in nodes[1:])


def windows(path, length):
    return (tuple(path[i:i + length]) for i in range(len(path) - length + 1))


def triple_batches(panes):
    walk = covering_walk(panes, 3)
    # Overlap by two panes so each edge is checked across every split.
    return tuple(walk[i:i + TRIPLE_BATCH + 2]
                 for i in range(0, len(walk) - 2, TRIPLE_BATCH))


@pytest.fixture(scope="module")
def browser():
    with chromium() as instance:
        yield instance


@pytest.fixture
def joined_room():
    rooms = []

    def start(browser, viewport, state):
        room = Room(TRACKS)
        rooms.append(room)
        if state != "STOPPED":
            room.app.now_playing = TRACKS[0]
            room.app.state = state
            room.app.position = 123.0
            room.app._changed()
        guest = Guest(browser, room, "Navigation matrix", viewport)
        guest.page.locator("#dashboard").wait_for(state="visible")
        if state != "STOPPED":
            guest.page.locator("#title").filter(has_text="track0.mp3").wait_for()
        return room, guest

    yield start
    for room in reversed(rooms):
        room.close()


def snapshot(room):
    with room.app._lock:
        state = room.app.status()
        return (tuple(room.app.queue), room.app.now_playing, room.app.state,
                room.app.position, room.app.volume, room.app.receiver,
                room.app.scans, state["session_id"], state["revision"],
                state["queue_revision"])


def check_pane(page, pane):
    page.wait_for_function(
        "pane => document.getElementById('dashboard').dataset.roomBlade === pane",
        arg=pane)
    state = page.evaluate("""() => {
        const dash = document.getElementById('dashboard');
        return {
            visible: [...dash.children].filter(e => e.tagName === 'SECTION' &&
                     getComputedStyle(e).display !== 'none' && e.getClientRects().length).map(e => e.id),
            current: [...dash.querySelectorAll(':scope > nav a[aria-current="page"]')]
                     .map(a => a.hash.slice(1)),
            width: document.documentElement.scrollWidth, inner: innerWidth
        };
    }""")
    assert state["visible"] == [pane], state
    assert state["current"] == [pane], state
    assert state["width"] <= state["inner"] + 1, state


def check_host(room, guest, before, cursor):
    assert snapshot(room) == before, "navigation changed playback, target or queue"
    assert set(room.app.actions[cursor:]) <= READ_ONLY, room.app.actions[cursor:]
    guest.assert_clean()


def run_walk(room, guest, path, *, history=False):
    page = guest.page
    nav = page.locator("#dashboard > nav a")
    served = nav.evaluate_all("links => links.map(a => a.hash.slice(1))")
    assert sorted(served) == list(PANES), served
    before, cursor = snapshot(room), len(room.app.actions)
    for i, pane in enumerate(path):
        try:
            guest.open(pane)
            check_pane(page, pane)
            check_host(room, guest, before, cursor)
        except Exception as exc:
            raise AssertionError(f"route step {i}, path={path[max(0, i-2):i+1]}") from exc
    if history:
        # Same-document browser history and real reload, rather than a mocked
        # location.hash setter. A navigation-only route must never replay media.
        page.go_back(wait_until="domcontentloaded")
        check_pane(page, path[-2])
        check_host(room, guest, before, cursor)
        page.go_forward(wait_until="domcontentloaded")
        check_pane(page, path[-1])
        check_host(room, guest, before, cursor)
        page.reload(wait_until="domcontentloaded")
        page.locator("#dashboard").wait_for(state="visible")
        check_pane(page, path[-1])
        check_host(room, guest, before, cursor)


