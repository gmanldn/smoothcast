"""Subtitles on a DLNA TV: asked for in the room, drawn into the film in the background, called off at will."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import config_defaults
import dlna
import dlna_receiver_port
import dlna_subtitles
import encoder_ladder
import headless_e2e as e2e
import headless_portal
import media_tools
import portal_page_js
import streamer
from fake_receivers import FakeDlnaRenderer, allow_loopback
from headless_owner import HeadlessOwner, run_in_thread

OFF = dlna_subtitles.OFF


def until(condition, timeout: float = 40.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


@pytest.fixture(scope="module")
def black(tmp_path_factory):
    """A black film with words all through it, so that any light in the picture is a subtitle."""
    folder, words = tmp_path_factory.mktemp("films"), tmp_path_factory.mktemp("parts") / "a.srt"
    words.write_text("1\n00:00:00,000 --> 00:00:08,000\nWORDS WORDS\n\n", encoding="utf-8")
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x180:r=10:d=8",
                    "-i", str(words), "-map", "0", "-map", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:s", "srt",
                    "-metadata:s:s:0", "language=eng", str(folder / "Film.mkv")], check=True, timeout=60)
    (folder / "Film.srt").write_bytes(words.read_bytes())
    return folder / "Film.mkv"


@pytest.fixture
def tv(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    with allow_loopback(), FakeDlnaRenderer(name="Den TV") as fake:
        yield fake


class Work:
    """Stands in for the long conversion: runs until the test lets it end, or it is called off."""

    def __init__(self) -> None:
        self.asked: list[dict] = []
        self.called_off: list[int] = []
        self.done, self.error = threading.Event(), None

    def __call__(self, _media, *, cancel, embedded_subtitle_index, **rest):
        self.asked.append({**rest, "index": embedded_subtitle_index})
        assert until(lambda: cancel.is_set() or self.done.is_set())
        if cancel.is_set():
            self.called_off.append(embedded_subtitle_index)
            raise dlna.DlnaError("DLNA preparation cancelled")
        if self.error is not None:
            raise self.error


@pytest.fixture
def port(tv, black, monkeypatch):
    """The film plays on the TV without subtitles; ``work`` is the conversion, ``started`` what the TV is sent."""
    work, session, ready = Work(), mock.Mock(), []
    monkeypatch.setattr(dlna, "prepared_or_build", work)
    port = dlna_receiver_port.DlnaReceiverPort(tv.renderer(), session_factory=lambda: session, local_ip=lambda _host: "127.0.0.1")
    port.measure_speed = lambda _media: None
    port.work, port.started, port.ready = work, session.start, ready
    port.on_subtitles_ready = lambda media, index: ready.append((media, index))
    port.film, port.on_media_end = str(black), lambda _media: None
    port.track = streamer.ffprobe(black).subtitle_tracks[0].index
    assert port.load(port.film)
    yield port
    port.close()


def test_nothing_comes_on_by_itself_and_such_a_cast_is_sent_what_it_always_was(port):
    assert set(port.started.call_args.kwargs) == {"renderer", "local_ip", "offset", "title", "audio_profile", "media_type"}
    assert port.subtitle_view(port.film)["selected"] == OFF and port.work.asked == []


def test_the_film_goes_on_while_it_is_prepared_and_is_started_again_when_ready(port, tv):
    assert port.choose_subtitle(port.film, index=port.track) == dlna_subtitles.KEPT
    assert until(lambda: port.work.asked)
    assert port.subtitle_view(port.film)["selected"] == port.track and port.started.call_count == 1
    assert port.set_volume(0.4) and tv.volume == 40       # nothing waits for it
    port.work.done.set()
    assert until(lambda: port.ready == [(port.film, port.track)])
    assert port.choose_subtitle(port.film, index=port.track) is True and port.load(port.film, 5.0)
    assert port.started.call_args.kwargs["embedded_subtitle_index"] == port.track
    assert port.started.call_args.kwargs["offset"] == 5.0
    assert port.choose_subtitle(port.film, index=OFF) is True and port.load(port.film, 6.0)
    assert "embedded_subtitle_index" not in port.started.call_args.kwargs


@pytest.mark.parametrize("how", ["off", "stop", "the next film", "the end", "leaving the TV"])
def test_what_is_no_longer_wanted_is_called_off(port, tv, black, how):
    port.choose_subtitle(port.film, index=port.track)
    assert until(lambda: port.work.asked)
    if how == "off":
        assert port.choose_subtitle(port.film, index=OFF) == dlna_subtitles.KEPT      # nothing is sent again
        assert port.subtitle_view(port.film)["selected"] == OFF
    elif how == "stop":
        port.stop()
    elif how == "the next film":
        port.load(str(black.with_name("Film.srt")))
    elif how == "the end":
        poller = dlna_receiver_port.DlnaStatusPoller(port, lambda *_args: None, lambda: None, 1.0)
        tv.uri, tv.state, tv.duration, tv.position = "http://127.0.0.1/film", "PLAYING", 8.0, 7.5
        poller.tick()
        tv.state = "STOPPED"
        poller.tick()
        poller.tick()
    else:
        port.close()
    assert until(lambda: port.work.called_off == [port.track])
    assert port.ready == []


def test_a_film_that_cannot_be_prepared_goes_on_and_the_room_is_told(port):
    port.work.error = dlna.DlnaError("no")
    port.work.done.set()
    port.choose_subtitle(port.film, index=port.track)
    assert until(lambda: port.subtitle_view(port.film)["note"] == dlna_subtitles.FAILED)
    assert port.subtitle_view(port.film)["selected"] == OFF
    assert port.ready == [] and port.started.call_count == 1


def test_a_file_beside_the_film_is_named_as_not_possible(port):
    row = next(row for row in port.subtitle_view(port.film)["rows"] if row["index"] == dlna_subtitles.SIDECAR)
    assert row["reason"] == dlna_subtitles.NO_FILES
    assert port.choose_subtitle(port.film, index=dlna_subtitles.SIDECAR) is False and port.work.asked == []


@pytest.fixture
def room(tv, isolated_headless_runtime, monkeypatch):
    monkeypatch.setattr(dlna_receiver_port.streamer, "host_ip", lambda *_args, **_kwargs: "127.0.0.1")
    owner = HeadlessOwner(spawn=run_in_thread)
    host = headless_portal.HeadlessPortalHost(owner, cfg=dict(config_defaults.DEFAULTS), save=lambda _cfg: None,
                                              scan_source=lambda: ([], [tv.renderer()]))
    owner.settings = lambda: host.cfg
    host.receivers.refresh()
    assert until(lambda: host.receivers.rows() != []), isolated_headless_runtime.errors
    portal = headless_portal.HostedPortal(host, ("127.0.0.1", 0), e2e.PIN)
    client = e2e.PortalClient(portal.port)
    client.login()
    listed = client.request("POST", "/api/receivers", {"op": "list"})[1]
    client.request("POST", "/api/receivers", {"op": "select", "id": listed["receivers"][0]["id"]})
    yield owner, client, portal.publish
    port = owner._port
    owner.detach()
    port.close()
    portal.close()


def light(url: str) -> int:
    """The brightest point of the film's picture at 6 s, as the TV would show it."""
    picture = subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-ss", "6", "-i", url, "-frames:v", "1",
                              "-f", "rawvideo", "-pix_fmt", "gray", "-"], stdin=subprocess.DEVNULL, capture_output=True, timeout=30).stdout
    return max(picture)


