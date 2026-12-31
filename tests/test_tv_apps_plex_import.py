"""Moving a home from Plex: nothing lost without being named, nothing newer overwritten, undone exactly."""
import hashlib
import json
import sqlite3
import zipfile

import pytest

import importers
import plex_library_db
import plex_library_import as move
from plex_library_db import PlexLibraryError
from plex_library_fixture import AT, DB_NAME, PlexFixture, row
from tv_apps_store import MAX_USERS, Play, Store, user_id

GB = 10 ** 9
OWNER = user_id("Owner")


@pytest.fixture
def store(tmp_path):
    made = Store(tmp_path / "state" / "tv-apps.sqlite3")
    yield made
    made.close()


@pytest.fixture
def plex(tmp_path):
    return PlexFixture(tmp_path / DB_NAME)


def records(store):
    """Everything the house keeps, apart from the import's own notes."""
    return [line for line in store._db.iterdump() if line.startswith("INSERT") and "plex_" not in line]


def only(rows, name):
    found = [r for r in rows if r["name"] == name]
    assert len(found) == 1, rows
    return found[0]


def balanced(report):
    """Whatever Plex had either arrives or is named; nothing disappears quietly."""
    lost = dict.fromkeys(report["in"], 0)
    for entry in (*report["unmatched"], *report["kept"]):
        assert entry["why"]
        for name, amount in entry["lost"].items():
            lost[name] += amount
    for person in report["people"]:
        if person["why"]:
            for name, amount in person["in"].items():
                lost[name] += amount
    assert {n: report["out"].get(n, 0) + lost[n] for n in report["in"]} == report["in"]
    return True


# -- the whole move ------------------------------------------------------
def home(plex):
    """A family's Plex on Windows, and this house's files, reorganised since."""
    plex.account(77, "Kid")                     # a managed user: an account with no plex.tv sign-in
    heat = plex.item(1, "Heat", (r"D:\Films\Heat (1995)\Heat.1995.mkv", 9 * GB, 10200), year=1995)
    alien = plex.item(1, "Alien", (r"D:\Films\Alien (1979)\Alien.mkv", 8 * GB, 7000), year=1979)
    show = plex.show("The Wire", year=2002)
    one = plex.episode(show, 1, 1, (r"\\nas\tv\The Wire\Season 1\The.Wire.S01E01.mkv", 2 * GB, 3700), title="The Target")
    two = plex.episode(show, 1, 2, (r"\\nas\tv\The Wire\Season 1\The.Wire.S01E02.mkv", 2 * GB + 1, 3500))
    plex.item(1, "Never Seen", (r"D:\Films\Never.mkv", 5, 100), year=2000)
    plex.seen(heat, count=3, rating=10)
    plex.seen(alien, at=1234.5)
    plex.seen(one, 77, count=1)
    plex.seen(two, 77, at=600)
    plex.seen(heat, 77, count=1)
    house = [row("Heat (1995)/Heat.1995.mkv", 9 * GB, 10200.2), row("sci-fi/a.mkv", 8 * GB, 7000),
             row("The Wire/S1/The Wire - 1x01.mkv", GB, 3700.4), row("The Wire/Season 1/The.Wire.S01E02.mkv", GB, 3500)]
    return house


def test_a_family_moves_with_its_marks_places_counts_and_favourites(plex, store):
    house = home(plex)
    made = move.plan(plex.save(), house, store)
    assert store.users() == [] and made.report["changes"] == 5      # planning wrote nothing
    assert made.report["in"] == made.report["out"] == {
        "watched": 3, "views": 5, "resume": 2, "ratings": 1, "favourites": 1}
    assert made.report["how"] == {"path": 3, "size": 1, "title": 1} and made.report["notes"] == []
    assert balanced(made.report) and json.loads(json.dumps(made.report)) == made.report

    receipt = move.apply(made)
    heat, alien, one, two = (r["content_key"] for r in house)
    assert receipt.changed == 5
    assert store.plays(OWNER) == {
        heat: Play(heat, played=True, count=3, favourite=True, last=AT), alien: Play(alien, 1234.5, last=AT)}
    assert store.plays(user_id("Kid")) == {
        one: Play(one, played=True, count=1, last=AT), two: Play(two, 600.0, last=AT),
        heat: Play(heat, played=True, count=1, last=AT)}


