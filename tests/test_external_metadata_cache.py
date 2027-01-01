"""Persistent external metadata cache identity and search contracts."""
from __future__ import annotations

import json
import sqlite3

from external_metadata_cache import MetadataCache, TTL, _identity

NOW = 1_800_000_000.0


def _film(provider_id, title, *, year=2024, description="A measured catalogue description."):
    return {
        "kind": "film",
        "title": title,
        "year": year,
        "provider": "Apple",
        "provider_id": provider_id,
        "confidence": 0.99,
        "match_basis": "exact_title_year_unique",
        "description": description,
        "genres": ["Drama"],
    }


def test_conflicting_provider_id_cannot_own_an_existing_exact_alias(tmp_path):
    now = [NOW]
    path = tmp_path / "external.sqlite3"
    query = ("film", "The Long Way Home", 2024, 0)
    cache = MetadataCache(path, clock=lambda: now[0])

    assert cache.put(query, _film(101, "The Long Way Home"))
    assert cache.get(query)["identity_id"] == "apple:movie:101"
    assert cache.put(query, _film(202, "The Long Way Home"))

    # The two catalogue identities remain available by their own IDs, but
    # neither may silently win a now-ambiguous title/year alias.
    reopened = MetadataCache(path, clock=lambda: now[0])
    assert reopened.get(query) is None
    assert reopened.get_identity("apple:movie:101")["title"] == "The Long Way Home"
    assert reopened.get_identity("apple:movie:202")["title"] == "The Long Way Home"

    now[0] += TTL
    assert reopened.get(query) is None
    assert reopened.put(query, _film(303, "The Long Way Home"))
    assert MetadataCache(path, clock=lambda: now[0]).get(query)["identity_id"] == "apple:movie:303"


def test_stale_v1_write_cannot_replace_v2_identity(tmp_path):
    path = tmp_path / "external.sqlite3"
    query = ("film", "Current Edition", 2024, 0)
    cache = MetadataCache(path, clock=lambda: NOW)

    assert cache.put(query, _film(515, "Current Edition", description="Fresh v2 evidence."),
                     metadata_revision=2)
    assert cache.put(query, _film(515, "Stale Edition", year=1998,
                                  description="Old v1 evidence."),
                     metadata_revision=1)

    result = MetadataCache(path, clock=lambda: NOW).get(query)
    assert result is not None
    assert result["identity_id"] == "apple:movie:515"
    assert result["title"] == "Current Edition"
    assert result["year"] == 2024
    assert result["description"] == "Fresh v2 evidence."


def test_legacy_promotion_requires_query_title_and_year(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    query = ("film", "The Quiet Orchard", 2014, 0)
    wrong_title = ("film", "A Different Orchard", 2014, 0)
    legacy = _film(700, "The Quiet Orchard", year=2014)
    observed_at = NOW - 60

    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE external_metadata_v1 "
                   "(identity TEXT PRIMARY KEY, metadata TEXT NOT NULL, observed_at REAL NOT NULL)")
        encoded = json.dumps(legacy)
        db.execute("INSERT INTO external_metadata_v1 VALUES (?, ?, ?)",
                   (_identity(query), encoded, observed_at))
        db.execute("INSERT INTO external_metadata_v1 VALUES (?, ?, ?)",
                   (_identity(wrong_title), encoded, observed_at))

    cache = MetadataCache(path, clock=lambda: NOW)
    promoted = cache.get(query)
    assert promoted is not None
    assert promoted["identity_id"] == "apple:movie:700"
    assert promoted["title"] == "The Quiet Orchard"
    with sqlite3.connect(path) as db:
        revision = db.execute(
            "SELECT metadata_revision FROM external_metadata_v2 WHERE identity_id=?",
            ("apple:movie:700",),
        ).fetchone()
    assert revision == (1,)
    assert cache.get(wrong_title) is None


def test_search_indexes_rich_fields_and_excludes_expired_rows(tmp_path):
    now = [NOW]
    path = tmp_path / "external.sqlite3"
    cache = MetadataCache(path, clock=lambda: now[0])
    target = ("film", "Night Crossing", 2024, 0)
    other = ("film", "Hill Climb", 2023, 0)
    assert cache.put(target, _film(
        801, "Night Crossing",
        description="An alpine lantern guides a night crossing through ice."))
    assert cache.put(other, _film(
        802, "Hill Climb",
        year=2023, description="A quiet ascent above the tree line."))

    with sqlite3.connect(path) as db:
        fts = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_metadata_fts'"
        ).fetchone() is not None
    if fts:
        hits = cache.search("alpine lantern")
        assert [row["identity_id"] for row in hits] == ["apple:movie:801"]
    else:
        # SQLite builds without FTS5 retain the documented title-prefix path.
        hits = cache.search("night")
        assert [row["identity_id"] for row in hits] == ["apple:movie:801"]

    now[0] += TTL
    assert MetadataCache(path, clock=lambda: now[0]).search("night") == []


