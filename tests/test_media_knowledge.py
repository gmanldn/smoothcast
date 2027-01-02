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
    # Positive corruption evidence sets the file aside and the cache rebuilds (#5758).
    assert [p.read_bytes() for p in tmp_path.glob("*.corrupt-*")] == [b"not SQLite"]
    cache.put(key, 1200)
    assert cache.get(key) == 1200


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


def test_hot_cache_avoids_sqlite_and_expires(tmp_path, monkeypatch):
    from media_knowledge import HOT_TTL
    now = [1000.0]
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3", clock=lambda: now[0])
    key = identity_key(query=("film", "example", 2020, 0))
    cache.put(key, 6500)
    fresh = MediaKnowledge(cache.path, clock=lambda: now[0])
    assert fresh.get(key) == 6500
    assert fresh.statistics()["disk_hits"] == 1

    def no_disk():
        raise AssertionError("warm cache opened SQLite")

    with monkeypatch.context() as patch:
        patch.setattr(fresh, "_connect", no_disk)
        patch.setattr(fresh, "_read_connect", no_disk)
        assert fresh.get(key) == 6500
    assert fresh.statistics()["ram_hits"] == 1
    now[0] += HOT_TTL
    assert fresh.get(key) == 6500
    assert fresh.statistics()["disk_hits"] == 2
    now[0] += TTL
    assert fresh.get(key) is None
    assert fresh.statistics()["misses"] == 1


def test_receiver_history_reused_offline_only_for_exact_finite_video(tmp_path):
    from playback_state import external_display_duration
    from external_media_harvest import evidence
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    sample = {"title": "Example", "content_id": "dQw4w9WgXcQ", "display_name": "YouTube",
              "stream_type": "BUFFERED", "duration": 600, "current_time": 30}
    assert cache.record_observation(*evidence(sample))
    calls = []

    class Provider:
        def youtube_duration(self, video_id, cancelled):
            calls.append(video_id)
            return None

    observer = Observation(Provider(), lambda work: work(), knowledge=MediaKnowledge(cache.path))
    missing = {**sample, "duration": None}
    result, generation = observer.observe(missing, "tv", enabled=True)
    assert result.seconds == 600
    assert external_display_duration(missing, result, generation=generation) == (600, "provider")
    assert not calls
    assert external_display_duration(sample, result, generation=generation) == (600, "receiver")
    live = {**missing, "stream_type": "LIVE"}
    result, _ = observer.observe(live, "tv", enabled=True)
    assert result is None and calls == ["dQw4w9WgXcQ"]


def test_conflicting_receiver_history_and_title_variants_are_not_reused(tmp_path):
    from external_media_harvest import evidence
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    sample = {"title": "Example", "content_id": "dQw4w9WgXcQ", "display_name": "YouTube",
              "stream_type": "BUFFERED", "duration": 600}
    key, payload = evidence(sample)
    assert cache.record_observation(key, payload)
    assert cache.remembered_video_duration(key) == 600
    assert cache.record_observation(*evidence({**sample, "duration": 601}))
    assert cache.remembered_video_duration(key) is None
    film = {"title": "Example (2020)", "stream_type": "BUFFERED", "duration": 600}
    film_key, payload = evidence(film)
    assert cache.record_observation(film_key, payload)
    assert cache.remembered_video_duration(film_key) is None


def test_live_history_blocks_finite_reuse_and_current_provider_cache_stays_separate(tmp_path):
    from external_media_harvest import evidence
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    sample = {"title": "Example", "content_id": "dQw4w9WgXcQ", "display_name": "YouTube",
              "stream_type": "BUFFERED", "duration": 600}
    key, payload = evidence(sample)
    assert cache.record_observation(key, payload)
    assert cache.record_observation(*evidence({**sample, "stream_type": "LIVE"}))
    assert cache.remembered_video_duration(key) is None
    assert cache.get(key) is None
    cache.put(key, 610)
    assert cache.get(key) == 610


