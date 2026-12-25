"""Keep searching walks every page of every reviewed source (Refs #9183). Fake paged sources only."""
import json
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

import link_acquisition as links
import magnet_catalogue
import magnet_harvest
import magnet_sources

LICENSE = "https://creativecommons.org/licenses/by/4.0/"


class Archive:
    """Two paged catalogues; torrent bytes are just the identifier."""

    def __init__(self, media=0, texts=0, broken=(), rejected=()):
        self.items = {"media": [f"film{n:04}" for n in range(media)],
                      "texts": [f"book{n:04}" for n in range(texts)]}
        self.broken, self.rejected = set(broken), set(rejected)
        self.reads = []
        self.down = False

    def fetch(self, launcher, curl, url, limit, cancelled, deadline, **_):
        self.reads.append(url)
        if self.down:
            raise links.LinkError(502, "down")
        if "advancedsearch" in url:
            query = parse_qs(urlsplit(url).query)
            found = self.items["texts" if "mediatype:texts" in query["q"][0] else "media"]
            start = (int(query.get("page", ["1"])[0]) - 1) * links.ARCHIVE_PAGE_SIZE
            docs = [{"identifier": i, "title": f"night {i}", "licenseurl": LICENSE, "mediatype": "movies"}
                    for i in found[start:start + links.ARCHIVE_PAGE_SIZE]]
            return json.dumps({"response": {"docs": docs, "numFound": len(found)}}).encode()
        ident = url.split("/download/")[1].split("/")[0]
        if ident in self.broken:
            raise links.LinkError(502, "no torrent")
        return ident.encode()

    def row(self, candidate, data):
        ident = data.decode()
        if ident in self.rejected:
            raise links.LinkError(422, "refused")
        # A film and its book share one infohash: it must be listed once.
        return {**candidate, "id": f"{int(ident[4:]):040x}", "size": 5, "seeders": None,
                "source": "Internet Archive", "seed_provenance": "unknown"}


@pytest.fixture
def archive(monkeypatch, tmp_path):
    magnet_harvest.clear()
    fake = Archive()
    monkeypatch.setattr(links, "_archive_fetch", fake.fetch)
    monkeypatch.setattr(links, "archive_torrent_result", fake.row)
    monkeypatch.setattr(links, "archive_text_result", fake.row)
    monkeypatch.setattr(magnet_catalogue, "cached_results", lambda text, policy: [])
    fake.saved = []
    monkeypatch.setattr(magnet_catalogue, "commit_observations",
                        lambda provider, rows: fake.saved.extend(r["id"] for r in rows) or True)
    fake.registry = magnet_sources.Registry(tmp_path / "health.json")
    return fake


def keep_searching(fake, passes=20, **kwargs):
    for _ in range(passes):
        found = magnet_harvest.run(links, "launcher", "curl", "night", lambda: False,
                                   magnet_sources.DEFAULT_POLICY, registry=fake.registry, **kwargs)
        if not found.harvest["more"]:
            break
    return found


def test_every_item_on_every_page_of_every_source_is_collected_once(archive):
    archive.items = Archive(media=215, texts=70).items

    found = keep_searching(archive)

    ids = [row["id"] for row in found]
    assert len(ids) == len(set(ids)) == 215  # the 70 books share hashes with films
    assert set(archive.saved) == set(ids)
    assert found.harvest["sources"] == {"webtorrent": "exhausted", "archive": "exhausted",
                                        "archive_texts": "exhausted"}
    assert not found.harvest["more"]
    reads = len(archive.reads)
    assert len(keep_searching(archive)) == 215 and len(archive.reads) == reads  # nothing is read again


def test_refused_and_unreadable_items_are_reported_not_looped(archive):
    archive.items = Archive(media=40).items
    archive.broken, archive.rejected = {"film0003"}, {"film0004"}

    found = keep_searching(archive)

    assert len(found) == 38 and found.harvest["sources"]["archive"] == "incomplete"
    assert sum("film0003/" in url for url in archive.reads) == magnet_harvest.ATTEMPTS


def test_answer_and_passes_are_bounded(archive, monkeypatch):
    archive.items = Archive(media=200).items
    monkeypatch.setattr(magnet_harvest, "MAX_ROWS", 50)

    found = keep_searching(archive)

    assert len(found) == 50 and found.harvest["sources"]["archive"] == "capped"


