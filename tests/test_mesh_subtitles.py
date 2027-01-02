"""Subtitle files beside a film that another computer shares: the route, the fetch and the picker (#10756)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

import cast_receiver_subtitles as subs
from cast_subtitle_view import NEEDS_COPY, OFF, PEER, PEER_MISSING, WAITING
import mesh_subtitles
import streamer
from test_initial_burst import _Elsewhere, _film_from
from test_mesh_files import get, origin_index
from test_room_conformance import RoomHarness

WORDS = "1\n00:00:01,000 --> 00:00:02,000\nOù est la forêt ?\n\n"
ASS = "[Script Info]\nTitle: x\n\n[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hi\n"
KEY = "qh:" + "a" * 32


def until(check, what: str, seconds: float = 10):
    end = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < end, what
        time.sleep(0.01)
    return found


# -- the computer that has the film ---------------------------------------------------
class Holder:
    def __init__(self, folder: Path, shared: bool = True, known=lambda address: address == "127.0.0.1") -> None:
        index, self.key = origin_index(folder, shared)
        self.films = folder / "lib"
        self.room = RoomHarness(count=1)
        self.room.server.mesh_subtitles = mesh_subtitles.SharedSubtitles(index.resolve_path, known)

    def ask(self, rest: str = "", key: str | None = None):
        return get(self.room, f"/mesh/subtitles/{self.key if key is None else key}{rest}")


@pytest.fixture
def holder(tmp_path):
    made = Holder(tmp_path)
    yield made
    made.room.close()


def test_it_lists_what_lies_beside_the_film_and_sends_it_as_it_is(holder):
    raw = WORDS.encode("cp1252")
    (holder.films / "Film (2001).fr.srt").write_bytes(raw)
    (holder.films / "Film (2001).de.forced.ass").write_text("Dialogue: x", encoding="utf-8")
    (holder.films / "Film (2001).sub").write_bytes(b"pictures")
    (holder.films / "Another Film.en.srt").write_text(WORDS, encoding="utf-8")
    (holder.films / "Film (2001).en.srt").write_bytes(b"")
    status, headers, body = holder.ask()
    rows = {row["type"]: row for row in json.loads(body)["files"]}
    assert status == 200 and set(rows) == {"srt", "ass"}
    assert rows["srt"]["language"] and not rows["srt"]["forced"] and rows["ass"]["forced"] is True
    assert set(rows["srt"]) == {"id", "type", "size", "language", "forced", "impaired"}
    assert rows["srt"]["size"] == len(raw) and headers["Cache-Control"] == "no-store"
    status, headers, body = holder.ask(f"/{rows['srt']['id']}")
    assert (status, body) == (200, raw) and headers["Content-Type"] == "application/octet-stream"


def test_it_never_says_what_a_file_is_called_or_where_it_is(holder):
    (holder.films / "Film (2001).fr.srt").write_text(WORDS, encoding="utf-8")
    _status, headers, body = holder.ask()
    said = body.decode() + str(headers)
    assert "Film" not in said and str(holder.films) not in said and ".fr" not in said


def test_whoever_may_not_ask_and_whatever_is_not_there_get_the_same_answer(tmp_path, holder):
    (holder.films / "Film (2001).fr.srt").write_text(WORDS, encoding="utf-8")
    name = json.loads(holder.ask()[2])["files"][0]["id"]
    (tmp_path / "stranger").mkdir()
    (tmp_path / "private").mkdir()
    stranger = Holder(tmp_path / "stranger", known=lambda _address: False)
    private = Holder(tmp_path / "private", shared=False)
    try:
        (private.films / "Film (2001).fr.srt").write_text(WORDS, encoding="utf-8")
        answers = [stranger.ask(), stranger.ask(f"/{name}"), private.ask(), holder.ask(key=KEY), holder.ask(key="qh:xyz"),
                   holder.ask(key=""), holder.ask("/" + "0" * 16), holder.ask("/../lib"), holder.ask("/Film (2001).fr.srt".replace(" ", "%20"))]
    finally:
        stranger.room.close()
        private.room.close()
    assert {(status, body) for status, _headers, body in answers} == {(404, answers[0][2])}


def test_files_are_limited_in_number_and_size(holder, monkeypatch):
    monkeypatch.setattr(mesh_subtitles, "MAX_FILES", 2)
    monkeypatch.setattr(mesh_subtitles, "MAX_BYTES", 200)
    for tag in ("de", "es", "fr", "it"):
        (holder.films / f"Film (2001).{tag}.srt").write_text(WORDS * (20 if tag == "de" else 1), encoding="utf-8")
    rows = json.loads(holder.ask()[2])["files"]
    assert len(rows) == 2 and all(row["size"] <= 200 for row in rows)
    for path in holder.films.glob("*.srt"):         # one that grew after it was listed
        path.write_text(WORDS * 20, encoding="utf-8")
    assert holder.ask(f"/{rows[0]['id']}")[0] == 404


def test_one_computer_cannot_ask_without_end(holder):
    answers = [holder.room.server.mesh_subtitles.answer(f"/mesh/subtitles/{holder.key}", "127.0.0.1")[0] for _ in range(60)]
    assert answers[0] == 200 and answers[-1] == 429


def test_only_an_address_of_the_mesh_is_known():
    from mesh_library import PeerFetcher
    fetcher = PeerFetcher()
    assert not fetcher.has_address("192.168.1.9")
    fetcher.set_peers([{"id": "b", "url": "http://192.168.1.9:8888"}, {"id": "c", "url": "http://192.168.1.7:8888", "compatible": False}])
    assert fetcher.has_address("192.168.1.9") and fetcher.has_address("::ffff:192.168.1.9")
    assert not fetcher.has_address("192.168.1.90") and not fetcher.has_address("192.168.1.7") and not fetcher.has_address("")


# -- the computer that casts it ---------------------------------------------------------
class Other:
    """Another computer that answers as it is told."""

    def __init__(self) -> None:
        self.answers: dict[str, list] = {}      # what follows the key -> (status, body, promised length) in turn
        self.asked: list[str] = []
        self.go = threading.Event()
        self.go.set()
        other = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                rest = self.path.removeprefix(f"/mesh/subtitles/{KEY}")
                other.asked.append(rest)
                other.go.wait(20)
                turns = other.answers.get(rest) or [(404, b"{}", None)]
                status, body, length = turns.pop(0) if len(turns) > 1 else turns[0]
                self.send_response(status)
                self.send_header("Content-Length", str(len(body) if length is None else length))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def has(self, *files: tuple[str, str, bytes]) -> None:
        rows = [{"id": f"{n:016x}", "type": kind, "size": len(raw), "language": language, "forced": False, "impaired": False}
                for n, (kind, language, raw) in enumerate(files)]
        self.answers[""] = [(200, json.dumps({"files": rows}).encode(), None)]
        for row, (_kind, _language, raw) in zip(rows, files):
            self.answers[f"/{row['id']}"] = [(200, raw, None)]


@pytest.fixture
def other():
    made = Other()
    yield made
    made.go.set()
    made.server.shutdown()
    made.server.server_close()


@pytest.fixture
def fetch():
    made = []

    def start(*urls: str, wait: bool = True) -> mesh_subtitles.PeerSubtitles:
        made.append(found := mesh_subtitles.PeerSubtitles("film", KEY, lambda: urls))
        if wait:
            until(lambda: not found.looking, "it never came to an end", 30)
        return found
    yield start
    for found in made:
        found.close()


def test_they_arrive_as_utf8_under_names_of_this_computer(other, fetch):
    other.has(("srt", "fre", WORDS.encode("cp1252")), ("srt", "fre", WORDS.encode("utf-16")), ("ass", "", ASS.encode()))
    found = fetch(other.url)
    assert [file.label for file in found.files] == ["File: French", "File: French (2)", "File: no language"]
    assert [file.path.name for file in found.files] == ["0.srt", "1.srt", "2.ass"]
    assert all(file.path.read_text(encoding="utf-8") == WORDS for file in found.files[:2])
    assert not found.missing and len(other.asked) == 4


def test_an_older_smoothcast_has_none_and_is_asked_once(other, fetch):
    found = fetch(other.url)
    assert found.files == [] and not found.missing and other.asked == [""]


def test_a_busy_computer_is_asked_again_but_not_for_ever(other, fetch):
    other.has(("srt", "eng", WORDS.encode()))
    other.answers[""].insert(0, (429, b"{}", None))
    assert len(fetch(other.url).files) == 1
    other.asked.clear()
    other.answers[""] = [(429, b"{}", None)]
    found = fetch(other.url)
    assert found.missing and not found.files and len(other.asked) == mesh_subtitles.TRIES


@pytest.mark.parametrize("answer", [
    (200, b"[]", None), (200, b"no json", None), (200, b'{"files": [{"id": "../../x", "type": "srt", "size": 9}]}', None),
    (200, b'{"files": [{"id": "0000000000000000", "type": "exe", "size": 9}]}', None),
    (200, b'{"files": [{"id": "0000000000000000", "type": "srt", "size": true}]}', None),
    (200, b'{"files": [' + b",".join([b"{}"] * 17) + b"]}", None), (200, b"[" * 60_000, None),
    (200, b" " * (mesh_subtitles.MAX_LIST_BYTES + 1), None), (200, b'{"files"', 400), (500, b"{}", None),
])
def test_a_list_that_is_not_as_agreed_is_left_alone(other, fetch, answer):
    other.answers[""] = [answer]
    found = fetch(other.url)
    assert found.missing and not found.files and other.asked == [""]


def test_one_broken_file_does_not_cost_the_others(other, fetch):
    good = WORDS.encode()
    other.has(("srt", "eng", b"\x01\x02\x03 --> \x04"), ("vtt", "eng", b"no times in it"), ("srt", "fre", good),
              ("srt", "eng", good), ("srt", "eng", good), ("srt", "ger", good))
    other.answers[f"/{3:016x}"] = [(200, good + good, None)]            # longer than it said
    other.answers[f"/{4:016x}"] = [(200, good[:9], len(good))]          # the connection ends early
    found = fetch(other.url)
    assert [file.label for file in found.files] == ["File: French", "File: German"] and found.missing


def test_all_files_of_one_film_together_have_a_limit(other, fetch, monkeypatch):
    monkeypatch.setattr(mesh_subtitles, "MAX_ALL_BYTES", len(WORDS.encode()) + 1)
    other.has(("srt", "fre", WORDS.encode()), ("srt", "ger", WORDS.encode()))
    found = fetch(other.url)
    assert len(found.files) == 1 and found.missing and len(other.asked) == 2


def test_another_computer_with_the_film_is_asked_when_the_first_is_away(other, fetch):
    other.has(("srt", "eng", WORDS.encode()))
    found = fetch("http://127.0.0.1:9", other.url)
    assert len(found.files) == 1 and not found.missing
    assert fetch("http://1.1.1.1:80").missing, "an address outside the home must not be asked"


def test_the_end_of_the_film_stops_it_and_keeps_nothing(other, fetch):
    other.has(("srt", "eng", WORDS.encode()), ("srt", "fre", WORDS.encode()))
    other.go.clear()
    found = fetch(other.url, wait=False)
    until(lambda: other.asked, "it never asked")
    folder = Path(found._folder.name)
    began = time.monotonic()
    found.close()
    assert time.monotonic() - began < 1, "closing waited for the other computer"
    other.go.set()
    until(lambda: not found.looking, "it went on after the film", 20)
    assert not found.files and not folder.exists() and len(other.asked) <= 2


TIME = "00:00:01,000 --> 00:00:02,000"


@pytest.mark.parametrize("suffix, text, made", [
    (".srt", f"1\n{TIME}\nHi\n", None),
    (".srt", f"\ufeff\n\n17 \n{TIME}\nHi\n", f"17 \n{TIME}\nHi\n"),
    (".srt", f"{TIME}\nHi\n", f"1\n{TIME}\nHi\n"),
    (".srt", f"1\r\n{TIME}\r\nHi\r\n", f"1\n{TIME}\nHi\n"),
    (".vtt", "WEBVTT\n\n00:01.000 --> 00:02.000\nHi\n", None),
    (".vtt", "WEBVTT - A title\n\n00:01.000 --> 00:02.000\nHi\n", None),
    (".vtt", "\ufeffWEBVTT\r\n\r\n00:01.000 --> 00:02.000\r\nHi\r\n", "WEBVTT\r\n\r\n00:01.000 --> 00:02.000\r\nHi\r\n"),
    (".ass", ASS, None),
    (".ssa", ASS.replace("\n", "\r\n"), None),
    (".ass", ASS.replace("[Script Info]", "[script info]"), "[Script Info]\n" + ASS.replace("[Script Info]", "[script info]")),
    (".ass", ASS.replace("[Script Info]", "[ Script Info ] "), "[Script Info]\n" + ASS.replace("[Script Info]", "[ Script Info ] ")),
    (".ass", "; made by hand\n!: and by me\n\n" + ASS, "[Script Info]\n; made by hand\n!: and by me\n\n" + ASS),
])
def test_ordinary_files_pass_and_begin_as_ffmpeg_expects(suffix, text, made):
    assert mesh_subtitles.checked(text.encode(), suffix, "").decode() == (text if made is None else made)


@pytest.mark.parametrize("suffix, text", [
    (".srt", f"#EXTM3U\n1\n{TIME}\nHi\n"), (".srt", f"1\nsomething else\n{TIME}\nHi\n"), (".srt", f"v=0\n{TIME}\nHi\n"),
    (".srt", "WEBVTT\n\n00:01.000 --> 00:02.000\nHi\n"), (".srt", f"\u0661\n{TIME}\nHi\n"),
    (".vtt", f"#EXTM3U\nWEBVTT\n{TIME}\nHi\n"), (".vtt", f"WEBVTTX\n{TIME}\nHi\n"), (".vtt", f"1\n{TIME}\nHi\n"),
    (".ass", "#EXTM3U\n" + ASS), (".ass", "; a comment\n#EXTM3U\n" + ASS), (".ass", ASS.replace("[Script Info]", "[Events]")),
    (".ass", "; Dialogue: and nothing else"),
])
def test_a_file_that_begins_like_something_else_is_refused(suffix, text):
    with pytest.raises(ValueError):
        mesh_subtitles.checked(text.encode(), suffix, "")


@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_packed_fonts_and_pictures_are_left_out_and_nothing_else(end):
    head = "[Script Info]\nTitle: [Fonts] of Paris\n\n[V4+ Styles]\nStyle: Default,Arial\n\n"
    fonts = "[Fonts]\nfontname: a_0.ttf\n[AB]CDEF\n[!\"#$%&\n\n"
    pictures = "[ GRAPHICS ]\nfilename: b.png\n!!!!\n"
    events = "[EVENTS]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,[Fonts] Où\n\n"
    rest = "[Aegisub Extradata]\nData: 1\n"
    whole, wanted = (part.replace("\n", end) for part in (head + fonts + pictures + events + fonts + rest, head + events + rest))
    assert mesh_subtitles.checked(whole.encode(), ".ass", "").decode() == wanted
    with pytest.raises(ValueError):
        mesh_subtitles.checked((head + fonts + "Dialogue: 0,x\n").encode(), ".ass", "")


@pytest.mark.parametrize("suffix, text", [(".srt", f"1\n{TIME}\n"), (".vtt", f"WEBVTT\n\n{TIME}\n"), (".ass", ASS)])
def test_a_file_that_grows_too_large_as_utf8_is_missing_at_once(other, fetch, monkeypatch, suffix, text):
    raw = (text + "é" * 300).encode("cp1252")
    monkeypatch.setattr(mesh_subtitles, "MAX_BYTES", len(raw) + 100)
    other.has((suffix[1:], "fre", raw))
    found = fetch(other.url)
    assert found.missing and not found.files and len(other.asked) == 2


# -- the picker --------------------------------------------------------------------------
class Port(subs.CastReceiverSubtitlesMixin):
    """The copy of a film from another computer, or that film while it is still read from there."""

    def __init__(self, peer=None) -> None:
        self.peer, self.wanted = peer, []
        self.find_peer_subtitles = self._find

    def _find(self, media):
        self.wanted.append(media)
        return self.peer

    def _hidden_in(self, info):
        return None

    def preview_media(self, media):
        return self._loaded_media if self._loaded_media.browser_source is None else None

    def args(self, info, cfg=None):
        self._loaded_media = info
        return self._subtitle_args(str(info.path), info, cfg or {"subs": "auto"})


def film(path: Path, tracks=(), source=None):
    made = _film_from(source, subtitle_tracks=list(tracks))
    made.path = path
    return made


@pytest.fixture
def peer(tmp_path):
    (tmp_path / "fetched").mkdir()
    (tmp_path / "fetched/0.srt").write_text(WORDS, encoding="utf-8")
    made = SimpleNamespace(media=str(tmp_path / "film.mkv"), looking=False, missing=False, closed=0,
                           files=[mesh_subtitles.PeerFile(tmp_path / "fetched/0.srt", "File: French", False)])
    made.close = lambda: setattr(made, "closed", made.closed + 1)
    return made


def test_before_the_copy_the_picker_names_them_and_says_when(tmp_path, peer):
    port, info = Port(peer), film(tmp_path / "film.mkv", source=_Elsewhere())
    media = str(info.path)
    assert port.args(info)["burn_subs"] is False
    view = port.subtitle_view(media)
    assert view["rows"][1] == {"index": PEER, "label": "File: French", "forced": False, "reason": NEEDS_COPY}
    assert view["note"] == WAITING and view["changes_live"] is False
    assert port.subtitle_summary(media) is None, "not known to have none"
    assert not port.choose_subtitle(media, index=PEER) and not port.choose_subtitle(media, toggle=True)
    info.path.write_bytes(b"whole film")
    view = port.subtitle_view(media)
    assert "reason" not in view["rows"][1] and "note" not in view and "changes_live" not in view
    assert port.choose_subtitle(media, index=PEER)


def test_text_inside_the_film_says_the_same(tmp_path):
    port = Port(None)
    info = film(tmp_path / "film.mkv", [streamer.SubtitleTrack(0, "subrip", "eng")], _Elsewhere())
    port.args(info)
    view = port.subtitle_view(str(info.path))
    assert view["note"] == WAITING and view["rows"][1]["reason"] == NEEDS_COPY


def test_a_chosen_one_is_drawn_and_stays_with_its_delay_after_a_skip(tmp_path, peer):
    port, info = Port(peer), film(tmp_path / "film.mkv")
    info.path.write_bytes(b"whole film")
    media = str(info.path)
    assert port.args(info)["burn_subs"] is False, "nobody asked for them"
    assert port.choose_subtitle(media, index=PEER)
    args = port.args(info)
    assert args["subs_file"] == peer.files[0].path and args["burn_subs"] is True
    assert port.choose_subtitle(media, delay_ms=400)
    for _skip in range(2):
        args = port.args(info)
        assert args["subs_file"] == peer.files[0].path and args["subtitle_delay_ms"] == 400
    assert port.subtitle_summary(media)["showing"] == "File: French"
    assert port.wanted == [media] and not peer.closed, "it is asked for once for each film"
    port.forget_generated()                     # a new session may find other files
    assert port.args(info)["burn_subs"] is False


def test_another_film_and_the_end_close_them(tmp_path, peer):
    port = Port(peer)
    port.args(film(tmp_path / "film.mkv"))
    port.args(film(tmp_path / "other.mkv"))
    assert peer.closed == 1 and port.wanted == [str(tmp_path / name) for name in ("film.mkv", "other.mkv")]
    port.close_peer_subtitles()
    port.close_peer_subtitles()
    assert peer.closed == 2


def test_missing_ones_are_said_plainly_and_the_film_plays(tmp_path, peer):
    peer.files, peer.missing = [], True
    for source in (None, _Elsewhere()):
        port, info = Port(peer), film(tmp_path / "film.mkv", source=source)
        assert port.args(info) == {"subs_file": None, "burn_subs": False}
        view = port.subtitle_view(str(info.path))
        assert view["note"] == PEER_MISSING and [row["index"] for row in view["rows"]] == [OFF]
        assert port.subtitle_summary(str(info.path)) is None


def test_none_at_all_says_nothing(tmp_path, peer):
    peer.files = []
    port, info = Port(peer), film(tmp_path / "film.mkv")
    port.args(info)
    assert port.subtitle_view(str(info.path)) is None


def test_trouble_while_looking_never_reaches_the_film(tmp_path):
    def trouble(_media):
        raise RuntimeError("trouble")
    port = Port()
    port.find_peer_subtitles = trouble
    assert port.args(film(tmp_path / "film.mkv")) == {"subs_file": None, "burn_subs": False}


def test_a_receiver_that_cannot_draw_them_does_not_ask(tmp_path):
    port = Port()
    port.ONLY_WHEN_ASKED = True
    port.args(film(tmp_path / "film.mkv", source=_Elsewhere()))
    assert port.wanted == []
