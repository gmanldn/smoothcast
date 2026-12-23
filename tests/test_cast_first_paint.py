"""First paint of a new cast (#4000 owner rulings 1, 3 and 4).

1. Our own stream: known title, length and artwork at once; hold the source playhead at its accepted offset until receiver confirmation.
3. Local files: the browser's media-header length is a provisional length; ffprobe wins.
4. Title precedence: ours for our streams, the receiver's for external casts, never a
   generic receiver name.
Headless only: no GTK, no real receiver.
"""
from __future__ import annotations

import math
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cast_first_paint as fp
import headless_external as he
import headless_owner
import headless_portal as hp
import portal
import portal_cast_upload
import portal_upload_reuse
import portal_status
import portal_uploads
from test_portal import PortalRig, decode, login

DATA = bytes(range(256)) * 300


# -- ruling 3: the provisional length is validated, threaded and loses to ffprobe ---------
@pytest.mark.parametrize("value, expected", [
    (5400, 5400.0), (61.2345, 61.234), (0.5, 0.5),
    (0, None), (-3, None), (math.nan, None), (math.inf, None), (True, None), ("90", None),
    (None, None), (fp.MAX_PROVISIONAL_SECONDS + 1, None),
])
def test_provisional_length_accepts_only_plausible_finite_seconds(value, expected):
    assert fp.provisional_seconds(value) == expected


def test_host_probe_wins_over_the_browser_length_and_bad_hints_are_dropped():
    crawl = {}
    host = SimpleNamespace(queue_durations={}, _queue_crawler=SimpleNamespace(status=crawl.get))
    fp.note(host, "/m/film.mkv", "nonsense")
    assert fp.known_duration(host, "/m/film.mkv") == (0.0, False)
    fp.note(host, "/m/film.mkv", 100.0)
    assert fp.known_duration(host, "/m/film.mkv") == (100.0, True)
    crawl["/m/film.mkv"] = {"duration": 98.5}  # the crawl's ffprobe confirms
    assert fp.known_duration(host, "/m/film.mkv") == (98.5, False)
    host.queue_durations["/m/film.mkv"] = 98.4
    assert fp.known_duration(host, "/m/film.mkv") == (98.4, False)


def test_remembered_upload_lengths_are_bounded():
    server = SimpleNamespace()
    for number in range(100):
        fp.remember_upload(server, f"u{number}", 10 + number)
    fp.remember_upload(server, "bad", math.nan)
    assert len(server.provisional_durations) == 64
    assert fp.upload_seconds(server, "u99") == 109.0 and fp.upload_seconds(server, "u0") is None
    assert fp.upload_seconds(server, "bad") is None


@pytest.fixture
def rig(tmp_path):
    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    harness = PortalRig(uploads)
    _, result, cookie = login(harness, name="Owner")
    harness.auth = {"cookie": cookie, "csrf": result["csrf"], "origin": f"http://{harness.host}"}
    yield harness
    harness.close()
    uploads.close()


def test_upload_carries_the_browser_length_to_the_cast_dispatch(rig):
    queue = False  # cast and queue_add share this one dispatch payload
    status, raw, _ = rig.request("POST", "/api/uploads", {
        "name": "film.mkv", "size": len(DATA), "queue": queue, "duration": 5400.5}, **rig.auth)
    assert status == 201
    upload_id = decode(raw)["id"]
    headers = {"Content-Range": f"bytes 0-{len(DATA) - 1}/{len(DATA)}"}
    assert rig.request("PUT", f"/api/uploads/{upload_id}", DATA, **rig.auth, extra_headers=headers,
                       content_type="application/octet-stream")[0] == 200
    assert rig.request("POST", f"/api/uploads/{upload_id}/complete", {"queue": queue}, **rig.auth)[0] == 202
    sent = [p for a, p in rig.calls if a in ("cast_upload", "queue_add")]
    assert sent and sent[-1]["duration"] == 5400.5


