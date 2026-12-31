"""TV apps: files in the shared folders become films, shows and albums, and the home page shows them."""
import pytest
import tv_apps_library
from tv_apps_shelf import Shelf, copy_clips, folder, make_clip, make_picture, make_song

FILMS = ("Heat (1995)/Heat.1995.1080p.mp4", "Heat (1995)/Heat.1995-trailer.mp4", "Heat (1995)/extras/Making Of.mp4",
         "The.Matrix.1999.720p.BluRay.x264-GRP.mp4", "Colour Bars HEVC (2020).mp4", "1917.mp4")
SHOWS = ("Show/Season 1/Show S01E01 Start.mp4", "Show/Season 1/Show S01E02-E03.mp4", "Show/Season 2/Show - 2x01.mp4",
         "Show/Specials/Show S00E01.mp4")


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    root = tmp_path_factory.mktemp("media")
    clip = make_clip(root / "clip.mp4")
    copy_clips(clip, root / "films", FILMS)
    copy_clips(clip, root / "shows", SHOWS)
    copy_clips(clip, root / "hidden", ("Secret (2001).mp4",))
    make_picture(root / "films/Heat (1995)/poster.jpg")
    make_song(root / "songs/Ana/Blue/01 Sky.mp3", title="Sky", artist="Ana", album="Blue", track=1, genre="Jazz")
    return root


@pytest.fixture
def house(media, tmp_path):
    made = Shelf(tmp_path, folder("films", media / "films"), folder("shows", media / "shows"),
                 folder("songs", media / "songs"), folder("hidden", media / "hidden", shared=False))
    made.sign_in()
    yield made
    made.close()


def test_files_become_films_shows_and_albums(house):
    views = {v["CollectionType"]: v["Id"] for v in house.get("/UserViews")["Items"]}
    assert list(views) == ["movies", "tvshows", "music"]
    assert house.names(f"/Items?parentId={views['movies']}&sortBy=SortName") == [
        "1917", "Colour Bars HEVC", "Heat", "The Matrix"]
    show, = house.get(f"/Items?parentId={views['tvshows']}")["Items"]
    assert (show["Type"], show["Name"]) == ("Series", "Show")
    seasons = house.get(f"/Shows/{show['Id']}/Seasons")["Items"]
    assert [(s["Name"], s["IndexNumber"]) for s in seasons] == [("Specials", 0), ("Season 1", 1), ("Season 2", 2)]
    first = house.get(f"/Shows/{show['Id']}/Episodes?seasonId={seasons[1]['Id']}")["Items"]
    assert [(e["IndexNumber"], e.get("IndexNumberEnd")) for e in first] == [(1, None), (2, 3)]
    assert house.names("/Items?recursive=true&includeItemTypes=MusicAlbum") == ["Blue"]
    assert house.names("/Items?recursive=true&includeItemTypes=Audio") == ["Sky"]


def test_a_trailer_and_extras_belong_to_their_film(house):
    heat = house.find("Heat")
    page = house.get(f"/Items/{heat.id}")
    assert (page["ProductionYear"], page["LocalTrailerCount"], page["SpecialFeatureCount"]) == (1995, 1, 1)
    assert len(house.get(f"/Items/{heat.id}/LocalTrailers")) == 1
    assert [e["Name"] for e in house.get(f"/Items/{heat.id}/SpecialFeatures")] == ["Making Of"]


def test_what_the_host_does_not_share_is_nowhere(house):
    assert "Secret" not in house.names("/Items?recursive=true")
    assert house.get("/Search/Hints?searchTerm=secret")["TotalRecordCount"] == 0
    key = next(row["content_key"] for row in house.index.snapshot_page(None, 5000)[0]
               if "Secret" in row["rel_path"])
    assert house.call("GET", f"/Items/{tv_apps_library.file_id(key)}")[0] == 404
    assert house.call("GET", f"/Items/{tv_apps_library.file_id(key)}/Images/Primary")[0] == 404


def test_no_answer_tells_where_the_files_are_on_the_computer(house, media):
    for item in house.service.library.items():
        page = house.get(f"/Items/{item.id}")
        assert str(media) not in str(page), item.name
    assert house.get(f"/Items/{house.find('Heat').id}")["Path"] == "/Films/Heat (1995)/Heat.1995.1080p.mp4"


def test_the_tree_changes_only_when_the_library_does(house, media):
    library = house.service.library
    before = library.snapshot()
    assert library.snapshot() is before
    house.index.set_folders([folder("films", media / "films", shared=False), folder("shows", media / "shows")])
    assert [v["Name"] for v in house.get("/UserViews")["Items"]] == ["Shows"]
    assert house.call("GET", f"/Items/{next(i.id for i in before.listed if i.name == 'Heat')}")[0] == 404


