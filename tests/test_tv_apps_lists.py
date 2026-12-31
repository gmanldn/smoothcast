"""TV apps: playlists, one person's own, and collections, the house's, over the real listener and index.

What the pages should answer was read off a real server with the same lists.
"""
import json

import pytest
from tv_apps_shelf import Shelf, copy_clips, folder, indexed, make_clip, make_picture, make_song

import plex_library_import
import tv_apps_library
import tv_apps_lists

FILMS = ("Heat (1995)/Heat (1995).mp4", "Alien (1979)/Alien (1979).mp4", "Untold/Untold.mp4", "Brazil (1985)/Brazil (1985).mp4")


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    root = tmp_path_factory.mktemp("media")
    clip = make_clip(root / "clip.mp4")
    copy_clips(clip, root / "films", FILMS)
    copy_clips(clip, root / "shows", ("Alpha/Season 1/Alpha S01E01.mp4", "Alpha/Season 1/Alpha S01E02.mp4"))
    for film, colour in (("Heat (1995)", "red"), ("Alien (1979)", "blue")):
        make_picture(root / "films" / film / "poster.jpg", colour=colour)
    make_song(root / "songs/Ana/Blue/01.mp3", title="Sky", artist="Ana", album="Blue", genre="Jazz", track=1)
    make_picture(root / "songs/Ana/Blue/cover.jpg")
    return root


@pytest.fixture
def house(media, tmp_path):
    made = Shelf(tmp_path, index=indexed(tmp_path, *(folder(n, media / n) for n in ("films", "shows", "songs"))))
    # A still clock: a scan shows at once, where a busy library would wait a moment before it is read again.
    made.service.library = tv_apps_library.Library(lambda: made.index, clock=lambda: 0.0)
    made.sign_in("Ben")
    made.ben = made.token, made.user
    made.sign_in("Ana")
    yield made
    made.close()


def keep(house, kind, name, *names, owner=""):
    """Write a list the way a move from Plex does."""
    keys = [house.find(n).saved_as if isinstance(n, str) else n[0] for n in names]
    ident = tv_apps_library.item_id(kind, owner + name)
    with house.service.store.transaction() as db:
        for statement in plex_library_import.SCHEMA:
            db.execute(statement)
        db.execute("INSERT OR REPLACE INTO lists VALUES (?,?,?,?,?,'')", (ident, owner, kind, name, json.dumps(keys)))
    return ident


@pytest.fixture
def lists(house):
    return {"night": keep(house, "Playlist", "Film Night", "Heat", "Alpha S01E02", "Alien", "Heat", owner=house.user),
            "songs": keep(house, "Playlist", "Songs", "Sky", owner=house.user),
            "best": keep(house, "BoxSet", "The Best", "Heat", "Alpha", "Untold", "Alien")}


def test_a_house_without_lists_has_no_empty_pages(house):
    assert house.names("/UserViews") == ["Movies", "Shows", "Music"]
    keep(house, "Playlist", "Gone", ("qh:no-such-file",), owner=house.user)
    assert house.names("/UserViews") == ["Movies", "Shows", "Music"]


def test_playlists_and_collections_have_a_page_each(house, lists):
    views = {v["Name"]: v for v in house.get("/UserViews")["Items"]}
    assert list(views) == ["Movies", "Shows", "Music", "Collections", "Playlists"]
    assert [(views[n]["Type"], views[n]["CollectionType"], views[n]["ChildCount"]) for n in ("Collections", "Playlists")] \
        == [("CollectionFolder", "boxsets", 1), ("UserView", "playlists", 2)]
    for deep in ("", "&recursive=true&sortBy=SortName"):
        assert house.names(f"/Items?parentId={views['Playlists']['Id']}{deep}") == ["Film Night", "Songs"]
        assert house.names(f"/Items?parentId={views['Collections']['Id']}{deep}") == ["The Best"]
    assert house.names(f"/Items/Latest?parentId={views['Playlists']['Id']}") == []
    assert house.names(f"/Items?recursive=true&includeItemTypes=BoxSet&parentId={views['Shows']['Id']}") == ["The Best"]
    assert house.names(f"/Items?recursive=true&includeItemTypes=BoxSet&parentId={views['Music']['Id']}") == []
    assert house.names("/UserViews/GroupingOptions") == ["Movies", "Shows", "Music"]