def test_a_bad_length_hint_never_fails_the_upload(rig):
    status, raw, _ = rig.request("POST", "/api/uploads", {
        "name": "film.mkv", "size": len(DATA), "queue": True, "duration": "long"}, **rig.auth)
    assert status == 201 and fp.upload_seconds(rig.server, decode(raw)["id"]) is None


def test_cast_and_queue_note_the_provisional_length_for_now_playing_and_up_next(tmp_path):
    h = hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={}, save=lambda cfg: None)
    queued = tmp_path / "song.mp3"
    queued.write_bytes(b"x")
    h._portal_upload_path = lambda payload: Path(payload["path"])
    h._portal_handle("queue_add", {"path": str(queued), "name": "Song.mp3", "duration": 245.0,
                                   "_portal_source": "upload"})
    assert h._portal_queue_status()[0]["duration"] == 245.0
    host = SimpleNamespace(queue=[], now_playing=None, busy=False, _portal_early=False,
                           _portal_note_display_name=lambda path, name: None,
                           set_selection=lambda path: None, _cast_path=lambda path, start: None,
                           _portal_upload_target=lambda: {"target_id": None})
    host._portal_upload_path = lambda payload: Path(payload["path"])
    portal_cast_upload.cast_upload(host, {"path": "/m/film.mkv", "upload_id": "u1", "duration": 90.0})
    assert host._portal_provisional_durations == {str(Path("/m/film.mkv")): 90.0}


def test_reusing_a_stored_copy_forwards_the_browser_length():
    sent = []
    match = {"path": "/m/film.mkv", "name": "film.mkv", "id": "x", "audio_only": False}
    server = SimpleNamespace(
        uploads=SimpleNamespace(find_existing=lambda *a: match, cast_lane_busy=lambda: False),
        _session_key=lambda token: "k", session_key_active=lambda key: True,
        dispatch=lambda op, payload: sent.append((op, payload)))
    portal_upload_reuse.reuse_existing(server, "t", {"fingerprint": "f", "duration": 33.0},
                                      queue_only=False, cast_target=None, client="c")
    assert sent[0][0] == "cast_upload" and sent[0][1]["duration"] == 33.0


def test_upload_start_schema_documents_the_provisional_length():
    import api_spec
    field = api_spec.SCHEMAS["UploadStart"]["properties"]["duration"]
    assert field["type"] == "number" and field["exclusiveMinimum"] == 0


# -- ruling 1: the starting frame already names, times and runs our cast ------------------
def test_starting_frame_shows_known_title_and_length_and_runs_from_acceptance(tmp_path):
    from test_headless_owner import FakeReceiver

    work = []
    owner = headless_owner.HeadlessOwner(port=FakeReceiver(), spawn=work.append)
    h = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    film = str(tmp_path / "Heat.1995.mkv")
    h._enqueue([film])
    h._portal_note_display_name(film, "Heat (1995).mkv")
    fp.note(h, film, 6000.0)
    h._portal_queue_action("queue_play", {"id": h._portal_queue_status()[0]["id"]})
    starting = h.status()
    assert work, "the LOAD is still preparing"
    assert starting["state"] == "BUFFERING" and starting["starting"] is True  # never fakes readiness
    assert starting["title"] == "Heat"
    assert starting["duration"] == 6000.0 and starting["duration_provisional"] is True
    assert starting["can_seek"] is False, "a provisional length never opens seeking"
    assert starting["position"] == 0.0 and starting["starting_age_ms"] >= 0
    h._cast_accepted = (h._cast_accepted[0], h._cast_accepted[1] - 2.0)
    assert h.status()["starting_age_ms"] >= 2000, "every starting frame agrees on the anchor"
    assert h.status()["starting_age_ms"] >= 2000
    work.pop()()  # the receiver accepted the LOAD: it confirms
    settled = h.status()
    assert settled["starting"] is False and settled["starting_age_ms"] == 0
    assert settled["title"] == "Heat"
    assert h._cast_accepted is None, "a settled LOAD forgets its anchor"


