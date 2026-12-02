"""Host-only speed and sleep-timer controls for the web Settings pane (#2094)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import portal_host_playback as hp
from portal_errors import PortalRequestError


class _Server:
    def __init__(self, host=True):
        self.host = host

    def session_key_is_host(self, key):
        return self.host


def _window(host=True):
    calls = []
    w = SimpleNamespace(cfg={}, _portal=SimpleNamespace(server=_Server(host)),
                        _set_speed=lambda v: calls.append(("speed", v)),
                        _sleep_timer=lambda m: calls.append(("sleep", m)))
    return w, calls


def _call(w, **payload):
    return hp.apply(w, {"_portal_auth_key": "k", **payload})


def test_speed_and_sleep_are_applied_through_the_desktop_methods():
    w, calls = _window()
    _call(w, op="speed_set", speed=1.5)
    _call(w, op="sleep_set", minutes=30)
    assert calls == [("speed", 1.5), ("sleep", 30)]
    assert _call(w, op="state")["speeds"] == list(hp.SPEEDS)


@pytest.mark.parametrize("payload", [
    {"op": "speed_set", "speed": 0}, {"op": "speed_set", "speed": 41}, {"op": "speed_set", "speed": "2"},
    {"op": "speed_set", "speed": True}, {"op": "sleep_set", "minutes": 20}, {"op": "sleep_set", "minutes": "15"},
    {"op": "sleep_set", "minutes": True}, {"op": "reboot"},
])
def test_bad_choices_are_refused_without_mutation(payload):
    w, calls = _window()
    with pytest.raises(PortalRequestError) as refused:
        _call(w, **payload)
    assert refused.value.status == 400 and calls == []


def test_guests_cannot_change_playback_settings():
    w, calls = _window(host=False)
    with pytest.raises(PortalRequestError) as denied:
        _call(w, op="sleep_set", minutes=15)
    assert denied.value.status == 403 and calls == []


def test_controls_are_served_in_the_settings_pane():
    import settings_catalog
    html = settings_catalog.web_overview_html()
    assert 'id="hostSpeed"' in html and 'id="hostSleep"' in html