def test_a_playlist_keeps_its_order_and_repeats(house, lists):
    order = ["Heat", "Alpha S01E02", "Alien", "Heat"]
    told = house.get(f"/Playlists/{lists['night']}/Items")
    assert [i["Name"] for i in told["Items"]] == order and told["TotalRecordCount"] == 4
    assert all(i["PlaylistItemId"] == i["Id"] for i in told["Items"])
    assert house.names(f"/Users/{{u}}/Items?ParentId={lists['night']}&Limit=300&Fields=MediaSources") == order
    assert house.names(f"/Items?parentId={lists['night']}&sortBy=SortName") == ["Alpha S01E02", "Alien", "Heat", "Heat"]
    part = house.get(f"/Playlists/{lists['night']}/Items?startIndex=1&limit=2")
    assert ([i["Name"] for i in part["Items"]], part["TotalRecordCount"]) == (order[1:3], 4)


def test_a_collection_comes_by_release_and_opens_into_its_series(house, lists):
    assert house.names(f"/Items?parentId={lists['best']}") == ["Alpha", "Untold", "Alien", "Heat"]
    deep = f"/Items?parentId={lists['best']}&recursive=true&filters=IsNotFolder&sortBy=SortName"
    assert house.names(deep) == ["Alpha S01E01", "Alpha S01E02", "Alien", "Heat", "Untold"]
    assert house.names(f"/Items/{house.find('Heat').id}/Collections") == ["The Best"]
    assert house.names(f"/Items/{house.find('Brazil').id}/Collections") == []


def test_their_own_pages(house, lists):
    night, songs, best = (house.get(f"/Users/{{u}}/Items/{lists[name]}") for name in ("night", "songs", "best"))
    assert (night["Type"], night["MediaType"], night["ChildCount"], night["RecursiveItemCount"]) == ("Playlist", "Video", 4, 4)
    assert (night["UserData"]["UnplayedItemCount"], night["UserData"]["Played"]) == (4, False)
    assert night["RunTimeTicks"] == night["CumulativeRunTimeTicks"] > 0
    assert songs["MediaType"] == "Audio" and "UnplayedItemCount" not in songs["UserData"]
    assert (best["Type"], best["MediaType"], best["DisplayOrder"], best["UserData"]["UnplayedItemCount"]) == (
        "BoxSet", "Unknown", "PremiereDate", 5)
    assert not (night["CanDelete"] or best["CanDelete"])
    assert house.get(f"/Playlists/{lists['night']}/Users/{{u}}")["CanEdit"] is False
    assert [a["Name"] for a in house.get(f"/Items/{lists['night']}/Ancestors")] == ["Playlists", "Media Folders"]
    assert house.get("/Items/Counts")["BoxSetCount"] == 1


def test_lists_are_found_marked_and_liked_like_anything_else(house, lists):
    assert house.names("/Items?searchTerm=night") == ["Film Night"]
    assert [h["Name"] for h in house.get("/Search/Hints?searchTerm=best")["SearchHints"]] == ["The Best"]
    assert house.names("/Items?recursive=true&includeItemTypes=Playlist&mediaTypes=Audio") == ["Songs"]
    assert house.json("POST", f"/UserPlayedItems/{lists['best']}")["Played"] is True
    assert house.get(f"/Items/{house.find('Heat').id}")["UserData"]["Played"] is True
    house.json("POST", f"/UserFavoriteItems/{lists['night']}")
    assert house.names("/Items?recursive=true&isFavorite=true") == ["Film Night"]