def test_every_cache_connection_uses_the_shared_interactive_budget(tmp_path, monkeypatch):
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
    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: NOW)
    query = ("film", "The Long Way Home", 2024, 0)
    assert cache.put(query, _film(101, "The Long Way Home"))
    assert cache.get_identity("apple:movie:101")["title"] == "The Long Way Home"
    assert cache.search("long way")
    # Every connection goes through the shared bounded helper.
    assert len(budgets) >= 2
    assert set(budgets) == {"interactive"}
    assert len(raw) == len(budgets)


def test_description_drops_every_url_like_word_but_keeps_prose():
    from external_metadata_cache import clean_record
    text = ("Kept one. www.example.com/a?token=abc two ftp://h/x?k=1 file:///home/u/x "
            "example.com/p?api_key=SECRET //cdn.x/y?sig=1 HTTPS://a.b/c end. Rated 8.5/10.")
    record = clean_record(_film(603, "Plain", description=text) | {"match_basis": "exact_title_year_unique"})
    assert record["description"] == "Kept one. two end. Rated 8.5/10."
    for secret in ("token", "api_key", "sig=", "://", "www."):
        assert secret not in record["description"]


def test_description_drops_bare_hosts_emails_opaque_schemes_and_tokens_but_keeps_prose():
    from external_metadata_cache import clean_record
    token = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl"
    text = (f"Kept one. bit.ly/abc123 two mail me@example.com three mailto:a@b.co four "
            f"data:text/plain;base64,QUFB five api_key=SECRET six {token} seven "
            "javascript:alert(1) eight. Rated 8.5/10, and/or 24/7. Chapter 1: Pilot.")
    record = clean_record(_film(603, "Plain", description=text) | {"match_basis": "exact_title_year_unique"})
    assert record["description"] == ("Kept one. two mail three four five six seven eight. "
                                     "Rated 8.5/10, and/or 24/7. Chapter 1: Pilot.")


def test_cumulative_sparse_update_preserves_rich_facts_and_provenance(tmp_path):
    now = [NOW]
    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    first = MetadataCache(path, clock=lambda: now[0])
    assert first.put(query, _film(801, "Night Crossing", description="An alpine lantern.") |
                     {"runtime": 5400, "provenance": {"runtime": "Wikidata", "description": "Apple"}})
    now[0] += 60
    second = MetadataCache(path, clock=lambda: now[0])
    assert second.put(query, _film(801, "Night Crossing", description=None) |
                      {"genres": [], "imdb_id": "tt1234567"})
    result = MetadataCache(path, clock=lambda: now[0]).get(query)
    assert result["description"] == "An alpine lantern."
    assert result["runtime"] == 5400
    assert result["genres"] == ["Drama"]
    assert result["imdb_id"] == "tt1234567"
    assert result["provenance"]["runtime"] == "Wikidata"
    assert result["provenance"]["description"] == "Apple"
    assert result["observed_at"] == now[0]


def test_delayed_or_weaker_same_revision_cannot_rollback_record(tmp_path):
    now = [NOW]
    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    cache = MetadataCache(path, clock=lambda: now[0])
    assert cache.put(query, _film(801, "Night Crossing", description="Current evidence."))
    now[0] += 60
    assert cache.put(query, _film(801, "Night Crossing", description="Delayed evidence."),
                     observed_at=NOW - 10)
    assert cache.put(query, _film(801, "Night Crossing", description="Weaker evidence.") |
                     {"confidence": 0.93})
    result = MetadataCache(path, clock=lambda: now[0]).get(query)
    assert result["description"] == "Current evidence."
    assert result["observed_at"] == NOW
    assert result["expires_at"] == NOW + TTL