def test_bare_name_finds_existing_year_qualified_cache_without_network(tmp_path):
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    cache.put(identity_key(query=("film", "deadpool", 2016, 0)), 6480)
    cache.put(identity_key(query=("film", "deadpool 2", 2018, 0)), 7140)
    cache.put(identity_key(query=("film", "the iron giant", 1999, 0)), 5160)
    fresh = MediaKnowledge(cache.path)
    assert fresh.title_duration(("programme", "deadpool", 0, 0)) == 6480
    assert fresh.title_duration(("programme", "the iron giant", 0, 0)) == 5160
    assert fresh.title_duration(("programme", "dead", 0, 0)) is None

    class Offline:
        def title_duration(self, query, cancelled):
            raise AssertionError("cached name must not contact provider")

    observer = Observation(Offline(), lambda work: work(), knowledge=fresh)
    result, _ = observer.observe({"title": "Deadpool", "stream_type": "LIVE",
                                  "current_time": 100}, "tv",
                                 enabled=False, title_enabled=False)
    assert result.seconds == 6480


def test_bare_title_success_is_persisted_and_remakes_rejected(tmp_path):
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    calls = []

    class Provider:
        def title_duration(self, query, cancelled):
            calls.append(query)
            return 5160

    sample = {"title": "The Iron Giant"}
    observer = Observation(Provider(), lambda work: work(), knowledge=cache)
    result, _ = observer.observe(sample, "tv", enabled=True, title_enabled=True)
    assert result.seconds == 5160
    fresh = MediaKnowledge(cache.path)
    observer = Observation(object(), lambda work: work(), knowledge=fresh)
    result, _ = observer.observe(sample, "tv", enabled=False, title_enabled=False)
    assert result.seconds == 5160 and len(calls) == 1
    fresh.put(identity_key(query=("film", "the iron giant", 1999, 0)), 5160)
    fresh.put(identity_key(query=("film", "the iron giant", 2024, 0)), 5160)
    assert fresh.title_duration(("programme", "the iron giant", 0, 0)) is None


def test_cached_receiver_film_runtime_and_conflicting_editions(tmp_path):
    from external_media_harvest import evidence
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    sample = {"title": "Deadpool (2016)", "duration": 6480, "stream_type": "BUFFERED"}
    assert cache.record_observation(*evidence(sample))
    assert cache.title_duration(("film", "deadpool", 2016, 0)) == 6480
    assert cache.title_duration(("programme", "deadpool", 0, 0)) == 6480
    assert cache.record_observation(*evidence({**sample, "duration": 6600}))
    assert cache.title_duration(("film", "deadpool", 2016, 0)) is None
    assert cache.title_duration(("programme", "deadpool", 0, 0)) is None


def test_harvested_file_evidence_reused_offline_after_restart(tmp_path):
    from external_media_harvest import evidence
    from playback_state import external_display_duration

    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    sample = {"title": "Example Show S02E03", "stream_type": "BUFFERED",
              "content_type": "video/mp4", "size_bytes": 900000000, "bitrate_bps": 4000000}
    assert cache.record_observation(*evidence(sample))
    query = ("episode", "example show", 2, 3)
    fresh = MediaKnowledge(cache.path)
    assert fresh.title_duration(query) == 1800
    assert fresh.get(identity_key(query=query)) is None  # not catalogue authority
    assert fresh.title_duration(("episode", "example show", 2, 4)) is None
    assert fresh.title_duration(("programme", "example show", 0, 0)) is None

    class Offline:
        def title_duration(self, query, cancelled):
            raise AssertionError("saved evidence should avoid network")

    observer = Observation(Offline(), lambda work: work(), knowledge=fresh)
    missing = {"title": "Example Show S02E03", "current_time": 15}
    result, generation = observer.observe(missing, "tv", enabled=True, title_enabled=True)
    assert result.seconds == 1800
    assert external_display_duration(missing, result, generation=generation) == (1800, "provider")


def test_file_estimate_does_not_join_variants_or_override_measured_runtime(tmp_path):
    from external_media_harvest import evidence

    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    base = {"title": "Example (2020)", "stream_type": "BUFFERED", "content_type": "video/mp4"}
    query = ("film", "example", 2020, 0)
    for fields in ({"size_bytes": 900000000}, {"bitrate_bps": 4000000},
                   {"size_bytes": 900000000, "bitrate_bps": 4000000, "stream_type": "LIVE"},
                   {"size_bytes": 900000000, "bitrate_bps": 4000000,
                    "content_type": "application/x-mpegurl"}):
        assert cache.record_observation(*evidence({**base, **fields}))
    assert cache.title_duration(query) is None
    assert cache.record_observation(*evidence({**base, "size_bytes": 900000000,
                                               "bitrate_bps": 4000000}))
    assert cache.title_duration(query) == 1800
    assert cache.record_observation(*evidence({**base, "size_bytes": 910000000,
                                               "bitrate_bps": 4000000}))
    assert cache.title_duration(query) is None
    assert cache.record_observation(*evidence({**base, "duration": 1850}))
    assert cache.title_duration(query) == 1850


