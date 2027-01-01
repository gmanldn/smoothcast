"""Preparing a song for karaoke from Up Next, in a real browser with the real owner of the work (#10196)."""
from __future__ import annotations

import os

import pytest

import karaoke_prepare
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium
from test_karaoke_preparation import _Room as Work, _placed, _song

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]
WIDTHS = [(390, 844), (1280, 800)]
CALLS = "performance.getEntriesByType('resource').filter(r=>r.name.includes('/api/screens/preparation')).length"

CLOCK = "performance.now()"


@pytest.fixture
def work(tmp_path):
    """The preparation with a model process that waits for the test."""
    work = Work(tmp_path)
    yield work
    work.closing.set()
    work.let.set()


@pytest.fixture
def room(tmp_path, work):
    room = Room([_song(tmp_path, "First song.mp3"), _song(tmp_path, "Second song.mp3")])
    room.app.cfg = {}  # the host's settings as they come: screens may play what is in the queue
    room.server.preparer = work.start(changed=room.app._changed)
    room.server.sung = room.server.preparer.sung
    yield room
    room.close()


def _row(page, name):
    row = page.locator("#queue [data-queue-id]", has_text=name)
    row.wait_for()
    return row


def _press(row, label):
    row.hover()  # the song's details open beside the pointer, as they do for the transcript
    row.get_by_role("button", name=label + ":").click()


def _fits(page):
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert page.evaluate("[...document.querySelectorAll('.queue-sing')].every(l=>l.scrollWidth<=l.clientWidth)")


@pytest.mark.parametrize("size", WIDTHS)
def test_the_host_prepares_songs_from_the_queue_and_is_told_once(room, work, size, tmp_path):
    with chromium() as browser:
        host = Guest(browser, room, "Host", size)
        host.open("queuePanel")
        page = host.page
        first, second = _row(page, "First song"), _row(page, "Second song")
        assert page.locator(".queue-sing").count() == 0  # nothing of it until somebody asks
        _press(first, "Prepare for karaoke")
        first.locator(".queue-sing", has_text="Karaoke: taking the voice out of the music… ").wait_for()
        _press(second, "Prepare for karaoke")
        second.locator(".queue-sing", has_text="Karaoke: waiting. Songs before this one: 1.").wait_for()
        _fits(page)
        if os.environ.get("KARAOKE_SHOTS"):
            page.screenshot(path=f"{os.environ['KARAOKE_SHOTS']}/queue-{size[0]}.png")
        _press(second, "Cancel karaoke preparation")
        second.locator(".queue-sing").wait_for(state="hidden")
        second.get_by_role("button", name="Prepare for karaoke:", include_hidden=True).wait_for(state="attached")
        work.let.set()
        page.locator("#toastRegion .toast", has_text="Ready for karaoke: First song").wait_for()
        first.locator(".muted", has_text="Ready for karaoke").first.wait_for()
        first.locator(".queue-sing").wait_for(state="hidden")
        assert "Ready for karaoke" not in second.inner_text()
        page.reload()
        _row(page, "First song").locator(".muted", has_text="Ready for karaoke").first.wait_for()
        page.wait_for_function(f"()=>{CALLS}>=1")
        again = Guest(browser, room, "Second tab", size)
        again.page.wait_for_function(f"()=>{CALLS}>=1")
        assert page.locator("#toastRegion .toast").count() == again.page.locator("#toastRegion .toast").count() == 0
        # Longer than one step of its own polling later, nothing more was asked.
        before, polls = page.evaluate(CALLS), page.evaluate(CLOCK)
        page.wait_for_function(f"since=>{CLOCK}-since>2600", arg=polls)
        assert page.evaluate(CALLS) == before
        host.assert_clean()


def test_a_song_that_cannot_be_prepared_says_why_and_can_be_tried_again(room, work):
    with chromium() as browser:
        host = Guest(browser, room, "Host", WIDTHS[0])
        host.open("queuePanel")
        row = _row(host.page, "First song")
        work.result = {**work.result, "placed": _placed(-6, -6, -6)}  # other words than those sung
        work.let.set()
        _press(row, "Prepare for karaoke")
        row.locator(".queue-sing", has_text="Not ready for karaoke: the words found do not fit").wait_for()
        gone = _row(host.page, "Second song")
        os.unlink(room.app.queue[1])
        room.server.preparer.start([room.app.queue[1]])
        host.page.reload()
        gone.locator(".queue-sing", has_text="Not ready for karaoke: The song's file is no longer where it was.").wait_for()
        row.get_by_role("button", name="Prepare for karaoke:", include_hidden=True).wait_for(state="attached")
        _fits(host.page)
        host.assert_clean()


def test_the_download_is_explained_before_it_is_offered(room, work, monkeypatch):
    (work.models / "ready").unlink()
    owner = room.server.preparer
    orders = []
    monkeypatch.setattr(owner, "install", lambda: orders.append("install") or setattr(owner, "_installing", True) or True)
    with chromium() as browser:
        host = Guest(browser, room, "Host", WIDTHS[0])
        host.open("queuePanel")
        row = _row(host.page, "First song")
        _press(row, "Prepare for karaoke")
        line = row.locator(".queue-sing")
        line.wait_for()
        assert f"one-time download of about {karaoke_prepare.DOWNLOAD_MB} MB" in line.inner_text()
        assert "MIT licence" in line.inner_text() and orders == []
        _press(row, "Download and prepare")
        row.locator(".queue-sing", has_text="Karaoke: downloading what is needed").wait_for()
        assert orders == ["install"] and owner.overview() == {room.app.queue[0]: {"state": "waiting", "ahead": 0}}
        host.assert_clean()


def test_a_guest_reads_only_that_a_song_is_ready(room, work, monkeypatch):
    monkeypatch.setattr(room.server, "is_host_client", lambda client: False)
    room.server.preparer.start(room.app.queue[1:])
    work.let.set()
    with chromium() as browser:
        guest = Guest(browser, room, "Guest", WIDTHS[0])
        guest.open("queuePanel")
        row = _row(guest.page, "Second song")
        row.locator(".muted", has_text="Ready for karaoke").first.wait_for()
        row.hover()
        assert guest.page.get_by_role("button", name="karaoke", include_hidden=True).filter(visible=True).count() == 0
        assert guest.page.evaluate(CALLS) == 0
        assert guest.page.locator("#toastRegion .toast").count() == 0
        guest.assert_clean()