def test_expired_or_conflicting_edition_never_supplies_inherited_fields(tmp_path):
    now = [NOW]
    path = tmp_path / "external.sqlite3"
    cache = MetadataCache(path, clock=lambda: now[0])
    first = ("film", "Night Crossing", 2024, 0)
    second = ("film", "Night Crossing", 1990, 0)
    assert cache.put(first, _film(801, "Night Crossing") | {"runtime": 5400})
    now[0] += 1
    assert cache.put(second, _film(801, "Night Crossing", year=1990, description=None) | {"genres": []})
    result = MetadataCache(path, clock=lambda: now[0]).get(second)
    assert result["runtime"] is None
    assert result["description"] is None
    now[0] += TTL
    assert not cache.put(first, _film(801, "Night Crossing"), observed_at=NOW)
    assert cache.put(first, _film(801, "Night Crossing", description=None) | {"genres": []})
    result = MetadataCache(path, clock=lambda: now[0]).get(first)
    assert result["description"] is None
    assert result["genres"] == []


def test_public_catalogue_resolution_reuses_durable_metadata_across_workers(tmp_path):
    from external_metadata_cache import resolve_public_catalogue

    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    calls = []

    def lookup(q, cancelled):
        calls.append(q)
        assert not cancelled()
        return _film(801, "Night Crossing") | {"runtime": 5400}

    first = resolve_public_catalogue(query, cache=MetadataCache(path, clock=lambda: NOW),
                                     lookup=lookup, cancelled=lambda: False, network=True)
    assert first["runtime"] == 5400
    second = resolve_public_catalogue(query, cache=MetadataCache(path, clock=lambda: NOW),
                                      lookup=lookup, cancelled=lambda: False, network=True)
    assert second == first
    assert calls == [query]


def test_public_catalogue_cancelled_lookup_does_not_write(tmp_path):
    from external_metadata_cache import resolve_public_catalogue

    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    cancelled = [False]

    def lookup(q, is_cancelled):
        cancelled[0] = True
        return _film(801, "Night Crossing")

    cache = MetadataCache(path, clock=lambda: NOW)
    assert resolve_public_catalogue(query, cache=cache, lookup=lookup,
                                    cancelled=lambda: cancelled[0], network=True) is None
    assert cache.get(query) is None


def test_public_catalogue_refresh_returns_cumulative_projection(tmp_path):
    from external_metadata_cache import resolve_public_catalogue

    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: NOW)
    query = ("film", "Night Crossing", 2024, 0)
    original = _film(801, "Night Crossing") | {"runtime": 5400}
    assert cache.put(query, original)
    # Simulate a cache miss followed by another writer publishing rich evidence
    # before the provider's sparse result is committed.
    class ConcurrentCache:
        def __init__(self):
            self.first = True

        def get(self, q):
            if self.first:
                self.first = False
                return None
            return cache.get(q)

        def put(self, q, record):
            return cache.put(q, record)

    result = resolve_public_catalogue(
        query, cache=ConcurrentCache(),
        lookup=lambda q, cancelled: _film(801, "Night Crossing", description=None) | {"genres": []},
        cancelled=lambda: False, network=True)
    assert result["runtime"] == 5400
    assert result["description"] == original["description"]
    assert result["genres"] == ["Drama"]


def test_independent_readers_see_committed_updates_even_at_same_timestamp(tmp_path):
    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    writer = MetadataCache(path, clock=lambda: NOW)
    reader = MetadataCache(path, clock=lambda: NOW)
    assert writer.put(query, _film(801, "Night Crossing", description="First observation."))
    assert reader.get(query)["description"] == "First observation."
    assert reader.get_identity("apple:movie:801")["description"] == "First observation."
    assert writer.put(query, _film(801, "Night Crossing", description="Updated observation.") |
                      {"runtime": 5400})
    assert reader.get(query)["description"] == "Updated observation."
    assert reader.get_identity("apple:movie:801")["runtime"] == 5400
    assert reader.search("night")[0]["description"] == "Updated observation."


def test_cached_identity_cannot_survive_external_database_deletion(tmp_path):
    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    cache = MetadataCache(path, clock=lambda: NOW)
    assert cache.put(query, _film(801, "Night Crossing"))
    assert cache.get_identity("apple:movie:801") is not None
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM external_metadata_v2 WHERE identity_id=?", ("apple:movie:801",))
    assert cache.get_identity("apple:movie:801") is None
    assert cache.get(query) is None


def test_alias_conflict_and_expired_target_do_not_promote_legacy(tmp_path):
    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    cache = MetadataCache(path, clock=lambda: NOW)
    assert cache.put(query, _film(801, "Night Crossing"))
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE external_metadata_v1 "
                   "(identity TEXT PRIMARY KEY, metadata TEXT NOT NULL, observed_at REAL NOT NULL)")
        db.execute("INSERT INTO external_metadata_v1 VALUES (?, ?, ?)",
                   (_identity(query), json.dumps(_film(801, "Night Crossing")), NOW))
        db.execute("UPDATE external_metadata_v2 SET expires_at=?", (NOW,))
    assert cache.get(query) is None
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM external_metadata_aliases_v1")
        db.execute("INSERT INTO external_metadata_alias_conflicts_v1 VALUES (?, ?, ?)",
                   (_identity(query), NOW, NOW + TTL))
    assert cache.get(query) is None


