"""Generated, real served-browser cross-pane journeys (Refs #5914 #5107).

An Euler walk on the graph of ordered (k-1)-tuples exercises every distinct
ordered k-tuple exactly once. Batch the walk, not the assertions: every
transition is checked against the real DOM and independently modelled host.
This is navigation/state-preservation evidence, not proof of media decoding.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import permutations, product

import pytest

import ui_tokens
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, shown, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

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


def test_generated_journeys_cover_every_ordered_pair_and_triple_exactly_once():
    # Independently enumerate the required universe; fail on omissions or
    # duplicate counting, including at a batch boundary.
    for alphabet in (tuple("abcd"), PANES):
        assert len(alphabet) == len(set(alphabet))
        assert Counter(windows(covering_walk(alphabet, 2), 2)) == Counter(
            permutations(alphabet, 2))
        assert Counter(edge for batch in triple_batches(alphabet)
                       for edge in windows(batch, 3)) == Counter(
            permutations(alphabet, 3))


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


@pytest.mark.parametrize("viewport,state", [
    pytest.param(viewport, state, id=f"{viewport}-{state.lower()}")
    for viewport, state in product(VIEWPORTS, STATES)])
def test_every_directed_pane_pair_in_each_playback_state(browser, joined_room, viewport, state):
    room, guest = joined_room(browser, VIEWPORTS[viewport], state)
    try:
        run_walk(room, guest, covering_walk(PANES, 2), history=True)
    finally:
        guest.context.close()


@pytest.mark.parametrize("path", [
    pytest.param(path, id=f"triple-batch-{i:02d}")
    for i, path in enumerate(triple_batches(PANES), 1)])
def test_every_distinct_three_pane_journey_preserves_active_playback(browser, joined_room, path):
    room, guest = joined_room(browser, VIEWPORTS["desktop"], "PLAYING")
    try:
        run_walk(room, guest, path)
    finally:
        guest.context.close()


@pytest.mark.parametrize("viewport,detour", [
    pytest.param(viewport, detour, id=f"{viewport}-{detour}")
    for viewport, detour in product(VIEWPORTS, ("findPanel", "mediaPanel", "meshPanel"))])
def test_pause_detour_peer_queue_edit_and_resume(browser, joined_room, viewport, detour):
    """Two people, four features, real commands, no receiver traffic."""
    room, actor = joined_room(browser, VIEWPORTS[viewport], "PLAYING")
    peer = Guest(browser, room, "Queue editor", VIEWPORTS["desktop"])
    try:
        actor.open("homePanel")
        toggle = actor.page.locator('#playback [data-action="play_pause"]')
        toggle.filter(has_text="Pause").wait_for()
        toggle.click()
        wait_until(lambda: room.app.state == "PAUSED", "pause accepted", pump=actor.page)
        actor.page.locator("#state").filter(has_text="Paused").wait_for()
        actor.open(detour)
        check_pane(actor.page, detour)

        peer.open("queuePanel")
        peer.page.get_by_role("button", name=f"Remove {shown(TRACKS[2])} from Up Next").click()
        wait_until(lambda: room.app.queue == TRACKS[:2], "peer queue edit", pump=peer.page)
        assert room.app.now_playing == TRACKS[0] and room.app.state == "PAUSED"
        assert room.app.position == 123.0

        actor.open("queuePanel")
        actor.page.wait_for_function(
            "title => !document.querySelector('#queue').textContent.includes(title)",
            arg=shown(TRACKS[2]))
        actor.open("homePanel")
        actor.page.locator("#state").filter(has_text="Paused").wait_for()
        toggle.filter(has_text="Resume").wait_for()
        toggle.click()
        wait_until(lambda: room.app.state == "PLAYING", "resume accepted", pump=actor.page)
        peer.open("homePanel")
        peer.page.locator("#state").filter(has_text="Playing").wait_for()
        assert room.app.now_playing == TRACKS[0] and room.app.position == 123.0
        assert room.app.queue == TRACKS[:2]
        assert room.app.actions.count("play_pause") == 2
        assert room.app.scans == 0
        actor.assert_clean()
        peer.assert_clean()
    finally:
        peer.context.close()
        actor.context.close()