def test_warm_exact_runtime_publishes_before_worker_and_refines_from_library(tmp_path, monkeypatch):
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    key = identity_key(query=("film", "example", 2020, 0))
    cache.put(key, 5400)
    jobs, calls = [], []

    class Provider:
        def library_duration(self, query, cancelled):
            calls.append(query)
            return 5401

        def title_duration(self, query, cancelled):
            raise AssertionError("unnecessary network")

    observer = Observation(Provider(), jobs.append, knowledge=cache)
    sample = {"title": "Example (2020)", "current_time": 30}
    with monkeypatch.context() as patch:
        def no_disk():
            raise AssertionError("first paint opened SQLite")
        patch.setattr(cache, "_connect", no_disk)
        patch.setattr(cache, "_read_connect", no_disk)
        result, generation = observer.observe(sample, "tv", enabled=True, title_enabled=True)
        assert result.seconds == 5400 and result.generation == generation
        assert len(jobs) == 1 and not calls
        other, other_generation = observer.observe({"title": "Different (2021)"}, "tv",
                                                   enabled=True, title_enabled=True)
        assert other is None and other_generation != generation
    for job in jobs[:]:
        job()
    jobs.clear()
    observer.observe(sample, "tv", enabled=True, title_enabled=True)
    jobs.pop()()
    result, _ = observer.observe(sample, "tv", enabled=True, title_enabled=True)
    assert result.seconds == 5401


def test_peek_never_waits_for_database_lock_and_rejects_stale_entries(tmp_path):
    from media_knowledge import HOT_TTL
    now = [1000.0]
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3", clock=lambda: now[0])
    key = identity_key(query=("film", "example", 2020, 0))
    cache.put(key, 5400)
    assert cache.peek(key) == 5400
    with cache._lock:
        assert cache.peek(key) is None
    assert cache.peek(None) is None
    now[0] += HOT_TTL
    assert cache.peek(key) is None
    assert cache.get(key) == 5400
    assert cache.peek(key) == 5400


def test_disk_knowledge_reads_never_use_writer_connection(tmp_path, monkeypatch):
    from contextlib import closing
    import sqlite3
    import pytest

    path = tmp_path / "media # % knowledge.sqlite3"
    cache = MediaKnowledge(path)
    query = ("film", "example", 2020, 0)
    key = identity_key(query=query)
    cache.put(key, 600)
    assert cache.record_observation(key, '{"duration":600,"stream_type":"BUFFERED"}')
    fresh = MediaKnowledge(path)
    before = path.read_bytes()

    def no_writer():
        raise AssertionError("read opened writer connection")

    monkeypatch.setattr(fresh, "_connect", no_writer)
    assert fresh.get(key) == 600
    assert fresh.title_duration(("programme", "example", 0, 0)) == 600
    assert fresh.observations(key) == [{"duration": 600, "stream_type": "BUFFERED"}]
    with closing(fresh._read_connect()) as db:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("DELETE FROM estimates_v1")
    assert path.read_bytes() == before


def test_read_only_knowledge_never_initialises_missing_schema(tmp_path):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "metadata.sqlite3"
    cache = MediaKnowledge(path)
    key = identity_key(query=("film", "example", 2020, 0))
    assert cache.get(key) is None and not path.exists()
    with closing(sqlite3.connect(path)):
        pass
    before = path.read_bytes()
    assert cache.get(key) is None
    assert cache.observations(key) == []
    assert cache.title_duration(("programme", "example", 0, 0)) is None
    assert path.read_bytes() == before
    cache.put(key, 600)
    assert MediaKnowledge(path).get(key) == 600


