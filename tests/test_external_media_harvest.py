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


def test_cast_adapter_retains_technical_facts_for_durable_episode_knowledge(tmp_path):
    from types import SimpleNamespace
    from pychromecast_backend import PyChromecastBackend

    media = SimpleNamespace(
        player_state="PLAYING", current_time=12, duration=None, stream_type="BUFFERED",
        content_type="video/mp4", content_id="https://private.example/file?token=secret",
        media_metadata={"title": "The Episode", "seriesTitle": "Example Show",
                        "seasonNumber": 2, "episodeNumber": 3,
                        "width": 1920, "height": 1080, "sizeBytes": 900000000,
                        "bitrateBps": 4000000, "frameRate": 23.976,
                        "audioChannels": 6, "sampleRateHz": 48000,
                        "videoCodec": "h264", "audioCodec": "aac",
                        "customData": {"secret": "private"}, "bitrate": 500})
    status = PyChromecastBackend._status_dict(None, media, SimpleNamespace(display_name="Default Media Receiver"))
    assert status["size_bytes"] == 900000000
    assert status["bitrate_bps"] == 4000000
    key, payload = evidence(status)
    assert key == identity_key(query=("episode", "example show", 2, 3))
    facts = json.loads(payload)
    assert facts == {"stream_type": "BUFFERED", "content_type": "video/mp4",
                     "width": 1920, "height": 1080, "size_bytes": 900000000,
                     "bitrate_bps": 4000000, "frame_rate": 23.976,
                     "audio_channels": 6, "sample_rate_hz": 48000,
                     "video_codec": "h264", "audio_codec": "aac"}
    assert "private" not in key + payload and "secret" not in payload
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    assert cache.record_observation(key, payload)
    assert MediaKnowledge(cache.path).observations(key) == [facts]


def test_nested_technical_evidence_rejects_ambiguous_and_unsafe_fields():
    key, payload = evidence(sample(media_metadata={
        "width": 1920, "height": 1080, "frame_rate": float("nan"),
        "audio_channels": True, "sample_rate_hz": -1, "video_codec": "https://secret.example/",
        "audio_codec": "aac", "bitrate": 42, "duration": 9999}))
    facts = json.loads(payload)
    assert facts["width"] == 1920 and facts["height"] == 1080
    assert facts["duration"] == 600 and facts["audio_codec"] == "aac"
    assert not ({"frame_rate", "audio_channels", "sample_rate_hz", "video_codec", "bitrate"} & facts.keys())
    assert "secret" not in payload


def test_refused_worker_retries_and_mirror_transport_never_poison_durable_runtime(tmp_path):
    path = tmp_path / "metadata.sqlite3"
    store = MediaKnowledge(path)
    admitted, attempts = [], []

    def submit(work, **kwargs):
        attempts.append(work)
        if len(attempts) == 1:
            return False
        admitted.append(work)
        return True

    harvester = ExternalHarvester(store, submit)
    source = sample(stream_type="BUFFERED")
    harvester.observe(source)
    assert not admitted and not path.exists()
    harvester.observe(source)
    assert len(admitted) == 1
    harvester.observe({**source, "current_time": 20})
    assert len(admitted) == 1
    admitted.pop()()
    query = ("film", "example", 2020, 0)
    key = identity_key(query=query)
    reopened = MediaKnowledge(path)
    assert reopened.title_duration(query) == 600
    assert len(reopened.observations(key)) == 1
    mirror = {**source, "display_name": "Chrome Mirroring",
              "stream_type": "LIVE", "duration": 42, "status_text": "Casting: Example (2020)"}
    assert evidence(mirror) is None
    harvester.observe(mirror)
    assert not admitted
    assert MediaKnowledge(path).title_duration(query) == 600
