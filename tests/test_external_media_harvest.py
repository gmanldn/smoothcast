"""Receiver metadata harvesting must be passive, deduplicated and private."""
import json

from external_media_harvest import ExternalHarvester, evidence, MAX_PENDING
from media_knowledge import MediaKnowledge, identity_key
from headless_external import ExternalPlayback


def sample(**changes):
    return {"title": "Example (2020)", "player_state": "PLAYING",
            "current_time": 10, "duration": 600, "content_type": "video/mp4",
            "content_id": "https://secret.example/a?token=secret",
            "media_session_id": 1234, "size_bytes": 100000,
            "bitrate_bps": 40000, **changes}


def test_passive_known_duration_is_persisted_without_network(tmp_path):
    work = []
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    model = ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                          "external_title_duration_lookup": False},
                             submit=lambda fn, **kw: work.append(fn) or True)
    model.duration_cache = cache
    model.observe("tv", sample(), ours=False)
    model.observe("tv", sample(current_time=11), ours=False)
    assert len(work) == 1 and not cache.path.exists()
    work.pop()()
    key = identity_key(query=("film", "example", 2020, 0))
    observations = MediaKnowledge(cache.path).observations(key)
    assert observations == [{"duration": 600, "content_type": "video/mp4",
                             "size_bytes": 100000, "bitrate_bps": 40000}]
    assert cache.get(key) is None  # observational evidence is not catalogue authority
    model.observe("tv", sample(current_time=12), ours=False)
    assert not work
    model.observe("tv", sample(duration=610), ours=False)
    work.pop()()
    assert len(cache.observations(key)) == 2


def test_safe_identity_and_bounded_backlog(tmp_path):
    assert evidence({"content_id": "https://secret.example", "duration": 10}) is None
    key, payload = evidence(sample())
    assert "secret" not in key + payload and "1234" not in payload
    assert "current_time" not in json.loads(payload)
    work = []
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    harvester = ExternalHarvester(cache, lambda fn, **kw: work.append(fn) or True)
    for i in range(MAX_PENDING * 3):
        harvester.observe(sample(title=f"Example {i} (2020)"))
    assert len(work) == 1 and len(harvester._pending) == MAX_PENDING
    work.pop()()
    assert len(harvester._recent) == MAX_PENDING