def test_receiver_only_legacy_knowledge_is_readable_without_schema_repair(tmp_path):
    import sqlite3
    import time
    from contextlib import closing

    path = tmp_path / "metadata.sqlite3"
    query = ("film", "example", 2020, 0)
    key = identity_key(query=query)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE receiver_facts_v1 (identity TEXT, facts TEXT, observed_at REAL)")
        db.execute("INSERT INTO receiver_facts_v1 VALUES (?, ?, ?)",
                   (key, '{"duration":600,"stream_type":"BUFFERED"}', time.time()))
    before = path.read_bytes()
    assert MediaKnowledge(path).title_duration(query) == 600
    assert path.read_bytes() == before


def test_metadata_only_remake_blocks_bare_title_runtime_until_evidence_expires(tmp_path):
    import json
    now = [1000.0]
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3", clock=lambda: now[0])
    original = ("film", "example", 1999, 0)
    remake = ("film", "example", 2024, 0)
    bare = ("programme", "example", 0, 0)
    cache.put(identity_key(query=original), 6000)
    assert cache.title_duration(bare) == 6000
    metadata = json.dumps({"stream_type": "BUFFERED", "width": 1920, "height": 1080})
    assert cache.record_observation(identity_key(query=original), metadata)
    assert cache.title_duration(bare) == 6000
    assert cache.record_observation(identity_key(query=remake), metadata)
    fresh = MediaKnowledge(cache.path, clock=lambda: now[0])
    assert fresh.title_duration(bare) is None
    assert fresh.title_duration(original) == 6000
    assert fresh.title_duration(remake) is None
    now[0] += TTL + 1
    cache.put(identity_key(query=original), 6000)
    assert fresh.title_duration(bare) == 6000


def test_corrupt_knowledge_is_set_aside_but_busy_is_not(tmp_path):
    import sqlite3
    path = tmp_path / "metadata.sqlite3"
    cache = MediaKnowledge(path)
    key = identity_key(query=("film", "deadpool", 2016, 0))
    cache.put(key, 6480)
    holder = sqlite3.connect(path, timeout=0.1)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        cache.put(identity_key(query=("film", "heat", 1995, 0)), 100)
    finally:
        holder.rollback()
        holder.close()
    assert path.is_file() and not list(tmp_path.glob("*.corrupt-*"))
    path.write_bytes(b"this is not a sqlite database" * 100)
    fresh = MediaKnowledge(path)
    assert fresh.get(key) is None
    assert len(list(tmp_path.glob("*.corrupt-*"))) == 1
    fresh.put(key, 6480)
    assert fresh.get(key) == 6480


def test_every_knowledge_connection_uses_the_shared_interactive_budget(tmp_path, monkeypatch):
    import sqlite3

    import sqlite_busy

    budgets, raw = [], []
    real_bounded, real_connect = sqlite_busy.connect_bounded, sqlite3.connect

    def bounded(database, budget="background", **kwargs):
        budgets.append(budget)
        return real_bounded(database, budget, **kwargs)

    def connect(*args, **kwargs):
        raw.append(args)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite_busy, "connect_bounded", bounded)
    monkeypatch.setattr(sqlite3, "connect", connect)
    path = tmp_path / "knowledge.sqlite3"
    key = identity_key(query=("film", "deadpool", 2024, 0))
    MediaKnowledge(path).put(key, 6480)
    assert MediaKnowledge(path).get(key) == 6480  # a fresh instance reads from disk
    assert len(budgets) >= 2  # one writer connection and one read-only connection
    assert set(budgets) == {"interactive"}
    assert len(raw) == len(budgets)


def test_delayed_projection_preserves_newer_durable_runtime_and_expiry(tmp_path):
    now = [1000.0]
    path = tmp_path / "metadata.sqlite3"
    key = "apple:movie:123"
    cache = MediaKnowledge(path, clock=lambda: now[0])
    cache.put(key, 5400, observed_at=900)
    assert cache.peek(key) == 5400
    newer = MediaKnowledge(path, clock=lambda: now[0])
    newer.put(key, 5500, observed_at=950)
    cache.put(key, 5300, observed_at=925)
    assert cache.get(key) == 5500
    cache.put(key, 9000, observed_at=1001)
    cache.put(key, 9000, observed_at=1000-TTL)
    assert cache.get(key) == 5500
    now[0] = 950 + TTL
    assert MediaKnowledge(path, clock=lambda: now[0]).get(key) is None


