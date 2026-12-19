from src.input_playlist_descriptor import describe_disc_path, parse_playlist

RES = {"cdn.example": ["93.184.216.34"], "lan.example": ["10.0.0.5"]}


def test_m3u_titles_and_policy():
    t = ("#EXTM3U\n#EXTINF:1,Song A\nhttp://cdn.example/a.mp3\n"
         "http://127.0.0.1/x\nmusic/b.mp3\n../evil.mp3\nftp://h/x\n")
    r = parse_playlist(t, resolver=RES)
    assert r.ok and r.format == "m3u"
    assert [(e.kind, e.title) for e in r.entries] == [("network", "Song A"), ("local", "")]
    reasons = dict(r.rejected)
    assert len(r.rejected) == 3 and "path traversal not allowed" in reasons.values()


def test_private_needs_opt_in():
    t = "http://lan.example/a\n"
    assert not parse_playlist(t, resolver=RES).entries
    assert parse_playlist(t, resolver=RES, allow_private=True).entries


def test_pls_order():
    t = "[playlist]\nFile2=b.mp3\nTitle2=B\nFile1=http://cdn.example/a\nNumberOfEntries=2\n"
    r = parse_playlist(t, resolver=RES)
    assert r.format == "pls" and [e.target for e in r.entries] == ["http://cdn.example/a", "b.mp3"]
    assert r.entries[1].title == "B"


def test_xspf_and_entities_refused():
    t = ('<?xml version="1.0"?><playlist xmlns="http://xspf.org/ns/0/"><trackList>'
         '<track><location>http://cdn.example/s</location><title>S</title></track>'
         '</trackList></playlist>')
    r = parse_playlist(t, resolver=RES)
    assert r.format == "xspf" and r.entries[0].title == "S"
    bad = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><playlist/>'
    assert parse_playlist(bad).reason == "malformed playlist"
    assert parse_playlist("<?xml version='1.0'?><playlist>").reason == "malformed playlist"


def test_bounds_and_empty():
    assert parse_playlist("").reason == "empty playlist"
    assert parse_playlist("a" * 300000).reason == "playlist too large"
    r = parse_playlist("\n".join(f"t{i}.mp3" for i in range(10)), max_entries=3)
    assert len(r.entries) == 3 and r.truncated


def test_file_url_is_local():
    r = parse_playlist("file:///music/a%20b.mp3\n")
    assert r.entries[0].kind == "local" and r.entries[0].target == "/music/a b.mp3"


def test_disc_paths():
    assert describe_disc_path("/m/film.ISO").kind == "iso"
    d = describe_disc_path("/m/film/BDMV/STREAM/00001.m2ts")
    assert (d.kind, d.root) == ("bluray", "/m/film")
    d = describe_disc_path("D:\\VIDEO_TS\\VTS_01_1.VOB")
    assert d.kind == "dvd" and d.root == "D:"
    d = describe_disc_path("D:\\Movies\\x\\VIDEO_TS")
    assert (d.kind, d.root) == ("dvd", "D:\\Movies\\x")
    assert describe_disc_path("/m/../x/film.iso") is None
    assert describe_disc_path("/m/film.mkv") is None
