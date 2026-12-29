"""Browser tests wait for a condition, not for a fixed number of milliseconds (#6390).

A fixed ``wait_for_timeout`` followed by a "has it moved" assertion passes on a quiet host and
fails when the page timer is delayed by load. Poll with ``wait_for_function``/``expect`` (a
bounded wait that ends as soon as the condition holds). The remaining fixed waits are the
negative "nothing changed" holds and settle delays listed here; the count per file may only
fall. If a new fixed wait is truly a negative hold, raise the entry in the commit with the reason.
"""
import pathlib
import re

TESTS = pathlib.Path(__file__).parent
ALLOWED = {
    "test_browser_journeys_wait_pump.py": 1,
    "test_live_pane_contract.py": 6,
    "test_major_browser_journeys_devices.py": 1,  # negative hold: a guest must NOT show the Receivers panel past its 2 s role gate (#5111)
    "test_major_browser_journeys_guest_daemon.py": 1,
    "test_major_browser_journeys_guest_smooth.py": 2,
    "test_major_browser_journeys_host_notice.py": 2,
    "test_major_browser_journeys_now_playing.py": 1,
    "test_major_browser_journeys_mesh_room.py": 1,  # hold: a poll must not repaint a wrong mesh state (#5914)
    "test_major_browser_journeys_panes.py": 1,
    "test_major_browser_journeys_requests.py": 5,
    "test_major_browser_journeys_settings.py": 1,
    # 250 ms steps of a bounded poll for the refused update requests, plus a 1.5 s settle for the
    # failed read to render (#3987).
    "test_major_browser_journeys_update.py": 2,
    "test_major_browser_journeys_local_refresh.py": 1,  # negative hold: a late resume must not show up (1.5 s)
    "test_major_browser_journeys_update_details.py": 2,  # negative holds: a ready/current update must not open the details unasked
    "test_major_browser_journeys_update_reload.py": 1,  # negative hold: no automatic install may arrive (1.5 s)
    "test_major_browser_journeys_update_search.py": 2,  # negative holds: no second refresh, and none over a typed list (2.5 s)
    "test_portal_local_listening_6382.py": 1,  # negative hold: a refused cross-origin source must stay unprocessed (#6382)
    "test_portal_guest_upload_smoke.py": 4,
    "test_portal_live_external.py": 2,
    "test_portal_queue_browser.py": 1,
    "test_pwa_browser.py": 2,
    "test_sender_companion.py": 1,
}


def fixed_waits(text: str) -> int:
    """Calls to ``wait_for_timeout``, however the call is spaced (``wait_for_timeout (100)``)."""
    return len(re.findall(r"wait_for_timeout\s*\(", text))


def test_counter_sees_a_spaced_or_wrapped_call():
    assert fixed_waits("page.wait_for_timeout(1)\npage.wait_for_timeout (2)\npage.wait_for_timeout\n(3)") == 3


def test_fixed_browser_waits_only_fall():
    over = []
    for path in sorted(TESTS.rglob("test_*.py")):
        if path.name == pathlib.Path(__file__).name:
            continue
        count = fixed_waits(path.read_text(encoding="utf-8"))
        if count > ALLOWED.get(path.name, 0):
            over.append(f"{path.name}: {count} fixed waits, allowed {ALLOWED.get(path.name, 0)}")
    assert not over, ("poll for the condition (wait_for_function/expect) instead of a fixed "
                      "wait_for_timeout; " + "; ".join(over))