def test_nobody_else_finds_a_persons_playlist(house, lists):
    mine = house.get("/UserViews")["Items"][-1]["Id"]
    picture = house.get(f"/Items/{lists['night']}")["ImageTags"]["Primary"]
    house.token, house.user = house.ben
    assert house.names("/UserViews") == ["Movies", "Shows", "Music", "Collections"]
    assert "Film Night" not in house.names("/Items?recursive=true") and house.names("/Items?searchTerm=night") == []
    assert house.names("/Items?recursive=true&includeItemTypes=Playlist") == []
    assert house.get("/Search/Hints?searchTerm=night")["TotalRecordCount"] == 0
    for ident in (lists["night"], mine):
        for method, path in (
                ("GET", "/Items/{}"), ("GET", "/Users/{{u}}/Items/{}"), ("GET", "/Playlists/{}"), ("GET", "/Playlists/{}/Items"),
                ("GET", "/Playlists/{}/Users"), ("GET", "/Playlists/{}/Users/{{u}}"), ("GET", "/Items/{}/Ancestors"),
                ("GET", "/Items/{}/Collections"), ("GET", "/Items/{}/Similar"), ("GET", "/Items/{}/InstantMix"),
                ("GET", "/UserItems/{}/UserData"), ("GET", "/Items/{}/Images"), ("GET", "/Items/{}/Images/Primary"),
                ("GET", f"/Items/{{}}/Images/Primary?tag={picture}"), ("POST", "/UserPlayedItems/{}"),
                ("DELETE", "/UserPlayedItems/{}"), ("POST", "/UserFavoriteItems/{}"), ("POST", "/UserItems/{}/UserData"),
                ("POST", "/UserItems/{}/Rating?likes=true"), ("POST", "/Playlists/{}/Items"), ("DELETE", "/Items/{}")):
            status, _, data = house.call(method, path.format(ident).replace("{{u}}", "{u}"), {} if method == "POST" else None)
            assert status in (404, 405), (method, path, status)
            assert b"Heat" not in data and b"Film Night" not in data
        assert house.get(f"/Items?parentId={ident}")["Items"] == []


def test_a_list_shows_a_picture_from_inside_it(house, lists):
    views = {v["Name"]: v for v in house.get("/UserViews")["Items"]}
    shown = {name: house.get(f"/Items/{ident}") for name, ident in
             {**lists, "playlists": views["Playlists"]["Id"], "collections": views["Collections"]["Id"]}.items()}
    pictures = {}
    for name, item in shown.items():
        status, head, pictures[name] = house.call("GET", f"/Items/{item['Id']}/Images/Primary?tag={item['ImageTags']['Primary']}")
        assert status == 200 and head["Content-Type"] == "image/jpeg", name
    heat = house.get(f"/Items/{house.find('Heat').id}")
    assert pictures["night"] == pictures["playlists"] == house.call("GET", f"/Items/{heat['Id']}/Images/Primary")[2]
    assert shown["night"]["PrimaryImageAspectRatio"] == pytest.approx(2 / 3, abs=0.01)


def test_a_picture_without_a_sign_in_needs_the_lists_own_tag(house, lists):
    tag = house.get(f"/Items/{lists['night']}")["ImageTags"]["Primary"]
    films = house.get(f"/Items/{house.find('Heat').id}")["ImageTags"]["Primary"]
    assert tag != films
    path = f"/Items/{lists['night']}/Images/Primary"
    # Somebody is signed in at this address, which opens the films' pictures, but not a person's lists.
    assert house.call("GET", f"/Items/{house.find('Heat').id}/Images/Primary", token="")[0] == 200
    assert [house.call("GET", path + more, token="")[0] for more in ("", f"?tag={films}", f"?tag={tag}")] == [404, 404, 200]
    assert house.call("GET", path)[0] == 200


def test_an_entry_whose_film_has_left_comes_back_with_it(house, lists, media):
    film, away = media / "films/Heat (1995)", media / "Heat, away"
    film.rename(away)
    try:
        house.index.scan_all()
        assert house.names(f"/Playlists/{lists['night']}/Items") == ["Alpha S01E02", "Alien"]
        assert house.names(f"/Items?parentId={lists['best']}") == ["Alpha", "Untold", "Alien"]
    finally:
        away.rename(film)
    house.index.scan_all()
    assert house.names(f"/Playlists/{lists['night']}/Items") == ["Heat", "Alpha S01E02", "Alien", "Heat"]


def test_the_library_everybody_shares_is_left_as_it_was(house, lists):
    shared = house.service.library.snapshot()
    before = dict(shared.items), dict(shared.children), shared.listed, dict(shared.plain), dict(shared.notes)
    mine = tv_apps_lists.lay(house.service, house.user)
    assert lists["night"] in mine.items and mine is tv_apps_lists.lay(house.service, house.user)
    house.names("/Items?recursive=true")
    assert house.service.library.snapshot() is shared
    assert (shared.items, shared.children, shared.listed, shared.plain, shared.notes) == before
    keep(house, "Playlist", "Film Night", "Alien", owner=house.user)
    assert house.names(f"/Playlists/{lists['night']}/Items") == ["Alien"]           # a change shows at once
