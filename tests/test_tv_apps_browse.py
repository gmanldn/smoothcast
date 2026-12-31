"""TV apps: the lists, filters and searches apps are built from, over the real listener and index."""
import pytest
from tv_apps_shelf import Shelf, copy_clips, folder, indexed, make_clip, make_picture, make_song

MOVIES = "/Items?recursive=true&includeItemTypes=Movie&sortBy=SortName"
FILMS = ("The Matrix (1999).mp4", "Toy Story (1995).mp4", "Toy Story 2 (1999).mp4", "Alien (1979)/Alien (1979).mp4",
         "Amélie (2001).mp4", "10 Things (1999).mp4", "9 Lives (2016).mp4")
SHOWS = tuple(f"Alpha/Season {s}/Alpha S{s:02d}E{e:02d}.mp4" for s in (1, 2) for e in (1, 2, 3)) + (
    "Alpha/Specials/Alpha S00E01.mp4", "Beta/Beta S01E01.mp4", "Beta/Beta S01E02.mp4")


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    root = tmp_path_factory.mktemp("media")
    clip = make_clip(root / "clip.mp4")
    copy_clips(clip, root / "films", FILMS)
    copy_clips(clip, root / "shows", SHOWS)
    (root / "films/Toy Story (1995).en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
    make_picture(root / "shows/Alpha/poster.jpg")
    for name, tags in (("Ana/Blue/01.mp3", {"title": "Sky", "artist": "Ana", "track": 1}),
                       ("Ana/Blue/02.mp3", {"title": "Sea", "artist": "Ana with Bo", "track": 2})):
        make_song(root / "songs" / name, album="Blue", album_artist="Ana", genre="Jazz", date=2001, **tags)
    make_song(root / "songs/Zed/Red/01.mp3", title="Fire", artist="Zed", album="Red", genre="Rock", track=1)
    return indexed(root, *(folder(name, root / name) for name in ("films", "shows", "songs")))


@pytest.fixture
def house(index, tmp_path):
    made = Shelf(tmp_path, index=index)
    made.sign_in()
    yield made
    made.close()


def test_names_sort_as_people_expect(house):
    everything = ["9 Lives", "10 Things", "Alien", "Amélie", "The Matrix", "Toy Story", "Toy Story 2"]
    assert house.names(MOVIES) == everything
    assert house.names(MOVIES + "&sortOrder=Descending") == everything[::-1]
    assert house.names("/Items?recursive=true&includeItemTypes=Movie&sortBy=ProductionYear,SortName"
                       "&sortOrder=Descending,Ascending")[:4] == ["9 Lives", "Amélie", "10 Things", "The Matrix"]


def test_pages_say_how_much_there_is(house):
    told = house.get(MOVIES + "&startIndex=2&limit=3")
    assert ([i["Name"] for i in told["Items"]], told["TotalRecordCount"], told["StartIndex"]) == (
        ["Alien", "Amélie", "The Matrix"], 7, 2)
    assert house.get(MOVIES + "&startIndex=100")["Items"] == []
    assert house.get(MOVIES + "&limit=0") == {"Items": [], "TotalRecordCount": 7, "StartIndex": 0}


@pytest.mark.parametrize("asked, names", [
    ("years=1999,1995", ["10 Things", "The Matrix", "Toy Story", "Toy Story 2"]),
    ("years=1999&years=1995", ["10 Things", "The Matrix", "Toy Story", "Toy Story 2"]),
    ("nameStartsWith=t", ["Toy Story", "Toy Story 2", "The Matrix"]),
    ("nameLessThan=a", ["9 Lives", "10 Things"]),
    ("nameStartsWithOrGreater=toy", ["Toy Story", "Toy Story 2"]),
    ("hasSubtitles=true", ["Toy Story"]),
    ("isHd=true", []),
    ("studios=Anything", []),
    ("isFavorite=true", ["Alien"]),
    ("filters=IsPlayed", ["Amélie"]),
    ("filters=IsUnplayed&years=1979,2001", ["Alien"]),
    ("isPlayed=false&years=1979,2001", ["Alien"]),
    ("filters=IsResumable", ["The Matrix"]),
])
def test_filters(house, asked, names):
    house.json("POST", f"/UserFavoriteItems/{house.find('Alien').id}")
    house.json("POST", f"/UserPlayedItems/{house.find('Amélie').id}")
    house.json("POST", f"/UserItems/{house.find('The Matrix').id}/UserData", {"PlaybackPositionTicks": 10_000_000})
    assert sorted(house.names(f"{MOVIES}&{asked}")) == sorted(names)


def test_search_forgives_accents_and_puts_the_closest_name_first(house):
    assert house.names("/Items?recursive=true&searchTerm=amelie") == ["Amélie"]
    assert house.names("/Items?searchTerm=toy%20story&includeItemTypes=Movie") == ["Toy Story", "Toy Story 2"]
    assert house.names("/Items?recursive=true&searchTerm=story%20toy") == ["Toy Story", "Toy Story 2"]
    hints = house.get("/Search/Hints?searchTerm=alpha&includeItemTypes=Series,Episode&limit=2")
    assert (hints["TotalRecordCount"], len(hints["SearchHints"])) == (8, 2)
    assert (hints["SearchHints"][0]["Type"], hints["SearchHints"][0]["Name"]) == ("Series", "Alpha")
    assert house.get("/Search/Hints?searchTerm=")["SearchHints"] == []


def test_next_up_follows_the_last_watched_episode(house):
    alpha, beta = house.find("Alpha"), house.find("Beta")
    episodes = [e["Id"] for e in house.get(f"/Shows/{alpha.id}/Episodes")["Items"] if e["ParentIndexNumber"]]
    assert house.names("/Shows/NextUp") == []
    assert house.names(f"/Shows/NextUp?seriesId={beta.id}") == ["Beta S01E01"]
    house.json("POST", f"/UserPlayedItems/{episodes[2]}?datePlayed=2024-01-02T00:00:00.0000000Z")
    assert house.names("/Shows/NextUp") == ["Alpha S02E01"]       # a gap before it is not gone back to
    house.json("POST", f"/UserPlayedItems/{house.find('Beta S01E01').id}?datePlayed=2024-05-01")
    assert house.names("/Shows/NextUp") == ["Beta S01E02", "Alpha S02E01"]
    assert house.names("/Shows/NextUp?nextUpDateCutoff=2024-03-01") == ["Beta S01E02"]
    house.json("POST", f"/UserItems/{episodes[3]}/UserData", {"PlaybackPositionTicks": 10_000_000})
    assert "Alpha S02E01" in house.names("/Shows/NextUp")
    assert "Alpha S02E01" not in house.names("/Shows/NextUp?enableResumable=false")
    house.json("POST", f"/UserPlayedItems/{episodes[-1]}")
    assert house.names(f"/Shows/NextUp?seriesId={alpha.id}") == []


def test_a_show_opens_at_any_level(house):
    alpha = house.find("Alpha")
    seasons = house.get(f"/Shows/{alpha.id}/Seasons")["Items"]
    assert house.names(f"/Shows/{alpha.id}/Seasons?isSpecialSeason=false") == ["Season 1", "Season 2"]
    assert house.names(f"/Shows/{alpha.id}/Episodes?season=2") == [f"Alpha S02E0{n}" for n in (1, 2, 3)]
    assert house.names(f"/Items?parentId={seasons[2]['Id']}") == [f"Alpha S02E0{n}" for n in (1, 2, 3)]
    middle = house.find("Alpha S01E03")
    assert house.names(f"/Shows/{alpha.id}/Episodes?adjacentTo={middle.id}") == [
        "Alpha S01E02", "Alpha S01E03", "Alpha S02E01"]
    assert house.names(f"/Shows/{alpha.id}/Episodes?startItemId={middle.id}&limit=2") == ["Alpha S01E03", "Alpha S02E01"]
    page = house.get(f"/Items/{middle.id}")
    assert (page["SeriesName"], page["SeasonName"], page["ParentIndexNumber"]) == ("Alpha", "Season 1", 1)
    assert page["SeriesPrimaryImageTag"] == house.get(f"/Items/{alpha.id}")["ImageTags"]["Primary"]
    assert [a["Type"] for a in house.get(f"/Items/{middle.id}/Ancestors")] == [
        "Season", "Series", "CollectionFolder", "UserRootFolder"]


def test_music_by_artist_album_and_genre(house):
    ana = house.find("Ana")
    assert house.names("/Artists/AlbumArtists") == ["Ana", "Zed"]
    assert house.names("/Artists") == ["Ana", "Ana with Bo", "Zed"]
    assert house.names(f"/Items?parentId={ana.id}") == ["Blue"]
    guest = house.get("/Artists/Ana%20with%20Bo")
    assert house.names(f"/Items?recursive=true&includeItemTypes=Audio&artistIds={guest['Id']}") == ["Sea"]
    song = house.get(f"/Items/{house.find('Sea').id}")
    assert (song["Album"], song["AlbumArtist"], song["IndexNumber"]) == ("Blue", "Ana", 2)
    assert song["ArtistItems"] == [{"Name": "Ana with Bo", "Id": guest["Id"]}]
    genres = house.get("/MusicGenres")["Items"]
    assert [g["Name"] for g in genres] == ["Jazz", "Rock"]
    assert house.names(f"/Items?recursive=true&includeItemTypes=MusicAlbum&genreIds={genres[1]['Id']}") == ["Red"]
    assert house.get(f"/Items/{genres[0]['Id']}")["Type"] == "MusicGenre"
    assert house.get(f"/Items/{genres[0]['Id']}/Ancestors") == []
    assert house.get("/MusicGenres/Jazz")["Id"] == genres[0]["Id"] == song["GenreItems"][0]["Id"]
    assert house.names(f"/Items/{house.find('Sky').id}/InstantMix")[0] == "Sky"


def test_filter_choices_are_those_the_library_has(house):
    films = next(v["Id"] for v in house.get("/UserViews")["Items"] if v["CollectionType"] == "movies")
    assert house.get(f"/Items/Filters?parentId={films}&includeItemTypes=Movie")["Years"] == [1979, 1995, 1999, 2001, 2016]
    assert [g["Name"] for g in house.get("/Items/Filters2?includeItemTypes=Audio")["Genres"]] == ["Jazz", "Rock"]
    assert house.names("/Genres") == ["Jazz", "Rock"] and "1999" in house.names("/Years")


def test_an_items_page_names_the_tracks_this_person_would_get(house):
    """The web app starts with what this page says, not with what the answer about playing says."""
    film = house.find("Toy Story")              # its subtitle is a file beside it

    def shown():
        source, = house.get(f"/Items/{film.id}")["MediaSources"]
        return source.get("DefaultSubtitleStreamIndex")
    assert shown() is None                      # neither the film nor the person asks for one
    house.json("POST", "/Users/Configuration", {"SubtitleMode": "Always"}, expect=204)
    assert shown() == 0
    house.service.store.update_play(house.user, film.saved_as, subtitle=-1)
    assert shown() == -1                        # turned off for this very film


def test_a_list_is_brief_and_an_items_own_page_is_not(house):
    row = house.get(MOVIES + "&limit=1")["Items"][0]
    assert not {"MediaSources", "Path", "SortName", "DateCreated"} & set(row)
    row = house.get(MOVIES + "&limit=1&fields=SortName&fields=DateCreated,Path")["Items"][0]
    assert {"Path", "SortName", "DateCreated"} <= set(row) and "MediaSources" not in row
    page = house.get(f"/Users/{{u}}/Items/{row['Id']}")
    assert page["MediaSources"][0]["Id"] == row["Id"] and page["MediaStreams"]
    assert "ImageTags" not in house.get(MOVIES + "&limit=1&enableImages=false")["Items"][0]
    assert "UserData" not in house.get(MOVIES + "&limit=1&enableUserData=false")["Items"][0]


def test_kodi_learns_that_subtitles_can_be_taken_out_of_a_film(house):
    """It asks before every film, and plays nothing without an answer."""
    assert house.get("/System/Configuration/encoding")["EnableSubtitleExtraction"] is True


def test_unknown_items_are_not_found_and_absent_extras_are_empty(house):
    alien = house.find("Alien")
    for path in ("/Items/" + "0" * 32, f"/Shows/{alien.id}/Seasons", "/Genres/None",
                 f"/Items/{'0' * 32}/Similar", "/Artists/Nobody"):
        assert house.call("GET", path)[0] == 404, path
    assert house.call("GET", "/Shows/NextUp?nextUpDateCutoff=soon")[0] == 400
    assert house.call("GET", "/Items/nothing")[0] == 400
    for path in (f"/Items/{alien.id}/Intros", f"/Items/{alien.id}/Similar", "/Persons", "/Studios", "/Shows/Upcoming"):
        assert house.get(path)["Items"] == [], path
    assert house.get(f"/Items/{alien.id}/ThemeMedia")["ThemeSongsResult"]["TotalRecordCount"] == 0


def test_filters_that_need_the_disk_do_not_hold_a_request_up(house, monkeypatch):
    import threading

    import tv_apps_images
    house.service.library.snapshot().notes.clear()
    assert house.names("/Items?recursive=true&imageTypes=Primary&includeItemTypes=Series&sortBy=SortName") == ["Alpha", "Beta"]
    assert house.names("/Items?recursive=true&imageTypes=Backdrop") == []
    house.service.library.snapshot().notes.clear()
    slow, look = threading.Event(), tv_apps_images.source
    monkeypatch.setattr(tv_apps_images, "SURVEY_WAIT", 0.05)
    monkeypatch.setattr(tv_apps_images, "source", lambda *asked: slow.wait(10) and look(*asked))
    try:                                         # answers while the disk is stuck, and in full once it is not
        assert house.names("/Items?recursive=true&hasSubtitles=true&enableImages=false") == []
    finally:
        slow.set()
    assert house.service.library.snapshot().notes[("survey",)].done.wait(10)
    assert house.names("/Items?recursive=true&hasSubtitles=true") == ["Toy Story"]


def test_two_people_keep_separate_marks(house):
    alien = house.find("Alien")
    house.json("POST", f"/UserPlayedItems/{alien.id}")
    house.sign_in("Ben")
    assert house.get(f"/UserItems/{alien.id}/UserData")["Played"] is False
