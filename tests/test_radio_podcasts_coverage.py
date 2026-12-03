"""radio_podcasts: hostile feed rejection, episode extraction, caps and refresh protocol."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import radio_podcasts as rp

PUB = "Mon, 01 Jan 2024 00:00:00 +0000"


def rss(items: str, title: str = "Show") -> bytes:
    return f"<rss><channel><title>{title}</title>{items}</channel></rss>".encode()


def item(guid="g", title="T", url="http://a.example/x.mp3", typ="audio/mpeg", extra=""):
    g = f"<guid>{guid}</guid>" if guid is not None else ""
    return f'<item><title>{title}</title>{g}<enclosure url="{url}" type="{typ}"/>{extra}</item>'


@pytest.mark.parametrize("data", ["str", None, 5])
def test_non_bytes_rejected(data):
    assert rp.parse_feed(data) == (None, "Not a feed.")


def test_oversize_rejected(monkeypatch):
    monkeypatch.setattr(rp, "MAX_BYTES", 10)
    assert rp.parse_feed(b"<rss/>" * 5)[1] == "That feed is too large."


@pytest.mark.parametrize("decl", [b"<!DOCTYPE x>", b"<!entity a 'b'>", b"<! DocType x>"])
def test_doctype_entity_blocked_even_late_in_file(decl):
    data = b"<rss>" + b" " * 300_000 + decl + b"</rss>"
    assert "blocks for safety" in rp.parse_feed(data)[1]


@pytest.mark.parametrize("data", [b"", b"<rss>", b"not xml", b"\xff\xfe"])
def test_unparseable(data):
    assert rp.parse_feed(data)[0] is None


def test_nesting_depth_limit():
    ok = b"<rss>" + b"<a>" * (rp.MAX_DEPTH - 2) + b"</a>" * (rp.MAX_DEPTH - 2) + b"</rss>"
    deep = b"<rss>" + b"<a>" * rp.MAX_DEPTH + b"</a>" * rp.MAX_DEPTH + b"</rss>"
    assert "deeply nested" in rp.parse_feed(deep)[1]
    assert "deeply nested" not in rp.parse_feed(ok)[1]


def test_wrong_root_or_no_items_rejected():
    assert rp.parse_feed(b"<html><item/></html>")[0] is None
    assert rp.parse_feed(b"<rss><channel><title>x</title></channel></rss>")[0] is None


def test_items_without_audio_accepted_as_empty_feed():
    feed, why = rp.parse_feed(rss('<item><title>t</title><enclosure url="http://a.example/p.png" type="image/png"/></item>'))
    assert why == "" and feed["episodes"] == []


def test_rss_episode_fields_and_audio_detection():
    xml = rss(
        item("g1", "One", extra=f"<pubDate>{PUB}</pubDate><itunes:duration xmlns:itunes='u'>1:02:03</itunes:duration>")
        + item("g2", "Two", url="http://a.example/y.m4a?x=1", typ="")
        + item(None, "", url="http://a.example/z.ogg", typ="application/ogg")
        + item("g4", "Bad", url="http://a.example/doc.pdf", typ="text/pdf"))
    feed, why = rp.parse_feed(xml)
    assert why == "" and feed["title"] == "Show"
    by = {e["guid"]: e for e in feed["episodes"]}
    assert set(by) == {"g1", "g2", "http://a.example/z.ogg"}
    assert by["g1"]["duration"] == 3723.0 and by["g1"]["published"] == 1704067200.0
    assert by["http://a.example/z.ogg"]["title"] == "Episode"


def test_atom_link_enclosure_and_ordering_newest_first():
    atom = (b'<feed xmlns="http://www.w3.org/2005/Atom"><title>A</title>'
            b'<entry><title>old</title><id>1</id><published>Mon, 01 Jan 2024 00:00:00 +0000</published>'
            b'<link rel="enclosure" href="http://a.example/1.mp3" type="audio/mpeg"/></entry>'
            b'<entry><title>new</title><id>2</id><updated>Tue, 02 Jan 2024 00:00:00 +0000</updated>'
            b'<link rel="enclosure" href="http://a.example/2.mp3"/></entry>'
            b'<entry><title>nodate</title><id>3</id><published>garbage</published>'
            b'<link rel="enclosure" href="http://a.example/3.mp3"/></entry>'
            b'<entry><title>alt</title><id>4</id><link rel="alternate" href="http://a.example/4.mp3"/></entry></feed>')
    feed, why = rp.parse_feed(atom)
    assert why == "" and [e["guid"] for e in feed["episodes"]] == ["2", "1", "3"]
    assert feed["episodes"][2]["published"] is None


def test_title_fallbacks_and_truncation():
    assert rp.parse_feed(rss(item(), title=""))[0]["title"] == "Podcast"
    assert len(rp.parse_feed(rss(item(), title="x" * 500))[0]["title"]) == 120


def test_episode_cap(monkeypatch):
    monkeypatch.setattr(rp, "MAX_EPISODES", 3)
    feed, _ = rp.parse_feed(rss("".join(item(str(i), url=f"http://a.example/{i}.mp3") for i in range(6))))
    assert len(feed["episodes"]) == 3


@pytest.mark.parametrize("text,expected", [
    (None, None), ("", None), ("90", 90.0), ("1:30", 90.0), ("1:00:00", 3600.0),
    (" 2:05 ", 125.0), ("1:2:3:4", None), ("a:b", None), ("1.5", 1.5),
])
def test_dur(text, expected):
    assert rp._dur(text) == expected


def test_validate_station_passes_through_guest_url_rules():
    assert rp.validate_station("http://radio.example/stream")[0] == "http://radio.example/stream"
    assert rp.validate_station("http://127.0.0.1/s")[0] is None
    assert rp.validate_station("http://127.0.0.1/s", allow_private=True)[0] is None
    assert rp.validate_station("ftp://x.example/s")[0] is None


def test_add_station_name_default_and_cap():
    s = rp.Subscriptions()
    assert s.add_station("", "http://r.example/s") == (True, "")
    assert s.stations["http://r.example/s"]["name"] == "http://r.example/s"
    s.add_station("n" * 100, "http://r.example/s")
    assert len(s.stations["http://r.example/s"]["name"]) == 60
    ok, why = s.add_station("x", "javascript:alert(1)")
    assert ok is False and why and len(s.stations) == 1


def test_add_feed_cap_idempotent_and_invalid(monkeypatch):
    monkeypatch.setattr(rp, "MAX_FEEDS", 2)
    s = rp.Subscriptions()
    a, _ = s.add_feed("http://a.example/f")
    s.feeds[a]["title"] = "kept"
    assert s.add_feed("http://a.example/f")[0] == a and s.feeds[a]["title"] == "kept"
    assert s.add_feed("http://b.example/f")[0]
    assert s.add_feed("http://c.example/f")[0] is None
    assert s.add_feed("http://a.example/f")[0] == a  # existing still allowed at cap
    assert s.add_feed("nope")[0] is None


def test_due_uses_refresh_interval():
    s = rp.Subscriptions()
    u, _ = s.add_feed("http://a.example/f")
    assert s.due(0.0) == [u]  # never checked
    s.feeds[u]["checked"] = 100.0
    assert s.due(100.0 + rp.REFRESH_S - 1) == []
    assert s.due(100.0 + rp.REFRESH_S) == [u]


def test_conditional_headers():
    s = rp.Subscriptions()
    u, _ = s.add_feed("http://a.example/f")
    assert s.conditional_headers(u) == {} and s.conditional_headers("unknown") == {}
    s.feeds[u].update(etag='"e"', modified="m")
    assert s.conditional_headers(u) == {"If-None-Match": '"e"', "If-Modified-Since": "m"}


def test_handle_response_paths():
    s = rp.Subscriptions()
    u, _ = s.add_feed("http://a.example/f")
    assert s.handle_response("http://zzz.example/", 200, {}, b"", 1.0) == (False, "Unknown feed.")
    assert s.handle_response(u, 304, {}, b"", 5.0) == (True, "") and s.feeds[u]["checked"] == 5.0
    assert s.handle_response(u, 500, {}, b"", 6.0)[0] is False and s.feeds[u]["checked"] == 6.0
    ok, why = s.handle_response(u, 200, {}, b"junk", 7.0)
    assert ok is False and why and s.feeds[u]["episodes"] == []
    body = rss(item("g1") + item("g2", url="http://a.example/2.mp3"))
    assert s.handle_response(u, 200, {"ETag": "E", "LAST-MODIFIED": "LM"}, body, 8.0) == (True, "")
    f = s.feeds[u]
    assert f["title"] == "Show" and len(f["episodes"]) == 2 and f["etag"] == "E" and f["modified"] == "LM"
    s.handle_response(u, 200, None, body, 9.0)
    assert f["etag"] is None and f["modified"] is None


def test_new_count_seen_and_total():
    s = rp.Subscriptions()
    u1, _ = s.add_feed("http://a.example/f")
    u2, _ = s.add_feed("http://b.example/f")
    assert s.new_count("missing") == 0
    s.handle_response(u1, 200, {}, rss(item("g1") + item("g2", url="http://a.example/2.mp3")), 1.0)
    s.handle_response(u2, 200, {}, rss(item("h1")), 1.0)
    assert s.new_count(u1) == 2 and s.total_new() == 3
    s.mark_seen(u1)
    s.mark_seen("missing")
    assert s.new_count(u1) == 0 and s.total_new() == 1


def test_progress_per_resident():
    s = rp.Subscriptions()
    s.set_progress("ann", "g", 30)
    s.set_progress("", "g", 99)  # no resident: ignored
    s.set_progress("bob", "g", -5)
    assert s.get_progress("ann", "g") == 30.0
    assert s.get_progress("bob", "g") == 0.0
    assert s.get_progress(None, "g") == 0.0 and s.get_progress("ann", "other") == 0.0
    with pytest.raises(ValueError):
        s.set_progress("ann", "g", "abc")
