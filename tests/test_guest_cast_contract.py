"""Guest cast contract (#7920): what must hold, and which parts are still goals.

Passing tests pin behaviour that exists today. ``GOAL`` tests state the product
requirement (instant start, queue at once, lazy mesh copy, reboot survival) and
are strict-xfail: when the feature lands the test XPASSes and must be promoted.
"""
import pytest

import portal_cast_upload
from test_headless_cast_upload import Port, served, upload  # noqa: F401 - shared daemon fixture

GOAL = pytest.mark.xfail(strict=True, reason="guest direct-cast goal, not built yet (#7920)")
NO_QUEUE_JOURNAL = pytest.mark.xfail(
    strict=True, reason="the daemon queue is memory-only: room_journal.py exists but is not wired into headless_portal")


def test_a_play_now_cast_names_the_item_with_the_guests_title_in_the_queue(served):  # noqa: F811
    path, payload = upload(served)
    served.server.dispatch("cast_upload", payload)
    status = served.host.status()
    assert [r["title"] for r in status["queue"]] == ["Holiday film"]
    assert status["title"] == "Holiday film"


def test_the_queued_guest_item_carries_a_duration_from_the_guests_file(served):  # noqa: F811
    # Rich metadata: today the row shows duration 0.0 until the host probes the upload.
    served.port_fake.GROWING_INPUTS = True
    path, payload = upload(served, early=True, duration=95.0)
    served.server.dispatch("cast_upload", payload)
    assert served.host.status()["queue"][0]["duration"] == 95.0


def test_the_same_upload_never_loads_twice(served):  # noqa: F811
    path, payload = upload(served)
    served.server.dispatch("cast_upload", payload)
    loads = len(served.port_fake.loaded)
    assert served.server.dispatch("cast_upload", payload) == portal_cast_upload.DUPLICATE_MESSAGE
    assert len(served.port_fake.loaded) == loads


def test_the_item_is_queued_with_its_title_before_any_bytes_arrive(served):  # noqa: F811
    # A guest presses Cast: the queue shows the item at once, before the upload finishes.
    path, payload = upload(served, early=True)
    served.host._portal_queue_announce(path, "Holiday film")
    assert "Holiday film" in str(served.host.status()["queue"])
    assert served.host._portal_queue_status()[-1]["playable"] is False
    served.host._portal_queue_unannounce(path)
    assert "Holiday film" not in str(served.host.status()["queue"])


@GOAL
def test_a_dead_background_copy_never_stops_playback(served):  # noqa: F811
    served.port_fake.GROWING_INPUTS = True
    path, payload = upload(served, early=True)
    payload["source"] = "browser_range"
    served.server.dispatch("cast_upload", payload)
    served.host._portal_copy_failed(path)  # not implemented yet
    assert served.host.now_playing == path


@NO_QUEUE_JOURNAL
def test_a_live_guest_cast_is_recovered_after_a_host_restart(served):  # noqa: F811
    served.port_fake.GROWING_INPUTS = True
    path, payload = upload(served, early=True)
    served.server.dispatch("cast_upload", payload)
    assert served.host.recover_cast_intent() == path  # not implemented yet
