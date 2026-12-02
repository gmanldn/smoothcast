"""Public-ID duration observation regressions without network or GTK."""
from types import SimpleNamespace

from external_duration_observation import Observation, observe_window, refresh_window
from playback_state import ExternalDuration, external_display_duration

VIDEO = "abcdefghijk"
OTHER = "aaaaaaaaaaa"
INFO = {"content_id": VIDEO, "display_name": "YouTube",
        "current_time": 20, "player_state": "PLAYING", "media_session_id": 1}


class Provider:
    def __init__(self):
        self.calls = []

    def youtube_duration(self, identity, cancelled):
        assert not cancelled()
        self.calls.append(identity)
        return 120.0


def test_opt_in_and_exact_identity_required():
    provider, jobs = Provider(), []
    observation = Observation(provider, jobs.append)
    assert observation.observe(INFO, "TV", enabled=False)[0] is None
    for info in ({**INFO, "content_id": "http://192.168.0.2/movie.mkv"},
                 {**INFO, "stream_type": "LIVE"}, {**INFO, "duration": 90}):
        assert observation.observe(info, "TV", enabled=True)[0] is None
    assert not jobs and not provider.calls
    metadata, generation = observation.observe(INFO, "TV", enabled=True)
    assert metadata is None and len(jobs) == 1
    jobs.pop()()
    metadata, generation = observation.observe(INFO, "TV", enabled=True)
    assert metadata == ExternalDuration(VIDEO, generation, 120.0)
    assert external_display_duration(INFO, metadata, generation=generation) == (120.0, "provider")
    assert not jobs and provider.calls == [VIDEO]


def test_switch_or_revocation_drops_queued_lookup():
    provider, jobs = Provider(), []
    observation = Observation(provider, jobs.append)
    observation.observe(INFO, "TV", enabled=True)
    observation.observe({**INFO, "content_id": OTHER}, "TV", enabled=True)
    jobs.pop()()
    assert not provider.calls
    observation.observe({**INFO, "content_id": OTHER}, "TV", enabled=True)
    assert len(jobs) == 1
    observation.observe(INFO, "TV", enabled=False)
    jobs.pop()()
    assert not provider.calls


def test_completion_updates_only_duration_not_elapsed_or_ownership():
    provider, jobs, published = Provider(), [], []
    clock = SimpleNamespace(duration=0.0, value=lambda: 47.0)
    window = SimpleNamespace(
        cfg={"external_duration_lookup": True}, external=True, device_info=INFO,
        _device=lambda: "TV", _external_display_clock=clock,
        _portal=SimpleNamespace(server=SimpleNamespace(link_readiness_provider=provider)),
        _publish_portal_status=lambda: published.append(clock.duration))
    def submit(work, *, done, domain):
        assert domain == "background"
        jobs.append((work, done))
        return True
    assert observe_window(window, INFO, submit=submit)[0] is None
    work, done = jobs.pop()
    done(work())
    assert clock.duration == 120.0 and clock.value() == 47.0
    assert window.external and window._external_duration_label == "2:00 (estimated)"
    assert published == [120.0]
    window.cfg["external_duration_lookup"] = False
    refresh_window(window)
    assert clock.duration == 0.0 and clock.value() == 47.0
    assert window._external_duration_label == "Length unknown"