def test_no_read_starts_when_the_deadline_would_cut_it_short(archive):
    session = magnet_harvest.Session(0)
    found = magnet_harvest.archive_pass(links, session, "archive", "l", "c", "night", lambda: False,
                                        magnet_harvest.time.monotonic() + magnet_harvest.RESERVE - 1)
    assert list(found) == [] and found.cursor.state == "more" and not archive.reads


def test_a_slow_source_keeps_its_rows_and_resumes_without_a_cooldown(archive, monkeypatch):
    archive.items = Archive(media=12).items
    quick = archive.fetch
    late = [0.0]  # simulated seconds each read costs, seen only by the pass

    def slow(*args, **kwargs):
        late[0] += 4.0
        return quick(*args, **kwargs)

    monkeypatch.setattr(links, "_archive_fetch", slow)

    class Clock:
        time = staticmethod(time.time)

        @staticmethod
        def monotonic():
            return time.monotonic() + late[0]

    monkeypatch.setattr(magnet_harvest, "time", Clock)

    first = keep_searching(archive, passes=1)
    assert 0 < len(first) < 12 and first.harvest["sources"]["archive"] == "more"
    assert archive.registry.ready("archive")
    for _ in range(12):
        late[0] = 0.0  # each new pass starts with its full budget
        found = keep_searching(archive, passes=1)
    assert len(found) == 12
    torrents = [url for url in archive.reads if "/download/" in url]
    assert len(torrents) == len(set(torrents))


def test_outage_cools_the_source_down_and_keeps_earlier_rows(archive):
    archive.items = Archive(media=80).items
    first = keep_searching(archive, passes=1)
    magnet_harvest.clear()
    archive.items = Archive(media=80).items
    session_rows = len(first)
    assert session_rows == 80  # one unhurried pass reads all three pages

    archive.down = True
    with pytest.raises(links.LinkError):
        keep_searching(archive, passes=1)
    reads = len(archive.reads)
    with pytest.raises(links.LinkError, match="cooling down"):
        keep_searching(archive, passes=1)
    assert len(archive.reads) == reads  # cooldown respected: no further egress


def test_portal_search_passes_more_through_link_jobs():
    seen = {}

    class Provider:
        def magnet_search_available(self):
            return True

        def search_magnets(self, value, cancelled, **options):
            seen.update(options)
            return []

    jobs = links.LinkJobs.__new__(links.LinkJobs)
    jobs.provider, jobs._closed = Provider(), False
    jobs.owner_active = lambda owner: True
    jobs.search_magnets("o", "night", more=True)
    assert seen == {"more": True}


class Heavy:
    """An Archive which honours rows/page and refuses pages over the real byte limit."""

    def __init__(self, count=70, giant=(), huge=(), exact=True, described=()):
        self.ids = [f"film{n:04}" for n in range(count)]
        self.giant, self.huge, self.exact = set(giant), set(huge), exact
        self.described = set(described)  # match only through their description
        self.queries = []

    def fetch(self, launcher, curl, url, limit, cancelled, deadline, **_):
        if "advancedsearch" not in url:
            return url.split("/download/")[1].split("/")[0].encode()
        query = parse_qs(urlsplit(url).query)
        self.queries.append(query["q"][0])
        found = self.ids if "mediatype:texts" not in query["q"][0] else []
        if "~1" not in query["q"][0] and not self.exact:
            found = []
        size, page = int(query["rows"][0]), int(query.get("page", ["1"])[0])
        docs = []
        for ident in found[(page - 1) * size:page * size]:
            doc = {"identifier": ident, "title": f"night {ident}", "licenseurl": LICENSE}
            if "description" in query["fl[]"]:
                doc["description"] = "x" * (600_000 if ident in self.giant else 100)
                if ident in self.described:
                    doc["title"], doc["description"] = "other", "night"
            elif ident in self.described:
                doc["title"] = "other"
            if ident in self.huge:  # too big even without a description
                doc["subject"] = "y" * 600_000
            docs.append(doc)
        raw = json.dumps({"response": {"docs": docs, "numFound": len(found)}}).encode()
        if len(raw) > limit:
            raise links.OversizedResponse("Archive response exceeded its size limit.")
        return raw


def heavy(archive, monkeypatch, **kwargs):
    fake = Heavy(**kwargs)
    monkeypatch.setattr(links, "_archive_fetch", fake.fetch)
    return fake


