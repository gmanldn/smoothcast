"""Durable public magnet catalogue storage, using no network."""
import base64

from magnet_catalogue import Catalogue, has_observation, identity


def test_identity_deduplicates_v1_encodings():
    raw = bytes(range(20))
    assert identity(raw.hex().upper()) == identity(base64.b32encode(raw).decode()) == raw
    assert identity("magnet:?xt=urn:btih:" + raw.hex()) is None
    assert identity("a" * 64) is None


def test_catalogue_restart_and_clock_regression(tmp_path):
    path = tmp_path / "catalogue" / "magnets.sqlite"
    now = [100]
    row = {"id": "ab" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/3.0/"}
    db = Catalogue(path, clock=lambda: now[0])
    assert db.observe("archive", [row]) == 1
    now[0] = 200
    assert db.observe("archive", [{**row, "title": "Updated title"}]) == 1
    now[0] = 150
    assert db.observe("archive", [row]) == 1
    assert Catalogue(path).lookup(row["id"]) == [
        {"provider": "archive", "title": "Updated title", "size": 42,
         "license": row["license"], "first_seen": 100, "last_seen": 200}]


def test_catalogue_rejects_unreviewed_or_unlicensed_rows(tmp_path):
    db = Catalogue(tmp_path / "catalogue" / "magnets.sqlite")
    row = {"id": "ab" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/3.0/"}
    assert db.observe("unknown", [row]) == 0
    assert db.observe("archive", [{**row, "license": "unknown"},
                                  {**row, "id": "magnet:?tr=secret"},
                                  {**row, "size": True}]) == 0
    assert db.lookup(row["id"]) == []


def test_background_ingestion_persists_only_public_fields(tmp_path, monkeypatch):
    from concurrent.futures import Future
    import magnet_catalogue as mc

    pending = Future()
    jobs = []

    class Runtime:
        def scope(self, **_kw):
            return None

        def submit(self, lane, scope, fn):
            assert lane == "disk"
            jobs.append(fn)
            return pending

    monkeypatch.setattr(mc.task_runtime, "shared", lambda: Runtime())
    monkeypatch.setattr(mc.paths, "state_dir", lambda: tmp_path)
    row = {"id": "ab" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/3.0/",
           "tracker": "private credential", "query": "private query"}
    assert mc.enqueue_observations("archive", [row])
    path = tmp_path / "magnet-catalogue" / "catalogue.sqlite"
    assert not path.exists()
    row["title"] = "Mutated"
    pending.set_result(jobs[0](None))
    saved = Catalogue(path).lookup(row["id"])
    assert saved[0]["title"] == "Open film"
    assert "tracker" not in saved[0] and "query" not in saved[0]


def test_index_backfills_and_tracks_title_changes(tmp_path):
    now = [100]
    path = tmp_path / "catalogue" / "magnets.sqlite"
    db = Catalogue(path, clock=lambda: now[0])
    row = {"id": "ab" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/3.0/"}
    db.observe("archive", [row])
    db.observe("webtorrent", [row])
    results = db.search("open film")
    assert len(results) == 1 and results[0]["id"] == row["id"]
    assert results[0]["seeders"] is None
    assert db.search("open film", providers=()) == []
    assert db.search("open film", providers=("webtorrent",))[0]["provider"] == "webtorrent"
    now[0] = 200
    db.observe("archive", [{**row, "title": "New documentary"}])
    assert db.search("open film", providers=("archive",)) == []
    assert Catalogue(path).search("new documentary")[0]["title"] == "New documentary"
    db.observe("archive", [{**row, "id": "cd" * 20}])
    assert len(db.search("open film")) == 2
    assert len(db.search("open film", limit=1)) == 1
    assert db.search('"""***') == []
    assert db.search("open OR documentary") == []


def test_search_without_catalogue_does_not_create_storage(tmp_path):
    path = tmp_path / "catalogue" / "magnets.sqlite"
    assert Catalogue(path).search("open film") == []
    assert not path.exists()


def test_write_retry_only_retries_lock_contention():
    import sqlite3
    import magnet_catalogue as mc

    class Scope:
        cancelled = False

        def wait(self, delay):
            waits.append(delay)
            return False

    class Writer:
        def observe(self, provider, rows):
            calls.append((provider, rows))
            if len(calls) < 3:
                error = sqlite3.OperationalError("locked")
                error.sqlite_errorcode = getattr(sqlite3, "SQLITE_BUSY", 5)
                raise error
            return len(rows)

    calls, waits = [], []
    batch = ({"id": "ab" * 20},)
    assert mc._write_with_retry(Writer(), "archive", batch, Scope())
    assert calls == [("archive", batch)] * 3
    assert waits == [0.05, 0.2]


def test_write_retry_does_not_retry_permanent_errors_or_cancelled_work():
    import sqlite3
    import magnet_catalogue as mc

    class Scope:
        cancelled = False

        def wait(self, delay):
            raise AssertionError("permanent failure must not retry")

    class Writer:
        def observe(self, provider, rows):
            calls.append(provider)
            error = sqlite3.OperationalError("disk full")
            error.sqlite_errorcode = getattr(sqlite3, "SQLITE_FULL", 13)
            raise error

    calls = []
    scope = Scope()
    assert not mc._write_with_retry(Writer(), "archive", (), scope)
    scope.cancelled = True
    assert not mc._write_with_retry(Writer(), "archive", (), scope)
    assert calls == ["archive"]


def test_search_falls_back_to_like_without_fts5(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    db = Catalogue(tmp_path / "catalogue" / "magnets.sqlite", clock=lambda: 100)
    lic = "https://creativecommons.org/licenses/by/3.0/"
    db.observe("archive", [{"id": "ab" * 20, "title": "Open film 100%", "size": 1, "license": lic},
                           {"id": "cd" * 20, "title": "Open filmx", "size": 2, "license": lic}])

    def no_fts(_db):
        raise sqlite3.OperationalError("no such module: fts5")
    monkeypatch.setattr(Catalogue, "_ensure_title_index", staticmethod(no_fts))
    results = db.search("open film")
    assert {r["id"] for r in results} == {"ab" * 20, "cd" * 20}
    assert results[0]["source"] == "Cached archive" and results[0]["seeders"] is None
    assert len(db.search("open film", limit=1)) == 1
    assert db.search("open film", limit=0) == [] and db.search("open", limit=101) == []
    assert db.search("open", providers=("webtorrent",)) == []
    assert db.search("open OR documentary") == []
    with closing(sqlite3.connect(db.path)) as conn:
        assert len(Catalogue._like_rows(conn, ["100%"], ("archive", "webtorrent"))) == 1
        assert Catalogue._like_rows(conn, ["1_0"], ("archive", "webtorrent")) == []
        assert Catalogue._like_rows(conn, ["%"], ("archive", "webtorrent"))[0][2] == "Open film 100%"
        assert len(Catalogue._like_rows(conn, ["%"], ("archive", "webtorrent"))) == 1


def test_fallback_matches_unicode_titles_and_decomposed_queries(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    db = Catalogue(tmp_path / "catalogue" / "magnets.sqlite", clock=lambda: 100)
    lic = "https://creativecommons.org/licenses/by/3.0/"
    titles = ("Amélie", "ÉTÉ À PARIS", "Ærø Film", "Straße", "CAFE\u0301")
    assert db.observe("archive", [
        {"id": f"{i:040x}", "title": title, "size": 1, "license": lic}
        for i, title in enumerate(titles, 1)]) == len(titles)
    assert db.observe("archive_texts", [
        {"id": "aa" * 20, "title": "Björk 100%", "size": 1, "license": lic}]) == 1

    def no_fts(_db):
        raise sqlite3.OperationalError("no such module: fts5")

    monkeypatch.setattr(Catalogue, "_ensure_title_index", staticmethod(no_fts))
    for query, title in (("amelie", titles[0]), ("Ame\u0301lie", titles[0]),
                         ("été paris", titles[1]), ("aero", titles[2]),
                         ("strasse", titles[3]), ("café", titles[4])):
        assert [row["title"] for row in db.search(query)] == [title]
    assert [row["title"] for row in db.search("bjork", providers=("archive_texts",))] == ["Björk 100%"]
    assert db.search("bjork", providers=("archive",)) == []
    with closing(sqlite3.connect(db.path)) as conn:
        assert len(Catalogue._like_rows(conn, ["100%"], ("archive_texts",))) == 1
        assert Catalogue._like_rows(conn, ["1_0"], ("archive_texts",)) == []


def test_commit_acknowledgement_survives_reopening(tmp_path, monkeypatch):
    import magnet_catalogue as mc

    monkeypatch.setattr(mc.paths, "state_dir", lambda: tmp_path)
    row = {"id": "ab" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/3.0/",
           "query": "not retained"}
    assert mc.commit_observations("archive", [row])
    path = tmp_path / "magnet-catalogue" / "catalogue.sqlite"
    reopened = Catalogue(path)
    assert reopened.lookup(row["id"])[0]["title"] == "Open film"
    assert "query" not in reopened.lookup(row["id"])[0]
    assert mc.commit_observations("archive", [row])
    assert len(reopened.lookup(row["id"])) == 1


def test_commit_failure_is_not_acknowledged(tmp_path, monkeypatch):
    import sqlite3
    import magnet_catalogue as mc

    reports = []
    monkeypatch.setattr(mc.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(mc.error_log, "log_throttled", lambda *a, **kw: reports.append(kw["code"]))

    def fail(self, provider, rows):
        assert self.timeout == 0.15
        raise sqlite3.OperationalError("database locked")

    monkeypatch.setattr(Catalogue, "observe", fail)
    assert not mc.commit_observations("archive", [{"id": "ab" * 20}])
    assert reports == ["media.catalogue_write"]


def test_equal_timestamp_observations_converge_in_any_order(tmp_path):
    from itertools import permutations

    common = {"id": "ab" * 20, "title": "Open film", "size": 42,
              "license": "https://creativecommons.org/licenses/by/3.0/"}
    rows = [common, {**common, "title": "Open film restored"},
            {**common, "title": "Open film restored", "size": 84}]
    expected = None
    for index, order in enumerate(permutations(rows)):
        db = Catalogue(tmp_path / str(index) / "catalogue.sqlite", clock=lambda: 100)
        for row in order:
            db.observe("archive", [row])
        state = db.lookup(common["id"])
        if expected is None:
            expected = state
        assert state == expected
        db.observe("archive", list(reversed(order)))
        assert db.lookup(common["id"]) == state
    assert expected[0]["title"] == "Open film restored"
    assert expected[0]["size"] == 84


def test_newest_metadata_wins_independent_of_arrival_order(tmp_path):
    row = {"id": "cd" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/3.0/"}
    for index, timestamps in enumerate(((100, 200), (200, 100))):
        path = tmp_path / str(index) / "catalogue.sqlite"
        for timestamp in timestamps:
            db = Catalogue(path, clock=lambda timestamp=timestamp: timestamp)
            db.observe("archive", [{**row, "title": "New" if timestamp == 200 else "Z old"}])
        saved = Catalogue(path).lookup(row["id"])[0]
        assert saved["title"] == "New"
        assert saved["first_seen"] == 100
        assert saved["last_seen"] == 200


def test_search_returns_partial_rows_when_deadline_interrupts(tmp_path, monkeypatch):
    import magnet_catalogue
    db = Catalogue(tmp_path / "catalogue" / "magnets.sqlite", clock=lambda: 100)
    lic = "https://creativecommons.org/licenses/by/3.0/"
    db.observe("archive", [{"id": f"{n:040x}", "title": f"Open film {n}", "size": 1, "license": lic}
                           for n in range(1, 801)])
    assert len(db.search("open film", limit=5)) == 5
    monkeypatch.setattr(magnet_catalogue, "_SEARCH_DEADLINE", -1.0)
    results = db.search("open film", limit=5)
    assert 1 <= len(results) <= 5
    assert all(r["source"] == "Cached archive" and r["seeders"] is None for r in results)
    assert len({r["id"] for r in results}) == len(results)


def test_cached_provenance_survives_restart_and_rejects_unsafe_ids(tmp_path):
    path = tmp_path / "catalogue" / "magnets.sqlite"
    lic = "https://creativecommons.org/licenses/by/4.0/"
    film = {"id": "ab" * 20, "title": "Open film", "size": 42, "license": lic,
            "kind": "film", "archive_id": "open-film-2026",
            "seeders": 99, "tracker": "private", "query": "private"}
    cat = Catalogue(path, clock=lambda: 100)
    assert cat.observe("archive", [film, {**film, "id": "cd" * 20,
                       "title": "Open music", "kind": "music",
                       "archive_id": "../unsafe"}]) == 2
    result = Catalogue(path).search("open film")[0]
    assert result["kind"] == "film" and result["archive_id"] == "open-film-2026"
    assert result["source"] == "Cached archive" and result["seeders"] is None
    assert "tracker" not in result and "query" not in result
    result = Catalogue(path).search("open music")[0]
    assert result["kind"] == "music" and "archive_id" not in result
    assert cat.observe("webtorrent", [film]) == 1
    result = cat.search("open film", providers=("webtorrent",))[0]
    assert result["kind"] == "film" and "archive_id" not in result


def test_legacy_writer_does_not_attach_old_details_to_new_metadata(tmp_path):
    from contextlib import closing
    import sqlite3

    path = tmp_path / "catalogue" / "magnets.sqlite"
    row = {"id": "ab" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/4.0/",
           "kind": "film", "archive_id": "open-film"}
    cat = Catalogue(path, clock=lambda: 100)
    cat.observe("archive", [row])
    assert cat.search("open film")[0]["archive_id"] == "open-film"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE observations SET title=?, last_seen=? WHERE infohash=?",
                   ("Open music", 200, bytes.fromhex(row["id"])))
    fresh = Catalogue(path).search("open music")[0]
    assert fresh["kind"] == "unknown" and "archive_id" not in fresh
    Catalogue(path, clock=lambda: 300).observe("archive", [
        {**row, "title": "Open music", "kind": "music", "archive_id": "open-music"}])
    fresh = Catalogue(path).search("open music")[0]
    assert fresh["kind"] == "music" and fresh["archive_id"] == "open-music"


def test_old_catalogue_schema_remains_readable_without_inventing_metadata(tmp_path):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "catalogue.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE observations (
            infohash BLOB NOT NULL, provider TEXT NOT NULL, title TEXT NOT NULL,
            license TEXT NOT NULL, size INTEGER NOT NULL, first_seen INTEGER NOT NULL,
            last_seen INTEGER NOT NULL, PRIMARY KEY (infohash, provider)) WITHOUT ROWID""")
        db.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (bytes.fromhex("ab" * 20), "archive", "Open film",
                    "https://creativecommons.org/licenses/by/4.0/", 42, 100, 100))
    result = Catalogue(path).search("open film")[0]
    assert result["kind"] == "unknown" and "archive_id" not in result


def test_reviewed_publisher_observation_expires_and_future_timestamps_refuse_freshness(
        tmp_path, monkeypatch):
    import magnet_catalogue as mc

    monkeypatch.setattr(mc.paths, "state_dir", lambda: tmp_path)
    row = {"id": "ab" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/3.0/"}
    db = Catalogue(tmp_path / "magnet-catalogue" / "catalogue.sqlite", clock=lambda: 1000)
    assert db.observe("webtorrent", [row]) == 1
    assert has_observation("webtorrent", row["id"], max_age=100, now=1000)
    assert has_observation("webtorrent", row["id"], max_age=100, now=1100)
    assert not has_observation("webtorrent", row["id"], max_age=100, now=1101)
    assert not has_observation("webtorrent", row["id"], max_age=100, now=999)
    assert not has_observation("webtorrent", "cd" * 20, max_age=100, now=1000)


def test_every_reviewed_provider_survives_fts_and_fallback(tmp_path, monkeypatch):
    import sqlite3
    import magnet_catalogue as mc

    providers = ("archive", "publisher-a", "publisher-b", "webtorrent")
    monkeypatch.setattr(mc, "_PROVIDERS", frozenset(providers))
    db = Catalogue(tmp_path / "catalogue" / "magnets.sqlite", clock=lambda: 100)
    common = {"id": "aa" * 20, "title": "Open film", "size": 42,
              "license": "https://creativecommons.org/licenses/by/4.0/"}
    for provider in providers:
        assert db.observe(provider, [common]) == 1
    for provider, digest in zip(providers[1:], ("bb", "cc", "dd")):
        assert db.observe(provider, [{**common, "id": digest * 20}]) == 1
    assert db.observe("unreviewed", [common]) == 0

    expected = {digest * 20 for digest in ("aa", "bb", "cc", "dd")}
    assert {r["id"] for r in db.search("open film", limit=4)} == expected
    assert len(db.search("open film", limit=2)) == 2
    assert {r["id"] for r in db.search("open film", providers=("publisher-b",))} == {
        "aa" * 20, "cc" * 20}
    assert db.search("open film", providers=("unreviewed",)) == []

    def no_fts(_db):
        raise sqlite3.OperationalError("no such module: fts5")

    monkeypatch.setattr(Catalogue, "_ensure_title_index", staticmethod(no_fts))
    assert {r["id"] for r in db.search("open film", providers=providers, limit=4)} == expected
    assert len(db.search("open film", limit=2)) == 2
    assert all(r["seeders"] is None for r in db.search("open film"))


def test_retained_title_variants_exact_first_and_policy(tmp_path):
    cat = Catalogue(tmp_path / "catalogue.sqlite", clock=lambda: 100)
    licence = "https://creativecommons.org/licenses/by/4.0/"
    def row(n, title):
        return {"id": f"{n:040x}", "title": title, "size": 42, "license": licence}

    assert cat.observe("archive", [row(1, "Star light"), row(2, "Starlight"),
                                   row(3, "Starlight documentary"), row(4, "Northern lights 2020"),
                                   row(5, "Café noir"), row(6, "Star bright light")]) == 6
    assert cat.observe("webtorrent", [row(2, "Starlight"), row(7, "Starlight special")]) == 2
    joined = cat.search("star light", providers=("archive",), limit=8)
    assert joined[0]["id"] == row(1, "")["id"]
    assert {r["id"] for r in joined} >= {row(1, "")["id"], row(2, "")["id"]}
    split = cat.search("starlight", providers=("archive",), limit=8)
    assert split[0]["title"].startswith("Starlight")
    assert "Star light" in {r["title"] for r in split}
    assert "Star bright light" not in {r["title"] for r in split}
    assert len({r["id"] for r in cat.search("starlight")}) == len(cat.search("starlight"))
    assert cat.search("star light", limit=1)[0]["title"] in {"Star light", "Star bright light"}
    assert [r["title"] for r in cat.search("northern ligh")] == ["Northern lights 2020"]
    assert cat.search("northern lights 202") == []
    assert [r["title"] for r in cat.search("Cafe\u0301 noir")] == ["Café noir"]
    assert all(r["provider"] == "archive" and r["seeders"] is None for r in joined + split)
    assert cat.search("star OR starlight") == []
    assert cat.search("starlight", providers=()) == []


def test_optional_title_variant_timeout_retains_exact_hits(tmp_path, monkeypatch):
    import sqlite3

    cat = Catalogue(tmp_path / "catalogue.sqlite", clock=lambda: 100)
    row = {"id": "ab" * 20, "title": "Star light", "size": 42,
           "license": "https://creativecommons.org/licenses/by/4.0/"}
    assert cat.observe("archive", [row]) == 1
    original = Catalogue._fts_rows
    calls = []

    def search(db, expression, allowed, limit, *, ranked):
        calls.append(expression)
        if len(calls) == 2:
            raise sqlite3.OperationalError("interrupted")
        return original(db, expression, allowed, limit, ranked=ranked)

    monkeypatch.setattr(Catalogue, "_fts_rows", staticmethod(search))
    result = cat.search("star light")
    assert [r["id"] for r in result] == [row["id"]]
    assert len(calls) == 2
    calls.clear()
    assert cat.search("star light", limit=1)[0]["id"] == row["id"]
    assert len(calls) == 1
