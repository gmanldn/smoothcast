"""In-app playback alert policy (#267, #543); the web toasts use it (#3360).

The GTK toast wiring these tests used to read (``cast_ui``/``preferences_ui``) was
deleted at the GTK cutover (#2007); the policy and the settings copy stay.
"""
from __future__ import annotations

import notifications


def test_policy_defaults_on_and_allow_lists_events():
    assert notifications.enabled({})
    assert notifications.enabled({"notifications": True})
    assert not notifications.enabled({"notifications": False})
    for event in notifications.EVENTS:
        assert notifications.should_notify({}, event, window_active=False)
        assert not notifications.should_notify({}, event, window_active=True)
    assert not notifications.should_notify({}, "unknown", window_active=False)
    assert not notifications.should_notify(
        {"notifications": False}, notifications.FINISHED, window_active=False)


def test_settings_explain_no_dock_badges():
    import settings_catalog
    assert any("never add a counter to the OS dock" in summary
               for _page, groups in settings_catalog.PREFERENCES for _group, summary in groups)
