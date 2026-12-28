"""#3063 acceptance: web music folder import with an order review, in a real browser
against the served daemon (``sc_core_daemon``), as a web-only user.

Pick a folder (real directory chooser) -> the room proposes a natural track order and
skips non-audio -> the user moves a track and adds -> Up Next holds the reviewed order.
Cancel adds nothing. Reuses the daemon journey rig; opt-in with SMOOTHCAST_BROWSER_SMOKE=1.
"""
from __future__ import annotations

import os

import pytest

from test_web_journey_daemon import go, join, journey, until  # noqa: F401 - fixture; puts scripts/ on sys.path
import headless_e2e as e2e  # noqa: E402

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                                 reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")]

# Disk order 1, 10, 2 (lexicographic); the reviewed proposal must be natural: 1, 2, 10.
ALBUM = ("1 Alpha.wav", "10 Kappa.wav", "2 Beta.wav")


def _rows(page) -> list[str]:
    return [t.strip() for t in page.locator("#musicOrderList li > span").all_inner_texts()]


def _pick(page, folder) -> None:
    help_panel = page.locator("#queueHelp")
    if not help_panel.evaluate("el => el.open"):
        help_panel.locator("summary").first.click()
    with page.expect_file_chooser(timeout=10000) as chooser:
        page.locator("#musicFolderPick").click()
    chooser.value.set_files(str(folder))
    page.locator("#musicOrderReview").wait_for(state="visible", timeout=10000)


def _queue_titles(page) -> list[str]:
    text = page.locator("#queue").inner_text()  # Up Next itself, not the review box beside it
    return sorted((n for n in ("Alpha", "Beta", "Kappa") if n in text), key=text.index)


def test_music_folder_import_reviews_order_then_queues_it(journey):  # noqa: F811
    j = journey
    album = j.sandbox.media / "Album"
    album.mkdir(parents=True)
    for index, name in enumerate(ALBUM):
        e2e.tiny_wav(album / name, 1.0 + index / 10)
    (album / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0 not audio")

    ctx = j.browser.new_context(viewport={"width": 1280, "height": 900}, service_workers="block")
    host = j.open_page(ctx, "host")
    join(host, j.origin, e2e.PIN, "Host")
    go(host, "Queue")

    # Cancel first: the review closes and nothing reaches Up Next.
    _pick(host, album)
    assert until(lambda: len(_rows(host)) == 3, 15), host.locator("#musicOrderReview").inner_text()
    host.locator("#musicOrderCancel").click()
    host.locator("#musicOrderReview").wait_for(state="hidden", timeout=5000)
    assert _queue_titles(host) == [], "Cancel still queued tracks"

    # Review: natural order, the cover skipped and said so, nothing sent yet.
    _pick(host, album)
    assert until(lambda: len(_rows(host)) == 3, 15), host.locator("#musicOrderReview").inner_text()
    assert _rows(host) == ["Album / 1 Alpha.wav", "Album / 2 Beta.wav", "Album / 10 Kappa.wav"]
    status = host.locator("#musicOrderStatus").inner_text()
    assert "Proposed order for 3 tracks" in status and "Skipped 1" in status, status
    assert host.locator("#musicOrderAdd").inner_text() == "Add 3 tracks"
    assert _queue_titles(host) == [], "tracks were sent before the user confirmed the order"

    # Reorder: Kappa up one place, then add.
    host.locator("#musicOrderList button[aria-label='Move up 10 Kappa.wav']").click()
    assert _rows(host) == ["Album / 1 Alpha.wav", "Album / 10 Kappa.wav", "Album / 2 Beta.wav"]
    host.locator("#musicOrderAdd").click()
    host.locator("#musicOrderReview").wait_for(state="hidden", timeout=5000)

    assert until(lambda: len(_queue_titles(host)) == 3, 90, 1.0), \
        "Up Next never received the folder: " + host.locator("#queue").inner_text()[:400]
    assert _queue_titles(host) == ["Alpha", "Kappa", "Beta"], "Up Next lost the reviewed order"
    assert not j.problems, j.problems
