"""Fixture-backed Ring1 tests for native TV source normalisation (#8574)."""
import pytest
from external_native_source import normalise_native_status as norm

NOW = 1000.0
ENR = {"device_id": "tv1", "audience": "household", "expires_at": 2000.0}


def _go(raw, adapter="android_media_session", enr=ENR, now=NOW):
    return norm(raw, adapter=adapter, device_id="tv1", enrollment=enr, now=now)


def _raw(**kw):
    base = {"observed_at": 995.0, "appName": "Netflix", "title": "Example Film",
            "duration": 5400, "position": 60, "artworkUrl": "https://img.example.com/a.jpg"}
    base.update(kw)
    return base


def test_authorised_metadata_is_read_only():
    r = _go(_raw())
    assert (r["title"], r["app"], r["position"], r["duration"]) == ("Example Film", "Netflix", 60.0, 5400.0)
    assert r["art"] == "https://img.example.com/a.jpg"
    assert not (r["can_pause"] or r["can_seek"] or r["can_stop"])


def test_bravia_fixture():
    r = _go({"observed_at": 999, "appTitle": "BBC iPlayer", "programTitle": "Example Show",
             "durationSec": 1800}, adapter="bravia_pro_rest")
    assert r["title"] == "Example Show" and r["duration"] == 1800.0 and r["position"] is None


def test_unsupported_adapter_and_malformed():
    assert _go(_raw(), adapter="apple_mediaremote") is None
    assert _go("junk") is None and _go(_raw(appName=7)) is None
    assert _go(_raw(observed_at="x")) is None


@pytest.mark.parametrize("enr", [None, {**ENR, "revoked": True}, {**ENR, "expires_at": 999.0},
                                 {**ENR, "device_id": "other"}, {**ENR, "audience": "guest"}])
def test_revoked_expired_or_unenrolled(enr):
    assert _go(_raw(), enr=enr) is None


def test_stale_report_dropped():
    assert _go(_raw(), now=1100.0) is None


@pytest.mark.parametrize("title", ["12", "Channel 4", "HDMI 1", "0:42:10", "Netflix", None])
def test_app_only_no_false_title(title):
    raw = _raw(title=title) if title else {k: v for k, v in _raw().items() if k != "title"}
    r = _go(raw)
    assert r["app"] == "Netflix" and "title" not in r and r["playback_confirmed"] is False


def test_bad_art_and_position():
    r = _go(_raw(artworkUrl="http://10.0.0.5/a.jpg", position=9999, duration=100))
    assert r["art"] is None and r["position"] is None


@pytest.mark.parametrize("overrides", [
    {"audience": []}, {"revoked": "true"}, {"expires_at": float("inf")},
    {"expires_at": True}, {"expires_at": 10**400},
])
def test_malformed_consent_never_publishes_native_playback(overrides):
    assert _go(_raw(observed_at=0), enr={**ENR, **overrides}, now=0) is None


def test_malformed_adapter_or_observation_clock_is_rejected():
    assert _go(_raw(), adapter=[]) is None
    assert _go(_raw(observed_at=10**400)) is None
    assert _go(_raw(), now=float("nan")) is None


@pytest.mark.parametrize("state", [None, "UNKNOWN", "playing", [], True, 3])
def test_reported_iplayer_title_alone_is_not_playback_confirmation(state):
    r = _go(_raw(appName="BBC iPlayer", title="Example Show", playback_state=state))
    assert r["title"] == "Example Show"
    assert r["playback_state"] == "UNKNOWN"
    assert r["playback_confirmed"] is False


@pytest.mark.parametrize("state, confirmed", [("PLAYING", True), ("PAUSED", True), ("BUFFERING", False)])
def test_explicit_adapter_playback_state_is_independent_of_title(state, confirmed):
    for title in ("Example Show", None):
        r = _go(_raw(appName="BBC iPlayer", title=title, playback_state=state))
        assert r["playback_state"] == state
        assert r["playback_confirmed"] is confirmed
        assert ("title" in r) is (title is not None)
        assert not any(r[key] for key in ("can_pause", "can_seek", "can_stop"))


@pytest.mark.parametrize("state", ["IDLE", "STOPPED"])
def test_inactive_native_session_discards_previous_metadata(state):
    r = _go(_raw(appName="BBC iPlayer", playback_state=state))
    assert r["app"] == "BBC iPlayer" and r["playback_state"] == state
    assert r["playback_confirmed"] is False
    assert not {"title", "art", "duration", "position"} & r.keys()


def test_bravia_unsupported_playback_state_does_not_invent_playing():
    r = _go({"observed_at": 999, "appTitle": "BBC iPlayer", "programTitle": "Example Show",
             "durationSec": 1800}, adapter="bravia_pro_rest")
    assert r["title"] == "Example Show" and r["playback_state"] == "UNKNOWN"
    assert r["playback_confirmed"] is False