def test_warm_alias_and_identity_lookup_use_one_authoritative_read_each(tmp_path, monkeypatch):
    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    cache = MetadataCache(path, clock=lambda: NOW)
    assert cache.put(query, _film(801, "Night Crossing"))
    calls = []
    original = cache._read

    def read(sql, args):
        calls.append(sql)
        return original(sql, args)

    monkeypatch.setattr(cache, "_read", read)
    assert cache.get(query) is not None
    assert len(calls) == 1
    assert cache.get_identity("apple:movie:801") is not None
    assert len(calls) == 2


def test_concurrent_catalogue_workers_share_one_lookup(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import external_metadata_cache as metadata

    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    entered, joined, release = Event(), Event(), Event()
    calls = []
    real_wait = metadata._wait_for_catalogue_flight

    def wait(event, cancelled):
        joined.set()
        return real_wait(event, cancelled)

    monkeypatch.setattr(metadata, "_wait_for_catalogue_flight", wait)

    def lookup(q, cancelled):
        calls.append(q)
        entered.set()
        assert release.wait(5)
        return _film(801, "Night Crossing") | {"runtime": 5400}

    def resolve(q):
        return metadata.resolve_public_catalogue(
            q, cache=MetadataCache(path, clock=lambda: NOW), lookup=lookup,
            cancelled=lambda: False, network=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        leader = pool.submit(resolve, query)
        try:
            assert entered.wait(5)
            follower = pool.submit(resolve, ("film", "NIGHT CROSSING", 2024, 0))
            assert joined.wait(5)
        finally:
            release.set()
        first, second = leader.result(5), follower.result(5)
    assert first == second
    assert first["runtime"] == 5400
    assert calls == [query]


def test_catalogue_follower_timeout_and_cancellation_do_not_duplicate_or_cancel_leader(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import external_metadata_cache as metadata

    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    entered, release = Event(), Event()
    calls = []

    def lookup(q, cancelled):
        calls.append(q)
        entered.set()
        assert release.wait(5)
        assert not cancelled()
        return _film(801, "Night Crossing")

    def resolve(cancelled=lambda: False):
        return metadata.resolve_public_catalogue(
            query, cache=MetadataCache(path, clock=lambda: NOW), lookup=lookup,
            cancelled=cancelled, network=True)

    with ThreadPoolExecutor(max_workers=1) as pool:
        leader = pool.submit(resolve)
        try:
            assert entered.wait(5)
            monkeypatch.setattr(metadata, "_FLIGHT_WAIT", 0.0)
            assert resolve() is None
            assert resolve(lambda: True) is None
        finally:
            release.set()
        assert leader.result(5)["title"] == "Night Crossing"
    assert resolve()["title"] == "Night Crossing"
    assert calls == [query]


def test_failed_catalogue_attempt_releases_flight_for_retry(tmp_path):
    import external_metadata_cache as metadata

    query = ("film", "Night Crossing", 2024, 0)
    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: NOW)
    calls = []

    def lookup(q, cancelled):
        calls.append(q)
        if len(calls) == 1:
            raise TimeoutError("provider unavailable")
        return _film(801, "Night Crossing")

    assert metadata.resolve_public_catalogue(query, cache=cache, lookup=lookup,
                                              cancelled=lambda: False, network=True) is None
    assert metadata.resolve_public_catalogue(query, cache=cache, lookup=lookup,
                                              cancelled=lambda: False, network=True)["title"] == "Night Crossing"
    assert calls == [query, query]


def test_catalogue_flights_are_scoped_to_database_and_network_permission(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import external_metadata_cache as metadata

    query = ("film", "Night Crossing", 2024, 0)
    entered, release = Event(), Event()
    first = MetadataCache(tmp_path / "one.sqlite3", clock=lambda: NOW)
    second = MetadataCache(tmp_path / "two.sqlite3", clock=lambda: NOW)

    def lookup(q, cancelled):
        entered.set()
        assert release.wait(5)
        return _film(801, "Night Crossing")

    with ThreadPoolExecutor(max_workers=1) as pool:
        leader = pool.submit(metadata.resolve_public_catalogue, query, cache=first,
                             lookup=lookup, cancelled=lambda: False, network=True)
        try:
            assert entered.wait(5)
            assert metadata.resolve_public_catalogue(query, cache=first, lookup=lookup,
                                                      cancelled=lambda: False, network=False) is None
            result = metadata.resolve_public_catalogue(
                query, cache=second, lookup=lambda q, cancelled: _film(802, "Night Crossing"),
                cancelled=lambda: False, network=True)
            assert result["identity_id"] == "apple:movie:802"
        finally:
            release.set()
        assert leader.result(5)["identity_id"] == "apple:movie:801"


def test_sparse_updates_do_not_extend_individual_field_lifetime(tmp_path):
    now = [NOW]
    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    cache = MetadataCache(path, clock=lambda: now[0])
    assert cache.put(query, _film(801, "Night Crossing", description="An alpine lantern.") |
                     {"runtime": 5400, "provenance": {"runtime": "Wikidata", "description": "Apple"}})
    now[0] += TTL - 10
    assert cache.put(query, _film(801, "Night Crossing", description=None) |
                     {"genres": []})
    record = cache.get(query)
    assert record["runtime"] == 5400
    assert record["field_observed_at"]["runtime"] == NOW
    assert record["field_observed_at"]["description"] == NOW
    assert record["observed_at"] == now[0]
    now[0] += 10
    reopened = MetadataCache(path, clock=lambda: now[0])
    for record in (reopened.get(query), reopened.get_identity("apple:movie:801")):
        assert record["runtime"] is None
        assert record["description"] is None
        assert record["genres"] == []
        assert "runtime" not in record["provenance"]
        assert "runtime" not in record["field_observed_at"]
        assert record["refresh_required"] is True
    assert reopened.search("alpine lantern") == []
    assert reopened.search("night")[0]["runtime"] is None
    assert reopened.put(query, _film(801, "Night Crossing", description=None) |
                        {"runtime": 5500, "genres": []})
    result = reopened.get(query)
    assert result["runtime"] == 5500
    assert result["field_observed_at"]["runtime"] == now[0]
    assert result["description"] is None


def test_legacy_field_timestamps_default_to_original_observation(tmp_path):
    now = [NOW]
    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    cache = MetadataCache(path, clock=lambda: now[0])
    assert cache.put(query, _film(801, "Night Crossing") | {"runtime": 5400})
    with sqlite3.connect(path) as db:
        raw, = db.execute("SELECT metadata FROM external_metadata_v2").fetchone()
        payload = json.loads(raw)
        payload.pop("field_observed_at")
        db.execute("UPDATE external_metadata_v2 SET metadata=?", (json.dumps(payload),))
    now[0] += TTL - 1
    assert cache.put(query, _film(801, "Night Crossing", description=None))
    assert cache.get(query)["field_observed_at"]["runtime"] == NOW
    now[0] += 1
    assert cache.get(query)["runtime"] is None


def test_provider_cannot_supply_internal_field_timestamps(tmp_path):
    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: NOW)
    query = ("film", "Night Crossing", 2024, 0)
    assert cache.put(query, _film(801, "Night Crossing") |
                     {"runtime": 5400, "field_observed_at": {"runtime": NOW + TTL}})
    assert cache.get(query)["field_observed_at"]["runtime"] == NOW


def test_malformed_stored_field_timestamp_fails_closed(tmp_path):
    path = tmp_path / "external.sqlite3"
    cache = MetadataCache(path, clock=lambda: NOW)
    query = ("film", "Night Crossing", 2024, 0)
    assert cache.put(query, _film(801, "Night Crossing") | {"runtime": 5400})
    with sqlite3.connect(path) as db:
        raw, = db.execute("SELECT metadata FROM external_metadata_v2").fetchone()
        payload = json.loads(raw)
        payload["field_observed_at"]["runtime"] = NOW + 1
        db.execute("UPDATE external_metadata_v2 SET metadata=?", (json.dumps(payload),))
    result = cache.get(query)
    assert result["runtime"] is None
    assert result["refresh_required"] is True

    with sqlite3.connect(path) as db:
        payload["field_observed_at"]["runtime"] = -(10 ** 400)
        db.execute("UPDATE external_metadata_v2 SET metadata=?", (json.dumps(payload),))
    assert cache.get(query)["runtime"] is None


def test_weaker_newer_evidence_fills_gap_without_advancing_identity_or_alias(tmp_path):
    now = [NOW]
    path = tmp_path / "external.sqlite3"
    query = ("film", "Night Crossing", 2024, 0)
    cache = MetadataCache(path, clock=lambda: now[0])
    assert cache.put(query, _film(801, "Night Crossing", description="Strong evidence."))
    now[0] += 60
    assert cache.put(query, _film(801, "Night Crossing", description="Weaker evidence.") |
                     {"confidence": 0.93, "runtime": 5400,
                      "provenance": {"runtime": "Wikidata"}})
    result = MetadataCache(path, clock=lambda: now[0]).get(query)
    assert result["description"] == "Strong evidence."
    assert result["runtime"] == 5400
    assert result["field_observed_at"]["runtime"] == now[0]
    assert result["field_confidence"]["runtime"] == 0.93
    assert result["provenance"]["runtime"] == "Wikidata"
    assert result["confidence"] == 0.99
    assert result["observed_at"] == NOW
    assert result["expires_at"] == NOW + TTL
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT observed_at, expires_at FROM external_metadata_aliases_v1").fetchone() == (
            NOW, NOW + TTL)


def test_delayed_higher_field_rank_replaces_weaker_field_but_not_identity(tmp_path):
    now = [NOW]
    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: now[0])
    query = ("film", "Night Crossing", 2024, 0)
    assert cache.put(query, _film(801, "Night Crossing", description="Weak description.") |
                     {"confidence": 0.93})
    now[0] += 60
    assert cache.put(query, _film(801, "Night Crossing", description=None) |
                     {"runtime": 5400})
    assert cache.get(query)["field_confidence"]["description"] == 0.93
    assert cache.put(query, _film(801, "Night Crossing", description="Strong description.") |
                     {"runtime": 7200}, observed_at=NOW + 30)
    result = cache.get(query)
    assert result["description"] == "Strong description."
    assert result["runtime"] == 5400
    assert result["field_observed_at"]["description"] == NOW + 30
    assert result["field_confidence"]["description"] == 0.99
    assert result["observed_at"] == NOW + 60