def test_oversized_pages_are_read_in_smaller_pieces_without_losing_items(archive, monkeypatch):
    fake = heavy(archive, monkeypatch, giant={"film0000", "film0041"}, described={"film0002"})

    found = keep_searching(archive)

    assert sorted(row["archive_id"] for row in found) == fake.ids
    assert found.harvest["sources"]["archive"] == "exhausted" and not found.harvest["more"]
    assert archive.registry.ready("archive")
    assert not any("~1" in q for q in fake.queries)  # one source had exact hits: no fuzzy at all
    assert len(fake.queries) < 60  # small pages only around the heavy items


def test_an_item_too_big_to_list_is_skipped_and_reported_not_an_outage(archive, monkeypatch):
    fake = heavy(archive, monkeypatch, count=40, huge={"film0002"})

    found = keep_searching(archive)

    assert sorted(row["archive_id"] for row in found) == [i for i in fake.ids if i != "film0002"]
    assert found.harvest["sources"]["archive"] == "incomplete"
    assert archive.registry.ready("archive")


def test_a_first_answer_survives_oversized_pages_and_later_searches_run(archive, monkeypatch):
    heavy(archive, monkeypatch, giant={"film0000"})

    for _ in range(2):  # a second query must not meet a cooldown
        found = links._archive_search_command("l", "c", "night", lambda: False, registry=archive.registry)
        assert len(found) == links.ARCHIVE_RESULT_LIMIT and not found.unavailable_sources
    assert archive.registry.ready("archive")


def test_fuzzy_words_are_only_the_fallback_when_exact_finds_nothing(archive, monkeypatch):
    fake = heavy(archive, monkeypatch, count=5, exact=False)

    first = links._archive_search_results("l", "c", "night", lambda: False, time.monotonic() + 20)
    assert len(first) == 5
    assert "~1" not in fake.queries[0] and "~1" in fake.queries[-1]
    fake.queries.clear()
    found = keep_searching(archive)
    assert len(found) == 5 and found.harvest["sources"]["archive"] == "exhausted"
    assert fake.queries[0].count("title:") == 1 and "creator:" not in fake.queries[0]  # titles first


def test_curl_size_refusal_is_its_own_error_not_an_outage(tmp_path):
    import sys
    script = tmp_path / "curl.py"
    script.write_text("raise SystemExit(63)\n")
    with pytest.raises(links.OversizedResponse):
        links._archive_fetch(sys.executable, str(script), "https://archive.org/x", 1000, lambda: False,
                             time.monotonic() + 5)


def test_a_source_skipped_for_cooldown_is_not_called_unreachable(archive):
    archive.items = Archive(media=3, texts=3).items
    expired = []

    class Resting:
        def ready(self, provider):
            return provider != "archive" or bool(expired)

        def record(self, provider, *, success):
            expired.append(provider)  # the cooldown ends while the pass is running
            return True

    found = magnet_harvest.run(links, "l", "c", "night", lambda: False, magnet_sources.DEFAULT_POLICY,
                               registry=Resting())

    assert found.harvest["sources"]["archive"] == "cooling" and expired
    assert any("mediatype%3Atexts" in url for url in archive.reads)
    assert not any("mediatype%3Amovies" in url for url in archive.reads)


def test_torrents_over_the_download_limit_are_counted_and_stay_reported(archive, monkeypatch):
    archive.items = Archive(media=8).items
    row = archive.row

    def sized(candidate, data):
        if data in (b"film0002", b"film0005"):
            raise links.LinkError(413, "too big")
        return row(candidate, data)

    monkeypatch.setattr(links, "archive_torrent_result", sized)

    assert keep_searching(archive).harvest["too_large"] == 2
    assert keep_searching(archive).harvest["too_large"] == 2  # already seen, still reported


def test_a_pass_stops_early_for_a_waiting_search_but_still_advances(archive):
    archive.items = Archive(media=20).items
    session = magnet_harvest.Session(0)
    links._SEARCH_WAITING.set()
    try:
        found = magnet_harvest.archive_pass(links, session, "archive", "l", "c", "night", lambda: False,
                                            time.monotonic() + 60)
    finally:
        links._SEARCH_WAITING.clear()

    assert found.cursor.state == "more" and found.cursor.offset and len(found) < 20


def test_a_new_search_waits_for_a_continuation_but_not_for_another_search(monkeypatch):
    monkeypatch.setattr(links, "SEARCH_YIELD_SECONDS", 5)
    links._take_search_slot(True)
    seen = []

    def finish_when_asked():
        seen.append(links._SEARCH_WAITING.wait(5))
        links._MAGNET_SEARCH_SLOT.release()

    holder = threading.Thread(target=finish_when_asked)
    holder.start()
    links._take_search_slot(False)
    holder.join(5)
    try:
        assert seen == [True] and not links.search_waiting()
        with pytest.raises(links.LinkError) as busy:
            links._take_search_slot(False)
        assert busy.value.status == 429
    finally:
        links._MAGNET_SEARCH_SLOT.release()


