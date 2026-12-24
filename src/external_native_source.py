"""Read-only, capability-gated normalisation of native TV source metadata (#8574).

Pure: no I/O, no clock, no observer loop. A device adapter hands raw status plus
an explicit enrollment; the result feeds the existing ExternalPlayback model.
Never grants control, never invents a title, never outlives revocation/expiry.
"""
from __future__ import annotations

import math
import re

from external_identity import _sender_media_title

# Only fields each adapter is known to expose; consumer models may expose less.
ADAPTERS = {
    "bravia_pro_rest": {"title": ("title", "programTitle"), "app": ("appTitle",),
                        "duration": ("durationSec",), "position": ()},
    "android_media_session": {"title": ("title",), "app": ("appName",),
                              "duration": ("duration",), "position": ("position",)},
}
_REPORTED_STATES = frozenset({"PLAYING", "PAUSED", "BUFFERING", "IDLE", "STOPPED"})
MAX_AGE = 15.0  # seconds a report may be older than "now" before it is stale
_COUNTER = re.compile(r"[\d\s.,:/#-]+|(?:ch|channel|input|hdmi)\s*\d+", re.I)


def _seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _enrolled(enrollment, device_id, now):
    if not isinstance(enrollment, dict) or enrollment.get("device_id") != device_id:
        return False
    expires = _seconds(enrollment.get("expires_at"))
    return (enrollment.get("revoked", False) is False
            and enrollment.get("audience") in ("household", "host")
            and expires is not None and now < expires)


def normalise_native_status(raw, *, adapter, device_id, enrollment, now):
    """Return a read-only record, an app-only record, or None.

    None for unsupported adapters, unenrolled/revoked/expired devices, stale or
    malformed reports. Control flags are always False. The trusted adapter
    may supply a normalised playback_state from explicit native status only;
    absent or unsupported state is UNKNOWN, not evidence of active playback.
    """
    now = _seconds(now)
    spec = ADAPTERS.get(adapter) if isinstance(adapter, str) else None
    if now is None or spec is None or not isinstance(raw, dict) or not _enrolled(enrollment, device_id, now):
        return None
    seen = _seconds(raw.get("observed_at"))
    if seen is None or not 0 <= now - seen <= MAX_AGE:
        return None  # no stale artwork, clock or title
    def pick(keys):
        return next((raw[k] for k in keys if isinstance(raw.get(k), str) and raw[k].strip()), None)

    app = pick(spec["app"])
    if app is None or len(app) > 80 or not app.isprintable():
        return None
    reported = raw.get("playback_state")
    state = reported if isinstance(reported, str) and reported in _REPORTED_STATES else "UNKNOWN"
    record = {"app": app.strip(), "provenance": "native", "device_id": device_id,
              "can_pause": False, "can_seek": False, "can_stop": False,
              "playback_state": state, "playback_confirmed": state in ("PLAYING", "PAUSED")}
    if state in ("IDLE", "STOPPED"):
        return record  # native source explicitly inactive; discard stale media fields
    title = pick(spec["title"])
    if title is not None and (_COUNTER.fullmatch(title.strip())
                              or _sender_media_title({"title": title, "display_name": app}) is None):
        title = None
    if title is None:
        return record  # app-only presence, no false title
    from headless_external import _public_https
    record["title"] = title.strip()
    record["art"] = _public_https(raw.get("artworkUrl"))
    duration = next((d for d in (_seconds(raw.get(k)) for k in spec["duration"]) if d), None)
    position = next((p for p in (_seconds(raw.get(k)) for k in spec["position"]) if p is not None), None)
    record["duration"] = duration
    record["position"] = position if duration is None or position is None or position <= duration else None
    return record
