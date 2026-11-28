from pathlib import Path

import portal
import recovery_view
from stream_watchdog import StreamWatchdog

SRC = Path(__file__).resolve().parents[1] / "src"


def test_web_front_page_has_live_recovery_banner():
    page = portal._page().decode()
    assert 'id="recoveryBanner"' in page and 'role="status"' in page
    assert "s.recovery" in page and "rb.textContent" in page  # textContent only, never innerHTML


def test_room_state_publishes_recovery_from_the_watchdog():
    source = (SRC / "cast_portal.py").read_text()
    assert '"recovery": recovery_view.view(' in source and "_stream_watchdog" in source


def test_payload_is_json_safe_and_hidden_when_healthy():
    import json
    v = recovery_view.view(StreamWatchdog().status())
    assert json.loads(json.dumps(v))["show"] is False
