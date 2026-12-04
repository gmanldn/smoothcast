"""In-page notification toasts (#3360): playback finished, error and receiver lost."""
from __future__ import annotations

import notifications
import portal
import portal_toasts as t
import state_labels


def test_transitions_follow_the_shared_state_vocabulary():
    play, ready = state_labels.present("PLAYING").label, state_labels.present("IDLE").label
    err, off = state_labels.present("ERROR").label, state_labels.present("OFFLINE").label
    assert t.transition(play, ready) == ("info", "Playback finished")
    assert t.transition(play, err) == ("error", notifications.event_title(notifications.ERROR))
    assert t.transition(play, off) == ("warn", notifications.event_title(notifications.DEVICE_LOST))
    assert t.transition(ready, err) == ("error", err)       # failure to start still alerts
    assert t.transition(ready, ready) is None
    assert t.transition(ready, play) is None and t.transition("—", ready) is None
    assert t.transition(err, err) is None                   # no repeat for an unchanged state


def test_panel_is_accessible_bounded_and_never_uses_os_notifications():
    html = t.panel_html()
    assert 'id="toastRegion"' in html and 'role="status"' in html and 'aria-live="polite"' in html
    assert "Notification(" not in html and "requestPermission" not in html   # in-app only
    assert "prefers-reduced-motion" in html and f"MAX={t.MAX_TOASTS}" in html.replace(" ", "")
    for label in (state_labels.present(k).label for k in ("PLAYING", "IDLE", "ERROR", "OFFLINE")):
        assert label in html


def test_page_serves_the_toast_region():
    assert 'id="toastRegion"' in portal._HTML
