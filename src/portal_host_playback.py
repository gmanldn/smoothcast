"""Host-only playback preferences for the web Settings pane (#2094).

The desktop Playback menu offers a speed list and a sleep timer. The browser
gets the same two controls for the host session only: the choices are validated
here and then applied by the app owner through the desktop's own methods.
"""
from __future__ import annotations

SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
SLEEP_MINUTES = (0, 15, 30, 45, 60)


class PlaybackChoiceError(ValueError):
    """A refused request; the message is authored copy safe to show the host."""


def state(cfg: dict) -> dict:
    import time
    deadline = float(cfg.get("sleep_timer_deadline") or 0.0)
    left = max(0, int((deadline - time.time()) // 60) + 1) if deadline > time.time() else 0
    return {"speeds": list(SPEEDS), "speed": float(cfg.get("playback_speed") or 1.0),
            "sleep_choices": list(SLEEP_MINUTES), "sleep_minutes_left": left}


def apply(w, payload: dict) -> dict:
    """Run one playback operation on the app owner; returns the new state."""
    from portal_errors import PortalRequestError
    current = getattr(w, "_portal", None)
    key = payload.get("_portal_auth_key")
    if current is None or key is None or not current.server.session_key_is_host(key):
        raise PortalRequestError(403, "Only the host computer can change playback settings")
    op = payload.get("op")
    try:
        if op == "state":
            pass
        elif op == "speed_set":
            value = payload.get("speed")
            if type(value) not in (int, float) or not 0.05 <= value <= 40:
                raise PlaybackChoiceError("Choose a speed between 0.05x and 40x.")
            w._set_speed(float(value))
        elif op == "sleep_set":
            minutes = payload.get("minutes")
            if type(minutes) is not int or minutes not in SLEEP_MINUTES:
                raise PlaybackChoiceError("Choose Off, 15, 30, 45 or 60 minutes.")
            w._sleep_timer(minutes)
        else:
            raise PlaybackChoiceError("Unknown playback action.")
    except PlaybackChoiceError as exc:
        raise PortalRequestError(400, str(exc)) from exc
    return state(w.cfg)