def draws_subtitles() -> bool:
    """Homebrew's ordinary FFmpeg has no libass, and with it no ``subtitles`` filter."""
    listed = subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-filters"], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=30, check=True).stdout
    return "subtitles" in encoder_ladder.parse_filters(listed)


def test_the_words_chosen_in_the_room_are_in_the_film_the_tv_is_sent(room, tv, black):
    owner, client, publish = room
    tv.duration = 8.0
    assert owner.handle("play", {"media": str(black)})["accepted"]
    assert until(lambda: tv.state == "PLAYING" and not owner.loading())
    assert light(tv.uri) < 40
    tv.position = 5.0
    owner.bound_port().poll()
    publish()
    state = client.state()
    english = next(row for row in state["subtitle_tracks"] if row["label"].startswith("ENG"))
    assert state["subtitle_info"]["state"] == "available"                   # the Live card's line
    assert "whole film is prepared first" in state["subtitle_note"] and not state["can_delay_subtitles"]
    code, reply, _ = client.request("POST", "/api/action", {"action": "subtitle_track", "track_id": english["id"]})
    assert code == 202 and "goes on meanwhile" in reply["message"]
    if sys.platform == "darwin" and not draws_subtitles():
        def told():
            publish()
            return client.state()["subtitle_note"] == dlna_subtitles.FAILED
        assert until(told)                                                  # the room is told, and the film goes on
        assert len(tv.calls_of("SetAVTransportURI")) == 1 and tv.state == "PLAYING" and light(tv.uri) < 40
        return
    assert until(lambda: len(tv.calls_of("SetAVTransportURI")) == 2 and not owner.loading())
    assert light(tv.uri) > 150 and tv.position == 5.0


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_the_page_says_what_a_choice_costs_beside_the_choice_and_only_then():
    source = portal_page_js.JS
    script = """
class Node{constructor(){this.dataset={};this.children=[];this.textContent="";this.options=this.children;this.attributes={}}
  append(...more){this.children.push(...more);for(const one of more)if(one.id)known[one.id]=one}setAttribute(name,value){this.attributes[name]=value}}
const known={subtitleTrackRow:new Node(),subtitleTrackJump:new Node()},$=id=>known[id];
const document={activeElement:null,createElement:()=>new Node()};
""" + source[source.index("function renderSubtitleTracks("):source.index("function renderPicture(")] + """
const state={session_id:"a".repeat(32),revision:1,can_select_subtitle_track:true,subtitle_explicit_off:true,
  selected_subtitle_track:"t000000000000",subtitle_tracks:[{id:"t000000000000",label:"Subtitles off",available:true}]};
const seen=[],look=()=>{const note=$("subtitleTrackNote");seen.push(note?[note.textContent,note.hidden,$("subtitleTrackJump").attributes["aria-describedby"]]:null)};
renderSubtitleTracks(state);look();
renderSubtitleTracks({...state,subtitle_note:"about 9 minutes"});look();
renderSubtitleTracks(state);look();
console.log(JSON.stringify(seen));
"""
    page = subprocess.run(["node", "-e", script], check=True, timeout=20, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    before, asked, after = json.loads(page.stdout)
    assert before is None                                                   # nothing to say, no empty line
    assert asked == ["about 9 minutes", False, "subtitleTrackNote"]         # shown, and read out with the choice
    assert after[1] is True                                                 # hidden again