def test_weaker_delayed_other_edition_does_not_contribute_fields(tmp_path):
    now = [NOW]
    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: now[0])
    query = ("film", "Night Crossing", 2024, 0)
    assert cache.put(query, _film(801, "Night Crossing", description=None))
    now[0] += 60
    other = ("film", "Night Crossing", 1990, 0)
    assert cache.put(other, _film(801, "Night Crossing", year=1990) |
                     {"confidence": 0.93, "runtime": 5400})
    assert cache.get(query)["runtime"] is None
    assert cache.get(query)["description"] is None
    assert cache.get(other) is None


def test_provider_cannot_set_field_rank_and_invalid_stored_rank_is_hidden(tmp_path):
    path = tmp_path / "external.sqlite3"
    cache = MetadataCache(path, clock=lambda: NOW)
    query = ("film", "Night Crossing", 2024, 0)
    assert cache.put(query, _film(801, "Night Crossing") |
                     {"confidence": 0.93, "runtime": 5400, "field_confidence": {"runtime": 1.0}})
    assert cache.get(query)["field_confidence"]["runtime"] == 0.93
    with sqlite3.connect(path) as db:
        raw, = db.execute("SELECT metadata FROM external_metadata_v2").fetchone()
        payload = json.loads(raw)
        payload["field_confidence"]["runtime"] = 1.1
        db.execute("UPDATE external_metadata_v2 SET metadata=?", (json.dumps(payload),))
    result = cache.get(query)
    assert result["runtime"] is None
    assert result["refresh_required"] is True


