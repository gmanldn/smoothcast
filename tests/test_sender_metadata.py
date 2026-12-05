"""Hermetic sender lease tests: no browser permissions or network."""
from sender_metadata import SenderMetadataBridge, mirror_key, REPORT_TTL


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