def test_cached_catalogue_runtime_projection_does_not_renew_evidence(tmp_path):
    from external_metadata_cache import MetadataCache

    now = [1000.0]
    path = tmp_path / "metadata.sqlite3"
    query = ("film", "example", 2020, 0)
    metadata = MetadataCache(path, clock=lambda: now[0])
    assert metadata.put(query, {"kind": "film", "title": "Example", "year": 2020,
                                "provider": "Apple", "provider_id": 123,
                                "confidence": 0.99, "match_basis": "exact_title_year_unique",
                                "runtime": 5400, "description": "Example synopsis.",
                                "genres": ["Drama"]})
    now[0] += TTL - 10
    knowledge = MediaKnowledge(path, clock=lambda: now[0])
    obs = Observation(object(), lambda work: work(), knowledge=knowledge, metadata_cache=metadata)
    result, _ = obs.observe({"title": "Example (2020)"}, "tv", enabled=False, title_enabled=False)
    assert result.seconds == 5400
    assert knowledge.get("apple:movie:123") == 5400
    now[0] += 10
    reopened = MediaKnowledge(path, clock=lambda: now[0])
    assert reopened.get("apple:movie:123") is None
    assert reopened.get(identity_key(query=query)) is None


def test_live_sparse_metadata_retries_within_same_generation(tmp_path):
    from external_metadata_cache import MetadataCache, _SPARSE_RECHECK

    now, calls = [1000.0], []
    path = tmp_path / "metadata.sqlite3"
    clock = lambda: now[0]
    query = ("film", "example", 2020, 0)
    row = {"kind": "film", "title": "Example", "year": 2020, "provider": "Apple",
           "provider_id": 123, "confidence": 0.99, "match_basis": "exact_title_year_unique",
           "runtime": 5400, "description": None, "genres": []}
    metadata = MetadataCache(path, clock=clock)
    assert metadata.put(query, row)

    class Provider:
        def title_metadata(self, query, cancelled):
            calls.append(query)
            return dict(row, description="A complete synopsis.", genres=["Drama"])

    obs = Observation(Provider(), lambda work: work(), clock=clock, metadata_cache=metadata)
    info = {"title": "Example (2020)"}
    initial, generation = obs.observe(info, "tv", enabled=False, title_enabled=True)
    assert initial.rich_metadata["description"] is None and not calls
    now[0] += _SPARSE_RECHECK - 1
    assert obs.observe(info, "tv", enabled=False, title_enabled=True)[0] == initial
    assert not calls
    now[0] += 1
    result, same_generation = obs.observe(info, "tv", enabled=False, title_enabled=True)
    assert same_generation == generation
    assert result.rich_metadata["description"] == "A complete synopsis."
    assert result.seconds == 5400 and calls == [query]
    now[0] += _SPARSE_RECHECK
    assert obs.observe(info, "tv", enabled=False, title_enabled=True)[0] == result
    assert calls == [query]


def test_live_resolver_does_not_hold_catalogue_past_field_expiry(tmp_path):
    from external_metadata_cache import MetadataCache

    now = [1000.0]
    clock = lambda: now[0]
    metadata = MetadataCache(tmp_path / "metadata.sqlite3", clock=clock)
    query = ("film", "example", 2020, 0)
    row = {"kind": "film", "title": "Example", "year": 2020, "provider": "Apple",
           "provider_id": 123, "confidence": 0.99, "match_basis": "exact_title_year_unique",
           "runtime": 5400, "description": "Synopsis.", "genres": ["Drama"]}
    assert metadata.put(query, row)
    now[0] += TTL - 10
    # Renew the identity with a sparse provider result; prior fields keep their age.
    assert metadata.put(query, dict(row, runtime=None, description=None, genres=[]))
    obs = Observation(object(), lambda work: work(), clock=clock,
                      knowledge=MediaKnowledge(metadata.path, clock=clock), metadata_cache=metadata)
    info = {"title": "Example (2020)"}
    initial, generation = obs.observe(info, "tv", enabled=False, title_enabled=False)
    assert initial.seconds == 5400
    now[0] += 10
    result, same_generation = obs.observe(info, "tv", enabled=False, title_enabled=False, request=False)
    assert same_generation == generation and result is None