def test_a_page_size_found_to_fit_is_kept_for_the_following_pages():
    cursor = magnet_harvest.Cursor(rows=5, fit=5)
    for _ in range(8):
        magnet_harvest._advance(cursor, cursor.rows)
        assert cursor.rows == 5


def test_a_busy_slot_asks_to_be_tried_again_without_blaming_a_source(archive):
    archive.items = Archive(media=200).items
    first = keep_searching(archive, passes=1)
    links._take_search_slot(False)
    try:
        found = keep_searching(archive, passes=1)
    finally:
        links._release_search_slot()

    assert len(found) == len(first) and found.harvest["progress"] and found.harvest["more"]
    assert "unavailable" not in found.harvest["sources"].values()


def test_a_page_size_which_fitted_is_where_the_next_search_of_those_words_starts(archive, monkeypatch):
    archive.items = Archive(media=40).items
    asked = []

    def fetch(launcher, curl, url, limit, cancelled, deadline, **_):
        if "advancedsearch" in url:
            rows = int(parse_qs(urlsplit(url).query)["rows"][0])
            asked.append(rows)
            if rows > 5:
                raise links.OversizedResponse("too big")
            monkeypatch.setattr(links, "ARCHIVE_PAGE_SIZE", rows)
        try:
            return archive.fetch(launcher, curl, url, limit, cancelled, deadline)
        finally:
            monkeypatch.setattr(links, "ARCHIVE_PAGE_SIZE", 30)

    monkeypatch.setattr(links, "_archive_fetch", fetch)

    def search():
        asked.clear()
        magnet_harvest.first_listing(links, "l", "c", "night", lambda: False, time.monotonic() + 20,
                                     reserve=7.0, pages=1)
        return asked[0]

    assert search() == 30 and search() == 5
    magnet_harvest.clear()
    assert search() == 30


def test_title_matches_are_listed_first_and_wider_words_are_left_to_later_passes(archive):
    archive.items = Archive(media=3).items

    first = links._archive_search_results("l", "c", "night", lambda: False, time.monotonic() + 20)

    listings = [parse_qs(urlsplit(u).query)["q"][0] for u in archive.reads if "advancedsearch" in u]
    assert len(first) == 3 and first.partial_sources == ("archive",)
    assert len(listings) == 1 and "creator:" not in listings[0]


def test_a_slow_last_read_does_not_throw_away_the_rows_already_verified(monkeypatch):
    def slow(launcher, curl, text, cancelled, deadline):
        while (left := deadline - time.monotonic()) > 0:  # reads right up to its own limit
            time.sleep(min(left, .05))
        return [{"id": "a" * 40, "title": "night"}]

    monkeypatch.setattr(links, "SEARCH_SECONDS", 2)
    found = links._archive_search_command(
        "l", "c", "night", lambda: False,
        adapters={name: slow for name in ("webtorrent", "archive", "archive_texts")})

    assert [row["id"] for row in found] == ["a" * 40] and not found.unavailable_sources


@pytest.mark.parametrize("complete", [True, False])
def test_further_passes_still_ask_the_indexers_after_a_source_runs_out(archive, monkeypatch, complete):
    archive.items = Archive(media=40).items
    asked = []

    class Enrolled:
        def active(self):
            return ("endpoint",)

    def check(text, registry, endpoints, catalogue, read_policy, cancelled, deadline):
        asked.append(read_policy())
        return links.torznab_search.ReviewedResult((), True, complete)

    monkeypatch.setattr(links.torznab_enrollment, "Registry", Enrolled)
    monkeypatch.setattr(links.torznab_search, "search_enrolled_catalogues", check)

    first = keep_searching(archive)
    again = keep_searching(archive, passes=1)  # every source is exhausted by now

    want = "complete" if complete else "incomplete"
    assert first.indexer_coverage == again.indexer_coverage == want
    assert len(asked) >= 2 and all(policy == magnet_sources.Policy().read() for policy in asked)


def test_an_unreadable_indexer_list_stays_visible_on_a_further_pass(archive, monkeypatch):
    class Unreadable:
        def active(self):
            raise OSError("private")

    monkeypatch.setattr(links.torznab_enrollment, "Registry", Unreadable)

    assert keep_searching(archive, passes=1).indexer_coverage == "unavailable"