def test_a_play_from_the_local_socket_gets_a_fresh_anchor_never_a_stale_one():
    from test_headless_owner import FakeReceiver

    work = []
    owner = headless_owner.HeadlessOwner(port=FakeReceiver(), spawn=work.append)
    h = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    h._cast_accepted = (("/m/a.wav", owner._load_generation), 0.0)  # an old cast of the same item
    assert owner.handle("play", {"media": "/m/a.wav"})["accepted"]  # not through the page
    h.status()
    h._cast_accepted = (h._cast_accepted[0], h._cast_accepted[1] - 1.0)
    first = h.status()["starting_age_ms"]
    assert 1000 <= first < 60000, "anchored at this LOAD, not the stale one"
    assert h.status()["starting_age_ms"] >= first, "and later frames never snap back to 0:00"


def test_starting_cover_is_the_loaded_cover_and_never_a_partial_upload(tmp_path):
    import portal_cover

    film = tmp_path / "Heat.1995.mkv"
    film.write_bytes(b"x")
    partial = tmp_path / "abc.partial"
    partial.write_bytes(b"x")
    h = hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={}, save=lambda cfg: None)
    looked = []
    bridge = portal_cover.CoverBridge(looked.append)
    h._portal = SimpleNamespace(server=SimpleNamespace(cover_bridge=bridge))
    doc = {"duration": 0.0, "state": "BUFFERING", "busy": False, "can_seek": False, "starting": True}
    h._publish_preview(doc, str(film))
    assert doc["cover_id"] and doc["cover_title"] == "Heat" and doc["cover_year"] == 1995
    assert fp.starting_cover_path(str(partial)) is None
    assert fp.starting_cover_path("relative.mkv") is None
    # Once loaded, the same cover keeps its token: one lookup across the LOAD.
    import streamer
    info = streamer.MediaInfo(path=film, duration=90.0, vcodec="h264", video_stream_index=0)
    h.owner.preview_media = lambda item: ("1", info)
    loaded = {"duration": 90.0, "state": "PLAYING", "busy": False, "can_seek": True}
    h._publish_preview(loaded, str(film))
    assert loaded["cover_id"] == doc["cover_id"] and len(looked) == 1


def test_starting_and_provisional_length_changes_are_pushed():
    snapshot = portal_status.PublishedStatus()
    handler = SimpleNamespace(server=SimpleNamespace(
        status_peek=snapshot.peek, uploads=None, room=SimpleNamespace(seq=1), link_jobs=None))
    frame = {"title": "Film", "state": "BUFFERING", "duration": 90.0, "starting": True,
             "duration_provisional": True, "queue": [], "external": None}
    snapshot.publish(frame)
    before = portal._Handler._event_key(handler)
    snapshot.publish({**frame, "duration_provisional": False})
    assert portal._Handler._event_key(handler) != before


# -- ruling 4: title precedence ------------------------------------------------------------
@pytest.mark.parametrize("ours, reported, own, expected", [
    ("Heat", "heat.mkv", True, "Heat"),                       # ours wins for our stream
    ("Heat", "Default Media Receiver", True, "Heat"),
    ("", "Heat", True, "Heat"),                               # nothing of ours: theirs
    ("Heat", "Lo-fi beats", False, "Lo-fi beats"),            # theirs wins for external
    ("Heat", "Default Media Receiver", False, "Heat"),         # never a generic name
    (None, "Default Media Receiver", False, ""),
    (None, "Living Room TV", False, ""),                      # the receiver's own name
    (None, "YouTube", False, ""),                             # the app's name
    ("Default Media Receiver", None, True, ""),
    ("Heat", "Untitled", False, "Untitled"),                  # a real external title survives
])
def test_title_precedence(ours, reported, own, expected):
    assert fp.choose_title(ours, reported, own=own, names=("Living Room TV", "YouTube")) == expected


