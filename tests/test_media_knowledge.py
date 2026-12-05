"""Persistent external catalogue knowledge survives a fresh observation process."""
from media_knowledge import MediaKnowledge, TTL, identity_key
from external_duration_observation import Observation


def test_external_metadata_reused_after_restart(tmp_path):
    path = tmp_path / "metadata.sqlite3"
    calls = []
    sample = {"title": "Deadpool (2016)", "current_time": 100}

    class Provider:
        def title_duration(self, query, cancelled):
            calls.append(query)
            return 6480

    def start(work):
        work()
        return True

    first = Observation(Provider(), start, knowledge=MediaKnowledge(path))
    result, _ = first.observe(sample, "tv", enabled=True, title_enabled=True)
    assert result.seconds == 6480
    second = Observation(object(), start, knowledge=MediaKnowledge(path))
    result, _ = second.observe(sample, "tv", enabled=True, title_enabled=True)
    assert result.seconds == 6480
    assert calls == [("film", "deadpool", 2016, 0)]


def test_metadata_expiry_and_identity_separation(tmp_path):
    now = [1000.0]
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3", clock=lambda: now[0])
    key = identity_key(query=("film", "deadpool", 2016, 0))
    cache.put(key, 6480)
    assert cache.get(key) == 6480
    assert cache.get(identity_key(query=("film", "deadpool", 2024, 0))) is None
    now[0] += TTL
    assert cache.get(key) is None
    assert identity_key(query=("programme", "deadpool", 0, 0)) is None
    assert identity_key(query=("film", "https://private.example/a", 2016, 0)) is None


def test_invalid_or_corrupt_database_is_a_cache_miss(tmp_path):
    path = tmp_path / "metadata.sqlite3"
    path.write_bytes(b"not SQLite")
    cache = MediaKnowledge(path)
    key = identity_key(query=("episode", "example", 1, 2))
    assert cache.get(key) is None
    cache.put(key, 1200)
    assert cache.get(key) is None
    assert path.read_bytes() == b"not SQLite"


def test_local_duration_wins_over_durable_catalogue_estimate(tmp_path):
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    cache.put(identity_key(query=("film", "deadpool", 2016, 0)), 6480)

    class Provider:
        def library_duration(self, query, cancelled):
            return 6500

        def title_duration(self, query, cancelled):
            raise AssertionError("network unnecessary")

    observer = Observation(Provider(), lambda work: work(), knowledge=cache)
    result, _ = observer.observe({"title": "Deadpool (2016)"}, "tv",
                                 enabled=True, title_enabled=True)
    assert result.seconds == 6500