def test_the_home_page(house):
    assert house.names("/UserItems/Resume") == house.names("/Shows/NextUp") == []
    latest = house.get("/Users/{u}/Items/Latest?limit=20")
    assert {(i["Type"], i["Name"], i.get("ChildCount")) for i in latest} >= {
        ("Series", "Show", 4), ("MusicAlbum", "Blue", 1), ("Movie", "Heat", None)}
    heat, show = house.find("Heat"), house.find("Show")
    house.json("POST", f"/UserItems/{heat.id}/UserData", {"PlaybackPositionTicks": 20_000_000})
    kept = house.get("/Users/{u}/Items/Resume?mediaTypes=Video")["Items"]
    assert [(i["Name"], i["UserData"]["PlayedPercentage"]) for i in kept] == [("Heat", pytest.approx(50, abs=2))]
    episodes = [e["Id"] for e in house.get(f"/Shows/{show.id}/Episodes")["Items"] if e["ParentIndexNumber"]]
    assert house.json("POST", f"/UserPlayedItems/{episodes[0]}")["Played"] is True
    assert [e["Id"] for e in house.get("/Shows/NextUp")["Items"]] == [episodes[1]]
    house.json("POST", f"/UserPlayedItems/{heat.id}")
    assert "Heat" not in house.names("/Items/Latest") and house.names("/UserItems/Resume") == []


def test_watched_marks_on_a_show_cover_its_episodes_and_come_off_again(house):
    show = house.find("Show")
    data = house.json("POST", f"/Users/{{u}}/PlayedItems/{show.id}")
    assert (data["Played"], data["UnplayedItemCount"]) == (True, 0)
    assert all(e["UserData"]["PlayCount"] == 1 for e in house.get(f"/Shows/{show.id}/Episodes")["Items"])
    data = house.json("DELETE", f"/Users/{{u}}/PlayedItems/{show.id}")
    assert (data["Played"], data["UnplayedItemCount"]) == (False, 4)
    assert house.json("POST", f"/UserFavoriteItems/{show.id}")["IsFavorite"] is True
    assert house.names("/Items?recursive=true&isFavorite=true") == ["Show"]
    assert house.json("DELETE", f"/UserFavoriteItems/{show.id}")["IsFavorite"] is False


def test_pictures_come_from_beside_the_film_else_from_inside_it(house):
    heat, matrix = house.find("Heat"), house.find("The Matrix")
    tag = house.get(f"/Items/{heat.id}")["ImageTags"]["Primary"]
    status, headers, data = house.call("GET", f"/Items/{heat.id}/Images/Primary?tag={tag}&maxWidth=30", token="")
    assert (status, headers["Content-Type"]) == (200, "image/jpeg")
    assert _jpeg_size(data) == (30, 45)
    assert house.call("GET", f"/Items/{heat.id}/Images/Primary", headers={"If-None-Match": headers["ETag"]})[0] == 200
    assert house.call("GET", f"/Items/{heat.id}/Images/Primary?tag={tag}&maxWidth=30",
                      headers={"If-None-Match": headers["ETag"]})[0] == 304
    assert _jpeg_size(house.call("GET", f"/Items/{matrix.id}/Images/Primary", token="")[2]) == (160, 90)
    assert house.get(f"/Items/{matrix.id}")["BackdropImageTags"] == []
    assert house.call("GET", f"/Items/{matrix.id}/Images/Backdrop/0")[0] == 404


def _jpeg_size(data):
    import tv_apps_images
    return tv_apps_images._dimensions(data)


def test_a_stranger_cannot_find_out_what_a_house_with_a_pin_owns(house):
    films = tv_apps_library.item_id("CollectionFolder", "movies")
    show = house.get("/Items?recursive=true&includeItemTypes=Series")["Items"][0]["Id"]
    tag = house.get(f"/Items/{show}")["ImageTags"]["Primary"]
    asked = [f"/Items/{ident}/Images/Primary" for ident in (show, films)]
    assert [house.call("GET", path, token="")[0] for path in asked] == [200, 200]   # an app at this address is signed in
    house.service.auth.revoke_all()
    assert [house.call("GET", path, token="")[0] for path in asked] == [404, 404]
    assert house.call("GET", f"{asked[0]}?tag={'0' * 32}", token="")[0] == 404
    assert house.call("GET", f"{asked[0]}?tag={tag}", token="")[0] == 200


def test_owning_the_same_film_does_not_give_its_tag_away(media, tmp_path):
    tags = []
    for name in ("one", "two"):
        house = Shelf(tmp_path / name, folder("films", media / "films"))
        try:
            house.sign_in()
            tags.append(house.get(f"/Items/{house.find('The Matrix').id}")["ImageTags"]["Primary"])
        finally:
            house.close()
    assert tags[0] != tags[1]


def test_artwork_the_room_looked_up_is_used_and_its_tag_cannot_be_worked_out(media, tmp_path, monkeypatch):
    import hashlib
    import os

    import paths
    from external_identity import external_title_query
    monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path / "cache")
    kept = tmp_path / "cache" / "catalogue-art"
    kept.mkdir(parents=True)
    query = external_title_query({"title": "The.Matrix.1999.720p.BluRay.x264-GRP.mp4"})
    art = kept / (hashlib.sha256(repr((1, query)).encode()).hexdigest() + ".art")
    make_picture(tmp_path / "art.jpg", "40x60")
    art.write_bytes((tmp_path / "art.jpg").read_bytes())
    tags = []
    for time in (1_600_000_000, 1_700_000_000):
        os.utime(art, (time, time))
        house = Shelf(tmp_path / str(time), folder("films", media / "films"))
        try:
            house.sign_in()
            matrix = house.get(f"/Items/{house.find('The Matrix').id}")
            assert matrix["PrimaryImageAspectRatio"] == pytest.approx(2 / 3)
            assert _jpeg_size(house.call("GET", f"/Items/{matrix['Id']}/Images/Primary")[2]) == (40, 60)
            tags.append(matrix["ImageTags"]["Primary"])
        finally:
            house.close()
    assert tags[0] != tags[1]
