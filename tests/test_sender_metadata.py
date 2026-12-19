"""Hermetic sender lease tests: no browser permissions or network."""
import pytest

from sender_metadata import BIND_TTL, LEVEL_TTL, REPORT_TTL, SenderMetadataBridge, mirror_key


def sample(**changes):
    return {"title": "Example Film (2020)", "duration": 5400, "position": 120,
            "paused": False, "rate": 1, **changes}


def test_sender_session_fence_replay_expiry_and_source_clock():
    now = [100.0]
    bridge = SenderMetadataBridge(lambda: now[0])
    key = mirror_key("tv", {"display_name": "Chrome Mirroring", "app_id": "mirror",
                            "receiver_session_id": "session-a"})
    assert key is not None
    token = bridge.bind(key)
    assert bridge.accept(token, key, 0, sample())
    now[0] += 2
    assert bridge.view(key)["position"] == 122
    assert not bridge.accept(token, key, 0, sample(position=999))
    assert not bridge.accept(token, ("other",), 1, sample())
    assert bridge.accept(token, key, 1, sample(position=122, paused=True))
    now[0] += 2
    assert bridge.view(key)["position"] == 122
    now[0] += REPORT_TTL
    assert bridge.view(key) is None
    assert not bridge.accept(token, key, 2, sample())
    assert bridge.reconcile(key)
    new = bridge.bind(key)
    assert new != token and not bridge.accept(token, key, 2, sample())
    assert bridge.accept(new, key, 0, sample())
    assert bridge.reconcile(("other",))
    assert bridge.view(key) is None


def test_invalid_sender_report_cannot_replace_valid_observation():
    bridge = SenderMetadataBridge(lambda: 100.0)
    key = ("tv", "mirror", "session-a", 1, None)
    token = bridge.bind(key)
    assert bridge.accept(token, key, 0, sample())
    for changes in ({"duration": float("inf")}, {"position": 6000}, {"rate": True},
                    {"title": "https://private.example/video"}, {"paused": 1},
                    {"source_url": "https://private.example/video"},
                    {"title": "Chrome tab casting"}, {"duration": -1}):
        assert not bridge.accept(token, key, 1, sample(**changes))
    assert not bridge.accept("é" * len(token), key, 1, sample())
    assert bridge.view(key)["title"] == "Example Film (2020)"
    assert bridge.accept(token, key, 1, sample(duration=None, position=None))
    assert bridge.view(key)["duration"] is None


def test_mirror_requires_real_session_identity():
    assert mirror_key("tv", {"display_name": "Chrome Mirroring", "app_id": "mirror"}) is None
    assert mirror_key("tv", {"display_name": "YouTube", "app_id": "app",
                             "media_session_id": 1}) is None
    assert mirror_key("tv", {"display_name": "Chrome Mirroring", "app_id": "mirror",
                             "media_session_id": 1}) is not None


@pytest.mark.parametrize("changes", [
    {"title": " "}, {"title": "x" * 201}, {"title": "a\nb"},
    {"duration": True}, {"duration": float("nan")}, {"duration": 604801},
    {"position": -1}, {"position": float("inf")}, {"rate": 0}, {"rate": 4.01},
    {"paused": "false"}, {"title": None, "duration": None, "position": None},
])
def test_invalid_report_does_not_refresh_lease_or_consume_sequence(changes):
    now = [0.0]
    bridge = SenderMetadataBridge(lambda: now[0])
    key = ("tv", "mirror", "app-session", None, None)
    token = bridge.bind(key)
    assert bridge.accept(token, key, 0, sample())
    now[0] = REPORT_TTL - 1
    assert not bridge.accept(token, key, 1, sample(**changes))
    now[0] = REPORT_TTL
    assert bridge.view(key) is None
    assert not bridge.accept(token, key, 1, sample())


def test_unreported_binding_expires_and_rebinding_revokes_old_grant():
    now = [0.0]
    bridge = SenderMetadataBridge(lambda: now[0])
    key = ("tv", "mirror", "session", None, None)
    first = bridge.bind(key)
    now[0] = BIND_TTL
    assert not bridge.accept(first, key, 0, sample())
    second = bridge.bind(key)
    assert not bridge.accept(first, key, 0, sample())
    assert bridge.accept(second, key, 0, sample())
    assert bridge.revoke()
    assert bridge.view(key) is None
    assert not bridge.accept(second, key, 1, sample())


@pytest.mark.parametrize("rate", [0.5, 1.0, 2.0, 4.0])
def test_sender_clock_respects_rate_pause_and_end_boundary(rate):
    now = [0.0]
    bridge = SenderMetadataBridge(lambda: now[0])
    key = ("tv", "mirror", "session", None, None)
    token = bridge.bind(key)
    assert bridge.accept(token, key, 0, sample(duration=125, position=120, rate=rate))
    now[0] = 2
    assert bridge.view(key)["position"] == min(125, 120 + 2 * rate)
    now[0] = 9
    assert bridge.view(key)["position"] == min(125, 120 + 9 * rate)
    assert bridge.accept(token, key, 1, sample(position=100, paused=True, rate=rate))
    now[0] = 11
    assert bridge.view(key)["position"] == 100


def test_optional_estimated_levels_are_independent_bounded_and_expire_before_metadata():
    now = [10.0]
    bridge = SenderMetadataBridge(lambda: now[0])
    key = ("tv", "mirror", "session", None, None)
    token = bridge.bind(key)
    levels = {"l": -12, "r": -30, "peak_l": -0.5, "peak_r": -20}
    assert bridge.accept(token, key, 0, sample(levels=levels))
    got = bridge.view(key)["levels"]
    assert got == {**levels, "floor": -60, "clip": True, "clip_l": True,
                   "clip_r": False, "provenance": "sender_estimate"}
    got["l"] = 0
    assert bridge.view(key)["levels"]["l"] == -12
    for bad in ({**levels, "l": True}, {**levels, "peak_l": -20},
                {**levels, "r": float("nan")}, {**levels, "r": -61},
                {**levels, "peak_r": 1}, {**levels, "audio": "samples"},
                {**levels, "dynamics": {}}, {"l": -12}):
        assert not bridge.accept(token, key, 1, sample(levels=bad))
    assert not bridge.accept(token, ("other",), 1, sample(levels=levels))
    assert not bridge.accept(token, key, 0, sample(levels=levels))
    now[0] += LEVEL_TTL
    assert "levels" not in bridge.view(key)
    assert bridge.accept(token, key, 1, sample(levels=levels))
    assert bridge.accept(token, key, 2, sample(paused=True, levels=levels))
    assert "levels" not in bridge.view(key)
    assert bridge.accept(token, key, 3, sample(levels=levels))
    assert bridge.accept(token, key, 4, sample())
    assert "levels" not in bridge.view(key)
    assert bridge.reconcile(("new",))
    assert bridge.view(key) is None