def test_external_snapshot_never_names_a_cast_after_its_receiver_or_app():
    model = he.ExternalPlayback()
    base = {"player_state": "PLAYING", "current_time": 3.0, "duration": 60.0,
            "content_id": "https://example.com/v.mp4", "display_name": "Default Media Receiver"}
    model.observe("tv", {**base, "title": "Default Media Receiver"}, ours=False)
    assert model.snapshot()["title"] is None
    model.observe("tv", {**base, "title": "Big Buck Bunny"}, ours=False)
    assert model.snapshot()["title"] == "Big Buck Bunny"


# -- page: the starting clock and the browser length probe ---------------------------------
def _node(script: str) -> None:
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    result = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_page_runs_our_starting_cast_from_zero_and_the_receiver_confirms():
    from test_playhead_push import HARNESS, _playhead_source
    _node(HARNESS + _playhead_source() + r"""
const film={title:"Heat",session_id:"s",active:true,state:"BUFFERING",starting:true,position:0,duration:6000,rate:1,starting_age_ms:0};
trackPlayhead(film);
assert.equal(shown(),0,"0:00 the moment it is accepted");
assert.equal(frames.length,0,"no fictitious film playback while loading");
now+=1000;
trackPlayhead({...film,starting_age_ms:1000});
assert.equal(shown(),0,"acceptance age is not film position");
now+=3000;trackPlayhead({...film,state:"PLAYING",starting:false,position:0.2,starting_age_ms:0});
assert.ok(Math.abs(shown()-0.2)<1e-6,"the receiver's real position wins at once");
trackPlayhead({...film,external_view:true,starting_age_ms:9000});
assert.equal(shown(),0,"an external cast never runs on our anchor");
""")


def _probe_source() -> str:
    source = portal._HTML
    start = source.index("function probeMediaDuration(")
    return source[start:source.index("const UPLOAD_FINGERPRINT_BYTES=")]


PROBE_HARNESS = r"""
const assert=require("node:assert/strict");
let made=[],revoked=[],timers=[];
const document={createElement:tag=>{const el={tag,attrs:{},setAttribute(k,v){this.attrs[k]=v},removeAttribute(){this.src=""},load(){}};made.push(el);return el}};
const URL={createObjectURL:()=>"blob:1",revokeObjectURL:u=>revoked.push(u)};
function setTimeout(fn){timers.push(fn);return timers.length}function clearTimeout(){}
"""


def test_browser_length_probe_resolves_once_and_always_revokes():
    _node(PROBE_HARNESS + _probe_source() + r"""
(async()=>{
  let p=probeMediaDuration({name:"film.mkv",type:"video/x-matroska"});
  made[0].duration=5400.5;made[0].onloadedmetadata();
  assert.equal(await p,5400.5);assert.equal(made[0].tag,"video");assert.equal(made[0].attrs.disableremoteplayback,"","the hidden probe element can never be cast");assert.deepEqual(revoked,["blob:1"]);
  assert.equal(made[0].src,"","the element lets go of the file");
  p=probeMediaDuration({name:"song.mp3",type:""});
  assert.equal(made[1].tag,"audio");made[1].duration=Infinity;made[1].onloadedmetadata();
  assert.equal(await p,null,"an endless or unknown length is not sent");
  p=probeMediaDuration({name:"x.mkv",type:""});made[2].onerror();assert.equal(await p,null);
  p=probeMediaDuration({name:"slow.mkv",type:""});timers.at(-1)();
  assert.equal(await p,null,"a header that never arrives times out");
  assert.equal(revoked.length,4,"every object URL is revoked");
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_upload_start_sends_the_probed_length_only_when_known():
    script = portal._HTML
    assert "const lengthProbe=lengthFor(file);" in script
    assert "slice(0,3))void lengthFor(picked);" in script, "probed at pick time, a few at a time"
    assert "...(duration?{duration}:{})" in script