def test_importing_twice_changes_nothing_and_undo_puts_everything_back(plex, store):
    store.ensure_user("Owner")
    house = home(plex)
    source = plex.save()
    store.put_play(OWNER, Play(house[1]["content_key"], 50.0, last=AT - 9, audio=2, subtitle=3))
    before = records(store)
    receipt = move.apply(move.plan(source, house, store))
    after = records(store)
    assert store.play(OWNER, house[1]["content_key"]) == Play(house[1]["content_key"], 1234.5, last=AT, audio=2, subtitle=3)
    again = move.plan(source, house, store)
    assert again.report["changes"] == 0 and again.report["out"] == again.report["in"]
    assert move.apply(again).id == "" and records(store) == after

    assert [r.id for r in move.receipts(store)] == [receipt.id]     # found again after a restart
    assert move.undo(move.receipts(store)[0]) == {"restored": 5, "kept": []}
    assert records(store) == before and move.receipts(store) == []
    with pytest.raises(PlexLibraryError, match="already undone"):
        move.undo(receipt)
    assert move.apply(move.plan(source, house, store)).changed == 5     # and it can be brought in again


def test_a_failure_part_way_leaves_nothing_behind(plex, store):
    house = home(plex)
    made = move.plan(plex.save(), house, store)
    before = list(store._db.iterdump())
    store._db.execute("CREATE TEMP TRIGGER full BEFORE INSERT ON plays WHEN (SELECT count(*) FROM plays) >= 4 "
                      "BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(sqlite3.IntegrityError, match="disk full"):
        move.apply(made)
    assert list(store._db.iterdump()) == before


def test_undo_leaves_what_was_watched_since(plex, store):
    house = home(plex)
    receipt = move.apply(move.plan(plex.save(), house, store))
    alien = house[1]["content_key"]
    store.update_play(OWNER, alien, position=5000.0, last=AT + 500)
    assert move.undo(receipt) == {"restored": 4, "kept": [{"person": "Owner", "name": "Alien (1979)"}]}
    assert store.plays(OWNER) == {alien: Play(alien, 5000.0, last=AT + 500)}
    assert [u.name for u in store.users()] == ["Owner"]     # Kid held nothing else and is gone again


# -- older never beats newer ---------------------------------------------
@pytest.mark.parametrize("local, expected", [
    (Play("k", 900.0, last=AT + 10), Play("k", 900.0, True, 2, last=AT + 10)),             # newer place stays
    (Play("k", 900.0, last=AT - 10), Play("k", 60.0, True, 2, last=AT)),                   # older place moves on
    (Play("k", 900.0), Play("k", 900.0, True, 2)),                                         # no date: not ours to judge
    (Play("k", last=AT + 10), Play("k", last=AT + 10)),                                    # marked unwatched here later
    (Play("k", 0.0, True, 5, True, AT + 10), Play("k", 0.0, True, 5, True, AT + 10)),
    (Play("k", favourite=True), Play("k", 60.0, True, 2, True, AT)),
    (Play("k", audio=2), Play("k", 60.0, True, 2, last=AT, audio=2)),
    (Play("k"), Play("k")),                     # what an app's "mark unwatched" leaves: blank, without a date
    (None, Play("k", 60.0, True, 2, last=AT)),
])
def test_newer_history_here_wins(local, expected):
    assert move.merge(local, move.Incoming(60.0, True, 2, AT), None, "k") == expected


def test_a_second_import_never_revives_what_was_changed_here(plex, store):
    house = home(plex)
    source = plex.save()
    move.apply(move.plan(source, house, store))
    heat = house[0]["content_key"]
    store.put_play(OWNER, Play(heat))           # marked unwatched and taken off the favourites
    made = move.plan(source, house, store)
    assert made.report["changes"] == 0 and balanced(made.report)
    assert only(made.report["kept"], "Heat (1995)")["code"] == "newer"
    move.apply(made)
    assert store.play(OWNER, heat) == Play(heat)


# -- one file, several items; one item, several files --------------------
def test_a_film_in_two_parts_resumes_in_the_right_part(plex, store):
    film = plex.item(1, "Epic", [("/m/Epic (1970)/epic cd1.avi", 700, 3600), ("/m/Epic (1970)/epic cd2.avi", 701, 3500)],
                     year=1970)
    plex.seen(film, at=4000)
    house = [row("Epic (1970)/epic cd1.avi", 700, 3600), row("Epic (1970)/epic cd2.avi", 701, 3500)]
    made = move.plan(plex.save(), house, store)
    move.apply(made)
    assert store.plays(OWNER) == {house[1]["content_key"]: Play(house[1]["content_key"], 400.0, last=AT)}
    assert made.report["out"] == {"resume": 1}


def test_a_file_with_two_episodes_is_watched_only_when_both_are(plex, store):
    show = plex.show("Duo")
    file = ("/tv/Duo/Duo S01E01-E02.mkv", 900, 2600)
    first, second = plex.episode(show, 1, 1, file), plex.episode(show, 1, 2, file)
    plex.account(2, "Both")
    plex.seen(first, count=1)
    plex.seen(first, 2, count=1)
    plex.seen(second, 2, count=2)
    house = [row("Duo/Duo S01E01-E02.mkv", 900, 2600)]
    made = move.plan(plex.save(), house, store)
    move.apply(made)
    key = house[0]["content_key"]
    assert store.plays(OWNER) == {}
    assert store.play(user_id("Both"), key).played
    assert only(made.report["kept"], "Duo S01E01")["code"] == "shared" and balanced(made.report)


def test_a_re_encoded_file_with_two_episodes_follows_the_same_rule(plex, store):
    """Found by its title, not its size: the house's index knows only the first episode's number."""
    show = plex.show("Duo")
    file = (r"D:\old\Duo S01E01-E02.mkv", 900, 2600)
    first, second = plex.episode(show, 1, 1, file), plex.episode(show, 1, 2, file)
    plex.account(2, "Both")
    plex.seen(first, count=1)
    for number in (first, second):
        plex.seen(number, 2, count=1)
    house = [row("Duo/Season 1/duo.1x01-02.mkv", 400, 2610)]
    made = move.plan(plex.save(), house, store)
    move.apply(made)
    assert store.plays(OWNER) == {} and store.play(user_id("Both"), house[0]["content_key"]).played
    assert made.report["unmatched"] == [] and only(made.report["kept"], "Duo S01E01")["code"] == "shared"


def test_every_version_of_a_film_gets_the_mark(plex, store):
    film = plex.item(1, "Tall", ("/m/Tall/Tall 4k.mkv", 50, 6000), ("/m/Tall/Tall sd.mkv", 40, 6001), year=2001)
    plex.seen(film, count=1)
    house = [row("Tall/Tall 4k.mkv", 50, 6000), row("Tall/Tall sd.mkv", 40, 6001)]
    move.apply(move.plan(plex.save(), house, store))
    assert {p.played for p in store.plays(OWNER).values()} == {True} and len(store.plays(OWNER)) == 2


# -- never a guess -------------------------------------------------------
@pytest.mark.parametrize("film, house, code", [
    (("Heat", 1995, ("/x/heat.mkv", 1, 10200)), [("Heat (1986)/heat86.mkv", 2, 6000)], "absent"),
    (("Heat", 1995, ("/x/a.mkv", 1, 10200)), [("Heat (1995)/Heat (1995).mkv", 2, 600)], "different"),
    (("Heat", 1995, ("/x/a.mkv", 1, 10200)), [("Heat.mkv", 2, 9000)], "unclear"),
    (("Heat", 1995, ("/x/a.mkv", 1, 10200)), [("a/Heat (1995).mkv", 2, 9000), ("b/Heat (1995).mkv", 3, 9500)], "unclear"),
    (("Gone", 1990, ("/x/Season 01/S01E01.mkv", 1, 1300)), [("Season 01/S01E01.mkv", 2, 1300)], "absent"),
])
def test_what_cannot_be_told_apart_is_named_not_matched(plex, store, film, house, code):
    title, year, file = film
    plex.seen(plex.item(1, title, file, year=year), count=1)
    made = move.plan(plex.save(), [row(*r) for r in house], store)
    assert only(made.report["unmatched"], f"{title} ({year})")["code"] == code
    assert made.report["out"] == {} and balanced(made.report) and move.apply(made).id == ""


def test_series_with_the_same_name_are_told_apart_by_year_or_not_at_all(plex, store):
    old, new = plex.show("Ghosts", year=2019), plex.show("Ghosts", year=2021)
    plex.seen(plex.episode(old, 1, 1, ("/a/1.mkv", 1, 1700)), count=1)
    plex.seen(plex.episode(new, 1, 1, ("/b/1.mkv", 2, 1700)), count=2)
    source = plex.save()
    assert move.plan(source, [row("Ghosts/Ghosts S01E01.mkv", 9, 1700)], store).report["out"] == {}
    made = move.plan(source, [row("Ghosts (2021)/Ghosts S01E01.mkv", 9, 1700)], store)
    assert made.report["out"] == {"watched": 1, "views": 2} and balanced(made.report)


def test_a_series_folder_counts_only_when_the_length_agrees(plex, store):
    show = plex.show("The Wire")
    for number in (1, 2):
        plex.seen(plex.episode(show, 1, number, (f"/old/{number}.mkv", number, 3600)), count=1)
    made = move.plan(plex.save(), [row("The Wire/tw.s01e01.mkv", 9, 3620), row("The Wire/tw.s01e02.mkv", 8, 2400)], store)
    assert made.report["how"] == {"title": 1} and made.report["unmatched"][0]["name"] == "The Wire S01E02"


def test_history_of_a_film_plex_no_longer_has_still_finds_its_file(plex, store):
    plex.seen("plex://movie/abc", count=1)
    plex._add("metadata_item_views", account_id=1, guid="plex://movie/abc", metadata_type=1, title="Brazil",
              originally_available_at=477_792_000)
    plex.seen("plex://movie/unknown", count=1)
    made = move.plan(plex.save(), [row("Brazil (1985).mkv", 9, 8000)], store)
    assert made.report["out"] == {"watched": 1, "views": 1}
    assert "only its id" in only(made.report["unmatched"], "plex://movie/unknown")["why"]


def test_public_ids_in_folder_names_match_newer_and_older_agents(plex, store):
    new = plex.item(1, "Localised Name", ("/x/1.mkv", 1, 100))
    plex.tag(new, "tmdb://949")
    old = plex.item(1, "Other Name", ("/x/2.mkv", 2, 100), guid="com.plexapp.agents.imdb://tt0078748?lang=en")
    plex.seen(new, count=1)
    plex.seen(old, count=1)
    made = move.plan(plex.save(), [row("Heat {tmdb-949}/h.mkv", 8, 101), row("Alien [imdbid-tt0078748].mkv", 9, 101)], store)
    assert made.report["how"] == {"id": 2} and made.report["out"]["watched"] == 2


def test_ratings_of_a_whole_series_are_kept_for_later_and_said_so(plex, store):
    show = plex.show("The Wire")                # none of its episodes are here, so there is nothing to put it on
    plex.seen(show, count=9, rating=10)
    made = move.plan(plex.save(), [row("a.mkv", 1, 1)], store)
    assert made.report["unmatched"][0]["name"] == "The Wire" and made.report["in"] == {"ratings": 1, "favourites": 1}
    assert balanced(made.report)


def test_a_rating_nothing_shows_yet_is_said_to_be_only_saved(plex, store):
    plex.seen(plex.item(1, "Heat", ("/m/Heat.mkv", 1, 100), year=1995), rating=8)
    made = move.plan(plex.save(), [row("Heat.mkv", 1, 100)], store)
    assert made.report["out"] == {"ratings": 1} and "below 10" in made.report["notes"][0]


def test_a_favourite_series_is_the_same_series_the_tv_apps_show(plex, store):
    import tv_apps_library
    wire, gone = plex.show("The Wire"), plex.show("Gone Show")
    plex.episode(wire, 1, 1, ("/tv/The Wire/Season 1/The Wire S01E01.mkv", 5, 3600))
    plex.episode(gone, 1, 1, ("/tv/Gone/1.mkv", 6, 3600))
    plex.seen(wire, count=9, rating=10)
    plex.seen(gone, rating=10)
    house = [row("The Wire/Season 1/The Wire S01E01.mkv", 5, 3600), row("Wired/Wired S01E01.mkv", 7, 3600)]
    made = move.plan(plex.save(), house, store)
    move.apply(made)
    series = next(i for i in tv_apps_library.Snapshot(house).items.values() if i.name == "The Wire" and i.kind == "Series")
    assert store.plays(OWNER) == {series.saved_as: Play(series.saved_as, favourite=True)}
    assert made.report["unmatched"][0]["why"] == "none of its episodes are here" and balanced(made.report)


# -- playlists and collections -------------------------------------------
@pytest.mark.parametrize("old", [False, True])
def test_playlists_and_collections_keep_their_order_and_name_what_is_missing(plex, store, old):
    import tv_apps_library
    plex.account(2, "Kid")
    films = [plex.item(1, name, (f"/m/{name}.mkv", size, 5000), year=2000, library_section_id=1)
             for size, name in enumerate(("Alpha", "Bravo", "Charlie", "Missing"), 1)]
    show = plex.show("The Wire", library_section_id=2)
    plex.episode(show, 1, 1, ("/tv/The Wire S01E01.mkv", 50, 3600))
    alpha, bravo, charlie, missing = films
    plex.playlist("Friday", charlie, missing, alpha, charlie)
    plex.playlist("Kid's", bravo, account=2)
    plex.playlist("Unwatched", uri="library://x/directory/all?unwatched=1")
    plex.collection("Letters", alpha, bravo, old=old)
    plex.collection("Clever", smart=True, old=old)
    plex.collection("Series", show, section=2, old=old)
    house = [row(f"{n}.mkv", size, 5000) for size, n in enumerate(("Alpha", "Bravo", "Charlie"), 1)]
    house.append(row("The Wire/The Wire S01E01.mkv", 50, 3600))
    a, b, c, _episode = (r["content_key"] for r in house)
    series = next(i.id for i in tv_apps_library.Snapshot(house).items.values() if i.kind == "Series")
    source, before = plex.save(), records(store)
    made = move.plan(source, house, store)
    assert made.report["in"] == {"playlists": 3, "playlist_items": 5, "collections": 3, "collection_items": 3}
    assert made.report["out"] == {"playlists": 2, "playlist_items": 4, "collections": 2, "collection_items": 3}
    assert balanced(made.report)
    assert {(r["list"], r["name"], r["code"]) for r in made.report["unmatched"]} == {
        ("Friday", "Missing (2000)", "absent"), ("Unwatched", "Unwatched", "smart"), ("Clever", "Clever", "smart")}

    receipt = move.apply(made)
    assert receipt.changed == 4 and [u.name for u in store.users()] == ["Kid", "Owner"]
    shared = [("BoxSet", "Letters", (a, b)), ("BoxSet", "Series", (series,))]
    assert [(x.kind, x.name, x.entries) for x in move.lists(store, OWNER)] == [*shared, ("Playlist", "Friday", (c, a, c))]
    assert [(x.kind, x.name, x.entries) for x in move.lists(store, user_id("Kid"))] == [*shared, ("Playlist", "Kid's", (b,))]
    assert move.apply(move.plan(source, house, store)).id == ""
    assert move.undo(receipt) == {"restored": 4, "kept": []}
    assert records(store) == before


def test_older_collections_that_share_a_name_stay_apart(plex, store):
    film = plex.item(1, "Alpha", ("/m/Alpha.mkv", 1, 5000), year=2000, library_section_id=1)
    other = plex.item(1, "Bravo", ("/m/Bravo.mkv", 2, 5000), year=2000, library_section_id=2)
    plex.collection("Best", film, section=1, old=True)
    plex.collection("Best", other, section=2, old=True)
    house = [row("Alpha.mkv", 1, 5000), row("Bravo.mkv", 2, 5000)]
    move.apply(move.plan(plex.save(), house, store))
    assert {x.entries for x in move.lists(store, OWNER)} == {(r["content_key"],) for r in house}


def test_what_changes_between_the_preview_and_the_import_is_respected(plex, store):
    house = home(plex)
    plex.playlist("Friday", 1)
    source = plex.save()
    move.apply(move.plan(source, house, store))
    alien = house[1]["content_key"]
    early = move.plan(source, house, store)
    store.update_play(OWNER, alien, position=5000.0, last=AT + 500)
    with store.transaction() as db:
        db.execute("DELETE FROM plex_seen")
        db.execute("UPDATE lists SET name='Saturday'")
    move.apply(early)
    assert store.play(OWNER, alien) == Play(alien, 5000.0, last=AT + 500)
    assert [x.name for x in move.lists(store, OWNER)] == ["Saturday"]


def test_a_playlist_changed_here_stays_as_it_is(plex, store):
    film = plex.item(1, "Alpha", ("/m/Alpha.mkv", 1, 5000), year=2000)
    plex.playlist("Friday", film)
    source, house = plex.save(), [row("Alpha.mkv", 1, 5000)]
    receipt = move.apply(move.plan(source, house, store))
    with store.transaction() as db:
        db.execute("UPDATE lists SET name='Saturday'")
    made = move.plan(source, house, store)
    assert only(made.report["kept"], "Friday")["code"] == "newer" and balanced(made.report)
    assert move.apply(made).id == "" and move.lists(store, OWNER)[0].name == "Saturday"
    assert move.undo(receipt)["kept"] == [{"person": "Owner", "name": "Friday"}]


# -- people --------------------------------------------------------------
def test_people_can_be_renamed_left_out_and_must_have_names(plex, store):
    film = plex.item(1, "Heat", ("/x/Heat.mkv", 1, 100), year=1995)
    plex.account(5, "kid@example.test")
    plex.account(6, "Friend")
    for account in (1, 5, 6, 99):
        plex.seen(film, account, count=1)
    house, source = [row("Heat.mkv", 1, 100)], plex.save()
    made = move.plan(source, house, store, people={"KID@example.test": "Sam", "Friend": ""})
    assert {(p["plex"], p["house"]) for p in made.report["people"]} == {
        ("Owner", "Owner"), ("kid@example.test", "Sam"), ("Friend", ""), ("", "")}
    assert "account 99" in next(p["why"] for p in made.report["people"] if p["account"] == 99)
    assert balanced(made.report)
    move.apply(made)
    assert [u.name for u in store.users()] == ["Owner", "Sam"]
    clash = move.plan(source, house, store, people={"Friend": "owner"}).report["people"]
    assert sum(bool(p["why"]) for p in clash) == 2          # Friend cannot be Owner as well; nobody is merged
    with pytest.raises(PlexLibraryError, match="nobody called Nobody|nobody called nobody"):
        move.plan(source, house, store, people={"Nobody": "X"})


def test_a_full_house_takes_nobody_more_and_says_who_was_left_out(plex, store):
    for number in range(MAX_USERS):
        store.ensure_user(f"Person {number}")
    house = home(plex)
    made = move.plan(plex.save(), house, store)
    assert all("as many as it can hold" in p["why"] for p in made.report["people"])
    assert balanced(made.report) and move.apply(made).id == ""


# -- the file itself -----------------------------------------------------
def test_a_copy_taken_while_plex_ran_is_read_whole_and_left_untouched(plex, store, tmp_path):
    house = home(plex)
    copy = plex.copy_while_running(tmp_path / "copy")
    alone = tmp_path / "alone"
    alone.mkdir()
    (alone / DB_NAME).write_bytes(copy.read_bytes())

    def state(folder):
        return {f.name: (hashlib.sha256(f.read_bytes()).digest(), f.stat().st_mtime_ns) for f in folder.iterdir()}
    before = state(copy.parent)
    assert move.plan(copy, house, store).report["out"]["watched"] == 3
    assert move.plan(copy.parent, house, store).report["out"]["watched"] == 3
    assert state(copy.parent) == before
    with pytest.raises(PlexLibraryError):       # the main file without its newest pages holds no tables at all
        move.plan(alone / DB_NAME, house, store)


def test_a_zip_and_a_dated_backup_in_a_folder_are_found(plex, store, tmp_path):
    house = home(plex)
    source = plex.save()
    packed = tmp_path / "plex.zip"
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(source, f"Databases/{DB_NAME}-2026-12-28")
        archive.writestr("Databases/com.plexapp.plugins.library.blobs.db", b"x")
        archive.writestr(f"../../{DB_NAME}-2020-01-01", b"old")
    assert move.plan(packed, house, store).report["file"] == f"{DB_NAME}-2026-12-28"
    folder = tmp_path / "Plex Media Server" / "Plug-in Support" / "Databases"
    folder.mkdir(parents=True)
    source.rename(folder / f"{DB_NAME}-2026-12-25")
    assert move.plan(tmp_path, house, store).report["out"]["watched"] == 3


def test_wrong_files_are_explained(plex, tmp_path):
    source = plex.save()
    whole = source.read_bytes()

    def explain(name, data):
        path = tmp_path / name
        path.write_bytes(data)
        with pytest.raises(PlexLibraryError) as error:
            plex_library_db.read(path)
        return str(error.value)
    assert "cut short" in explain("short.db", whole[:len(whole) // 2])
    assert "cut short" in explain("stub.db", whole[:60])
    assert "empty" in explain("empty.db", b"")
    assert "encrypted" in explain("locked.db", hashlib.sha256(b"x").digest() * 200)
    assert "belongs beside" in explain(DB_NAME + "-wal", b"x")
    assert "damaged" in explain("bad.db", whole[:1024] + b"\xff" * (len(whole) - 1024))
    other = sqlite3.connect(tmp_path / "other.db")
    other.execute("CREATE TABLE blobs (id)")
    other.commit()
    other.close()
    assert "pictures" in explain("blobs.db", (tmp_path / "other.db").read_bytes())
    with pytest.raises(PlexLibraryError, match="no file called"):
        plex_library_db.read(tmp_path / "nowhere.db")


def test_times_written_by_older_versions_are_understood():
    assert plex_library_db.when("2016-04-01 20:15:00") == 1459541700.0
    assert plex_library_db.when(AT) == AT and plex_library_db.when("soon") is None and plex_library_db.when(-5) is None


# -- command line and upload ---------------------------------------------
@pytest.fixture
def computer(tmp_path, monkeypatch, plex):
    """This computer's own library index and state folder."""
    import library_index_v2
    house = home(plex)
    index = tmp_path / "library.sqlite3"
    db = library_index_v2._open(index)
    columns = library_index_v2.ENTRY_COLUMNS
    db.executemany(f"INSERT INTO entries({','.join(columns)},updated_seq) VALUES ({','.join('?' * len(columns))},1)",
                   [tuple(r[c] for c in columns) for r in ({**r, "ino": "1"} for r in house)])
    db.commit()
    db.close()
    monkeypatch.setattr(library_index_v2, "DEFAULT_DB", index)
    monkeypatch.setattr(move.paths, "state_dir", lambda: tmp_path / "state")
    return plex.save()


def test_the_index_file_gives_series_the_ids_the_running_house_uses(computer, tmp_path, monkeypatch):
    """The command line has no live indexer: folder names and sharing come from the settings instead."""
    import library_folders
    monkeypatch.setattr(move.config_read, "read_config", lambda _path: {
        "library_folders": [library_folders.LibraryFolder("f", str(tmp_path), "Kino").to_config()]})
    tree = move._shelves(move.library_index_v2.DEFAULT_DB)
    assert {i.name for i in tree.items.values() if i.kind == "Series"} == {"The Wire"}
    monkeypatch.setattr(move.config_read, "read_config", lambda _path: {})
    assert move._shelves(move.library_index_v2.DEFAULT_DB).listed == ()       # nothing is shared


def test_command_line_previews_applies_and_undoes(computer, tmp_path, capsys):
    assert importers.main(["plex", str(computer), "--person", "Kid=Sam"]) == 0
    said = capsys.readouterr().out
    assert "Kid -> Sam (new here): 2 of 2 watched marks" in said and "Dry run: nothing written" in said
    assert importers.main(["plex", str(computer), "--person", "Kid=Sam", "--apply"]) == 0
    store = Store(tmp_path / "state" / "tv-apps.sqlite3")
    try:
        assert len(store.plays(user_id("Sam"))) == 3
        assert importers.main(["plex", "--undo"]) == 0
        assert "5 item(s) put back" in capsys.readouterr().out and store.users() == []
    finally:
        store.close()
    assert importers.main(["plex", "--undo"]) == 1


def test_a_preview_leaves_no_trace_on_this_computer(computer, tmp_path):
    assert importers.main(["plex", str(computer)]) == 0
    assert importers.main(["plex", "--undo"]) == 1
    assert not (tmp_path / "state").exists()


def test_an_uploaded_database_gives_the_usual_counts_and_the_full_report(computer):
    payload = computer.read_bytes()
    preview = importers.run_upload("plex", payload)
    assert (preview["exported"], preview["matched"], preview["unmatched"], preview["applied"]) == (4, 4, 0, False)
    done = importers.run_upload("plex", payload, apply_changes=True)
    assert done["applied"] and done["changed"] == 5 and json.dumps(done)
    assert importers.run_upload("plex", payload, apply_changes=True)["changed"] == 0
    with pytest.raises(importers.ImportError_, match="cut short"):
        importers.run_upload("plex", payload[:5000])