def test_direct_provider_ingest_never_creates_title_alias(tmp_path):
    path = tmp_path / "metadata.sqlite3"
    cache = MetadataCache(path, clock=lambda: NOW)
    query = ("film", "Night Crossing", 2024, 0)
    for provider_id in (801, 802):
        assert cache.put_identity(_film(provider_id, "Night Crossing") |
                                  {"confidence": 0.93, "match_basis": "direct_provider_record"})
    assert cache.get(query) is None
    assert {row["identity_id"] for row in cache.search("night")} == {"apple:movie:801", "apple:movie:802"}
    assert cache.put(query, _film(801, "Night Crossing") | {"runtime": 5400})
    assert cache.get(query)["runtime"] == 5400
    assert cache.put_identity(_film(801, "Night Crossing") |
                              {"confidence": 0.93, "match_basis": "direct_provider_record",
                               "runtime": 7200})
    assert cache.get(query)["runtime"] == 5400


def test_direct_provider_record_cannot_claim_or_refresh_qualified_alias(tmp_path):
    now = [NOW]
    cache = MetadataCache(tmp_path / "metadata.sqlite3", clock=lambda: now[0])
    query = ("film", "Night Crossing", 2024, 0)
    direct = _film(801, "Night Crossing") | {
        "confidence": 0.93, "match_basis": "direct_provider_record", "runtime": 5400}
    assert not cache.put(query, direct)
    assert cache.put(query, _film(801, "Night Crossing") | {"confidence": 0.93})
    now[0] += 60
    assert cache.put_identity(direct)
    result = cache.get(query)
    assert result["runtime"] == 5400
    assert result["match_basis"] == "exact_title_year_unique"
    assert result["observed_at"] == NOW


