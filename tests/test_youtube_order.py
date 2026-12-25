"""Find's YouTube order (#9656), on rows trimmed from real captures, in YouTube's order."""
import youtube_order

SONG = "never gonna give you up"


def _rows(*triples):
    return [{"id": str(i), "title": t, "channel": c, "duration": d} for i, (t, c, d) in enumerate(triples)]


PAGE = _rows(
    ("Rick Astley - Never Gonna Give You Up (Official Video) (4K Remaster)", "Rick Astley", 214),
    ("Rick Astley - Never Gonna Give You Up", "Amazing Lyrics", 214),
    ("Never Gonna Give You Up (2022 Remaster)", "Rick Astley", 214),
    ("Rick Astley - Never Gonna Give You Up (Karaoke Version)", "Sing King", 253),
    ("Rick Astley - Never Gonna Give You Up (Official Music Video) (1987)", "Super Top Songs", 213),
    ("Never Gonna Give You Up - Rick Astley (Lyrics)", "Invited Kingdom", 214),
    ("Rick Astley - Never Gonna Give You Up (Sped up)", "ELTEBTS", 164),
    ("Never Gonna Give You Up", "OxYy - Topic", 257),
    ("Rick Astley - Never Gonna Give You Up (Karaoke Version)", "Zoom Karaoke Official", 228),
    ("Rick Astley - Together Forever (Official Video) [4K Remaster]", "Rick Astley", 204),
    ("Family Guy - Never Gonna Give You Up", "Arrif Jalaludin", 108),
    ("Lisa Stansfield - Never, Never Gonna Give You Up (Video)", "LisaStansfieldtv", 268),
)


def _order(query, rows):
    return [int(row["id"]) for row in youtube_order.ranked(query, rows)]


def test_official_comes_from_the_channel_and_derived_uploads_sink():
    # Artist and Topic uploads; then ordinary; then derived and re-uploads; then the other song.
    assert _order(SONG, PAGE) == [0, 2, 7, 11, 10, 1, 3, 4, 5, 6, 8, 9]


def test_an_official_title_alone_earns_nothing():
    rows = _rows(("Blue Monday", "Someone", 200), ("Blue Monday (Official Remastered)", "Another", 201))
    assert _order("blue monday", rows) == [0, 1]


def test_asking_for_a_kind_keeps_it_in_place():
    assert _order(SONG + " karaoke", PAGE)[:2] == [8, 3]  # the only rows with every word
    lyric = _rows(("Song (Lyric Video)", "Band - Topic", 200), ("Song", "Fan", 200))
    assert _order("song lyrics", lyric) == [0, 1]
    assert _order("song", lyric) == [1, 0]


def test_other_versions_keep_youtubes_place():
    kinds = ("Cover", "Remix", "Mashup", "Mash-up", "Parody", "Instrumental", "1 Hour Loop")
    rows = _rows(*((f"Song ({kind})", "Fan", 200) for kind in kinds), ("Song", "Band - Topic", 200))
    assert _order("song", rows) == [len(kinds), *range(len(kinds))]
    copies = ("Karaoke", "Lyrics", "Sped up", "Slowed", "Reupload")
    rows = _rows(*((f"Song ({kind})", "Fan", 200) for kind in copies), ("Song (Remix)", "Fan", 200))
    assert _order("song", rows) == [len(copies), *range(len(copies))]


def test_unrelated_rows_go_below_and_nothing_is_removed():
    rows = _rows(("She Got a Useless Degree", "Red Dawn Daily", 497),
                 ("WEB EXTRA: Underwater Pumpkin Carving Contest", "CBS Miami", 152),
                 ("Underwater Basket Weaving", "The Daily Targum", 132),
                 ("The Complete Guide to Hags", "AJ Pickett", 5338))
    assert _order("underwater basket weaving championship 1997", rows) == [2, 1, 0, 3]
    assert _order("the of", rows) and sorted(_order(None, rows)) == [0, 1, 2, 3]


def test_ranking_a_ranked_list_changes_nothing():
    once = youtube_order.ranked(SONG, PAGE)
    assert youtube_order.ranked(SONG, once) == once