def test_slow_torrent_reads_end_the_first_answer_early_and_partial(archive, monkeypatch):
    archive.items = Archive(media=12).items
    clock = [1000.0]
    monkeypatch.setattr(links.time, "monotonic", lambda: clock[0])
    fetch = links._archive_fetch

    def slow(*args, **kwargs):
        data = fetch(*args, **kwargs)
        if "advancedsearch" not in args[2]:
            clock[0] += 4
        return data

    monkeypatch.setattr(links, "_archive_fetch", slow)

    first = links._archive_search_results("l", "c", "night", lambda: False, clock[0] + 20)

    assert len(first) == 4 and first.partial_sources == ("archive",)
    assert clock[0] == 1016  # no read starts in the last fifth


def test_torrents_are_read_side_by_side_within_bounds(archive, monkeypatch):
    archive.items = Archive(media=40, texts=20).items
    quick, lock = archive.fetch, threading.Lock()
    live, peak = [0], [0]
    overlapped = threading.Event()

    def fetch(launcher, curl, url, *args, **kwargs):
        if "/download/" not in url:
            return quick(launcher, curl, url, *args, **kwargs)
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
            if live[0] > 1:
                overlapped.set()
        try:
            overlapped.wait(2)  # holds the first read until a second joins it
            return quick(launcher, curl, url, *args, **kwargs)
        finally:
            with lock:
                live[0] -= 1

    monkeypatch.setattr(links, "_archive_fetch", fetch)

    found = keep_searching(archive)

    assert len(found) == 40 and not found.harvest["more"]
    assert 2 <= peak[0] <= 2 * magnet_harvest.TORRENT_READS
    assert live[0] == 0  # no read outlives its pass


def test_a_dead_source_is_not_hammered_side_by_side(archive, monkeypatch):
    archive.items = Archive(media=30).items
    archive.broken = set(archive.items["media"])
    session = magnet_harvest.Session(0)
    found = magnet_harvest.archive_pass(links, session, "archive", "l", "c", "night", lambda: False,
                                        time.monotonic() + 20)
    assert not found and found.partial_sources == ("archive",)
    assert sum("/download/" in url for url in archive.reads) == magnet_harvest.MAX_FAILED_IN_A_ROW
    assert found.refused


def test_a_pass_stopped_on_refused_reads_cools_the_source():
    recorded = []

    class Recording:
        def ready(self, _provider):
            return True

        def record(self, provider, *, success):
            recorded.append((provider, success))

    def refused(*_args):
        found = links.MagnetSearchResults([], partial_sources=("archive",))
        found.refused = True
        return found

    links._archive_search_command(
        "l", "c", "night", lambda: False, registry=Recording(),
        adapters={"webtorrent": lambda *_: [], "archive": refused, "archive_texts": lambda *_: []})

    assert ("archive", False) in recorded and ("archive", True) not in recorded


def test_a_walked_session_is_never_dropped_for_a_newcomer():
    magnet_harvest.clear()
    now = [0.0]

    def ask(key):
        return magnet_harvest.session_for((key,), magnet_harvest.Session, clock=lambda: now[0])

    walked = [ask(n) for n in range(magnet_harvest.MAX_SESSIONS)]
    assert ask("ninth") is None
    assert [ask(n) for n in range(magnet_harvest.MAX_SESSIONS)] == walked

    walked[3].finished = True  # nothing more to ask: its place is free at once
    assert ask("ninth") is not None and ask("tenth") is None

    now[0] = magnet_harvest.ACTIVE_SECONDS  # everyone else went quiet
    assert ask("tenth") is not None
    magnet_harvest.clear()


def test_a_ninth_search_is_told_busy_and_the_eight_keep_their_place(archive, monkeypatch):
    archive.items = Archive(media=215).items
    monkeypatch.setattr(magnet_harvest, "MAX_SESSIONS", 1)

    def ask(text):
        return magnet_harvest.run(links, "launcher", "curl", text, lambda: False,
                                  magnet_sources.DEFAULT_POLICY, registry=archive.registry)

    assert ask("night").harvest["more"]
    listed = [url for url in archive.reads if "advancedsearch" in url]
    with pytest.raises(links.LinkError) as refused:
        ask("night film")
    assert refused.value.status == 429
    ask("night")
    again = [url for url in archive.reads if "advancedsearch" in url]
    assert len(set(again)) == len(again) and again[:len(listed)] == listed