def _sparse_race_record():
    return {"kind": "film", "title": "The Great Race", "year": 1965,
            "provider": "Wikidata", "imdb_id": "tt0059243",
            "confidence": 0.99, "match_basis": "exact_title_year_unique",
            "runtime": 9600, "description": None, "genres": []}


def test_sparse_film_retry_supplements_only_corroborated_missing_work_facts(tmp_path):
    import external_metadata_cache as metadata

    now, calls = [NOW], []
    path = tmp_path / "external.sqlite3"
    query = ("film", "the great race", 1965, 0)
    cache = MetadataCache(path, clock=lambda: now[0])
    sparse = _sparse_race_record()
    assert cache.put(query, sparse)

    def lookup(q, cancelled):
        calls.append(q)
        return _film(123, "The Great Race", year=1965, description="A race around the world.") | {
            "imdb_id": sparse["imdb_id"], "runtime": 9000}

    def resolve(network=True):
        return metadata.resolve_public_catalogue(query, cache=MetadataCache(path, clock=lambda: now[0]),
                                                 lookup=lookup, cancelled=lambda: False, network=network)

    assert resolve()["description"] is None and not calls
    now[0] += metadata._SPARSE_RECHECK
    assert resolve(False)["description"] is None and not calls
    record = resolve()
    assert record["identity_id"] == "imdb:title:" + sparse["imdb_id"]
    assert record["description"] == "A race around the world." and record["genres"] == ["Drama"]
    assert record["runtime"] == 9600 and record["field_observed_at"]["runtime"] == NOW
    assert record["provenance"]["description"] == "Apple"
    assert record["field_observed_at"]["description"] == now[0]
    now[0] += metadata._SPARSE_RECHECK
    assert resolve()["description"] == record["description"] and calls == [query]


def test_sparse_film_failure_is_bounded_across_cache_instances(tmp_path, monkeypatch):
    import external_metadata_cache as metadata

    now, ticks, calls = [NOW], [100.0], []
    path = tmp_path / "external.sqlite3"
    query = ("film", "the great race", 1965, 0)
    cache = MetadataCache(path, clock=lambda: now[0])
    assert cache.put(query, _sparse_race_record())
    now[0] += metadata._SPARSE_RECHECK
    monkeypatch.setattr(metadata.time, "monotonic", lambda: ticks[0])

    def lookup(q, cancelled):
        calls.append(q)
        raise TimeoutError("provider unavailable")

    def resolve():
        return metadata.resolve_public_catalogue(query, cache=MetadataCache(path, clock=lambda: now[0]),
                                                 lookup=lookup, cancelled=lambda: False, network=True)

    assert resolve()["runtime"] == 9600 and calls == [query]
    ticks[0] += metadata._SPARSE_RECHECK - 1
    assert resolve()["runtime"] == 9600 and calls == [query]
    ticks[0] += 1
    assert resolve()["runtime"] == 9600 and calls == [query, query]
    assert cache.get(query)["observed_at"] == NOW


def test_sparse_retry_does_not_merge_distinct_provider_editions(tmp_path):
    import external_metadata_cache as metadata

    now = [NOW]
    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: now[0])
    query = ("film", "the great race", 1965, 0)
    record = _film(123, "The Great Race", year=1965, description=None) | {
        "imdb_id": "tt0059243", "genres": []}
    assert cache.put(query, record)
    now[0] += metadata._SPARSE_RECHECK
    result = metadata.resolve_public_catalogue(
        query, cache=cache, lookup=lambda q, c: dict(record, provider_id=456, description="Other edition."),
        cancelled=lambda: False, network=True)
    assert result is None and cache.get(query) is None
    assert cache.get_identity("apple:movie:123")["description"] is None
    assert cache.get_identity("apple:movie:456")["description"] == "Other edition."


def test_sparse_cross_provider_retry_preserves_existing_synopsis(tmp_path):
    import external_metadata_cache as metadata

    now = [NOW]
    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: now[0])
    query = ("film", "the great race", 1965, 0)
    record = _sparse_race_record() | {"description": "Existing verified description."}
    assert cache.put(query, record)
    now[0] += metadata._SPARSE_RECHECK
    result = metadata.resolve_public_catalogue(
        query, cache=cache,
        lookup=lambda q, c: _film(123, "The Great Race", year=1965, description="Different wording.") | {
            "imdb_id": record["imdb_id"], "genres": ["Comedy"]},
        cancelled=lambda: False, network=True)
    assert result["description"] == record["description"] and result["genres"] == ["Comedy"]
    assert result["field_observed_at"]["description"] == NOW
    assert result["provenance"]["description"] == "Wikidata"


def test_sparse_cross_provider_retry_rejects_conflicting_work_identity(tmp_path):
    import external_metadata_cache as metadata

    now = [NOW]
    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: now[0])
    query = ("film", "the great race", 1965, 0)
    record = _sparse_race_record()
    assert cache.put(query, record)
    now[0] += metadata._SPARSE_RECHECK
    result = metadata.resolve_public_catalogue(
        query, cache=cache, lookup=lambda q, c: _film(123, "The Great Race", year=1965) | {
            "imdb_id": "tt0000001"},
        cancelled=lambda: False, network=True)
    assert result is None and cache.get(query) is None
    assert cache.get_identity("imdb:title:" + record["imdb_id"])["description"] is None
    assert cache.get_identity("apple:movie:123")["imdb_id"] == "tt0000001"


def test_sparse_retry_cancellation_does_not_poison_retry_or_write(tmp_path):
    import external_metadata_cache as metadata

    now, stopped = [NOW], [False]
    cache = MetadataCache(tmp_path / "external.sqlite3", clock=lambda: now[0])
    query = ("film", "the great race", 1965, 0)
    record = _sparse_race_record()
    assert cache.put(query, record)
    now[0] += metadata._SPARSE_RECHECK

    def lookup(q, cancelled):
        stopped[0] = True
        return record | {"description": "Cancelled result."}

    assert metadata.resolve_public_catalogue(query, cache=cache, lookup=lookup,
                                              cancelled=lambda: stopped[0], network=True) is None
    assert cache.get(query)["description"] is None
    stopped[0] = False
    result = metadata.resolve_public_catalogue(
        query, cache=cache, lookup=lambda q, c: record | {"description": "Verified description.", "genres": ["Comedy"]},
        cancelled=lambda: stopped[0], network=True)
    assert result["description"] == "Verified description." and result["genres"] == ["Comedy"]


def test_search_limit_counts_valid_records_not_corrupt_candidates(tmp_path):
    path = tmp_path / "metadata.sqlite3"
    cache = MetadataCache(path, clock=lambda: NOW)
    assert cache.put_identity(_film(801, "Night Crossing"))
    assert cache.put_identity(_film(802, "Night Crossing") | {"confidence": 0.93})
    with sqlite3.connect(path) as db:
        db.execute("UPDATE external_metadata_v2 SET metadata=? WHERE identity_id=?",
                   ("{invalid", "apple:movie:801"))
    assert [row["identity_id"] for row in cache.search("night", limit=1)] == ["apple:movie:802"]


def test_expired_fts_candidate_does_not_hide_live_description_match(tmp_path):
    now = [NOW]
    path = tmp_path / "metadata.sqlite3"
    cache = MetadataCache(path, clock=lambda: now[0])
    query = ("film", "Night Crossing", 2024, 0)
    assert cache.put(query, _film(801, "Night Crossing", description="An alpine lantern."))
    now[0] += TTL - 10
    assert cache.put(query, _film(801, "Night Crossing", description=None))
    assert cache.put_identity(_film(802, "Other Film", description="Another alpine lantern.") |
                              {"confidence": 0.93})
    now[0] += 10
    with sqlite3.connect(path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='external_metadata_fts'").fetchone():
            return  # this SQLite build supports only title-prefix search
    assert [row["identity_id"] for row in cache.search("alpine lantern", limit=1)] == ["apple:movie:802"]


def test_non_fts_search_checks_all_tokens_before_applying_limit(tmp_path):
    path = tmp_path / "metadata.sqlite3"
    cache = MetadataCache(path, clock=lambda: NOW)
    assert cache.put_identity(_film(801, "Night Crossing"))
    assert cache.put_identity(_film(802, "Night Garden") | {"confidence": 0.93})
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE IF EXISTS external_metadata_fts")
    assert [row["identity_id"] for row in cache.search("night garden", limit=1)] == ["apple:movie:802"]
    assert cache.search("night impossible") == []
