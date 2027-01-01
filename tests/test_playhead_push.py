"""Playhead priority (#4000): transport changes are pushed at once, coalesced, and the
page paints seeks and pauses optimistically, reconciling with the pushed frames."""
from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import headless_external as he
import portal
import portal_status

PIN = "123456"
FILM = {"title": "Film", "state": "PLAYING", "position": 10.0, "duration": 600.0, "rate": 1.0,
        "queue": [], "external": None}


# -- daemon: publish wakes streams; seeks and another app's transport are changes ----------
def test_wait_newer_wakes_on_a_new_revision_but_not_on_a_heartbeat():
    snapshot = portal_status.PublishedStatus()
    version = snapshot.publish(dict(FILM))
    started = time.monotonic()
    assert snapshot.wait_newer(version, 0.05) == version  # nothing new: times out
    assert time.monotonic() - started >= 0.04
    woke = []
    waiter = threading.Thread(target=lambda: woke.append(snapshot.wait_newer(version, 5.0)))
    waiter.start()
    snapshot.publish(dict(FILM))  # identical: a heartbeat, not a revision
    time.sleep(0.05)
    assert woke == []
    snapshot.publish({**FILM, "position": 40.0})
    waiter.join(2)
    assert woke == [version + 1]


def test_event_key_reports_rate_and_external_transport_but_not_the_playhead():
    from types import SimpleNamespace
    snapshot = portal_status.PublishedStatus()
    handler = SimpleNamespace(server=SimpleNamespace(
        status_peek=snapshot.peek, uploads=None, room=SimpleNamespace(seq=1), link_jobs=None))
    external = {"title": "Clip", "position": 5.0, "paused": False, "buffering": False, "rate": 1.0}
    state = {**FILM, "state": "EXTERNAL", "external": dict(external)}
    snapshot.publish(state)
    before = portal._Handler._event_key(handler)
    snapshot.publish({**state, "position": 6.0, "external": {**external, "position": 6.0}})
    assert portal._Handler._event_key(handler) == before
    for change in ({"paused": True}, {"buffering": True}, {"rate": 2.0}):
        snapshot.publish({**state, "external": {**external, **change}})
        assert portal._Handler._event_key(handler) != before, change
    snapshot.publish({**FILM, "rate": 1.0})
    own = portal._Handler._event_key(handler)
    snapshot.publish({**FILM, "rate": 1.5})
    assert portal._Handler._event_key(handler) != own


def test_playhead_jump_is_a_seek_not_ordinary_playback():
    sent = portal._playhead_motion({**FILM, "snapshot_age_ms": 500}, 100.0)
    assert sent == (10.0, 1.0, 99.5)
    assert not portal._playhead_jumped(sent, {**FILM, "position": 13.0}, 102.5)  # played on
    assert portal._playhead_jumped(sent, {**FILM, "position": 120.0}, 102.5)    # seek forward
    assert portal._playhead_jumped(sent, {**FILM, "position": 2.0}, 102.5)      # seek back
    paused = portal._playhead_motion({**FILM, "state": "PAUSED"}, 100.0)
    assert not portal._playhead_jumped(paused, {**FILM, "state": "PAUSED"}, 160.0)
    assert portal._playhead_jumped(paused, {**FILM, "state": "PAUSED", "position": 30.0}, 101.0)
    ext = {**FILM, "state": "EXTERNAL", "position": 50.0,
           "external": {"position": 50.0, "paused": True}}
    standing = portal._playhead_motion(ext, 100.0)
    assert standing[1] == 0.0  # a paused external cast does not advance
    assert not portal._playhead_jumped(standing, ext, 130.0)
    assert not portal._playhead_jumped(None, ext, 130.0)
    assert portal._playhead_motion({"position": "x"}, 1.0) is None


class _Stream:
    """A logged-in reader of /api/events on a real loopback room server."""

    def __init__(self, *, wake: bool = True, first_seek: float | None = None) -> None:
        self.snapshot = portal_status.PublishedStatus()
        self.snapshot.publish(dict(FILM))
        self.server = portal._PortalHTTPServer(("127.0.0.1", 0), PIN, lambda *_a: {},
                                               status_snapshot=self.snapshot.read)
        self.server.status_peek = self.snapshot.peek
        if wake:
            self.server.status_wait = self.snapshot.wait_newer
        port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02},
                         daemon=True).start()
        host = f"127.0.0.1:{port}"
        conn = HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/api/login", body=json.dumps({"pin": PIN, "name": "Guest"}),
                     headers={"Host": host, "Origin": f"http://{host}",
                              "Content-Type": "application/json"})
        response = conn.getresponse()
        response.read()
        cookie = response.getheader("Set-Cookie").split(";", 1)[0]
        conn.close()
        if first_seek is not None:
            def first_snapshot():
                old = self.snapshot.read()
                self.server.status_snapshot = self.snapshot.read
                # Publication between snapshot capture and first SSE frame.
                self.snapshot.publish({**FILM, "position": first_seek})
                return old
            self.server.status_snapshot = first_snapshot
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.sock.sendall(f"GET /api/events HTTP/1.1\r\nHost: {host}\r\nCookie: {cookie}\r\n\r\n".encode())
        self.frames: list[tuple[float, dict]] = []
        threading.Thread(target=self._read, daemon=True).start()
        self.wait_for(lambda s: s.get("title") == "Film")

    def _read(self) -> None:
        buffer = b""
        while True:
            try:
                data = self.sock.recv(65536)
            except OSError:
                return
            if not data:
                return
            buffer += data
            while b"\n\n" in buffer:
                event, buffer = buffer.split(b"\n\n", 1)
                for line in event.split(b"\n"):
                    if line.startswith(b"data: "):
                        self.frames.append((time.monotonic(), json.loads(line[6:])["state"]))

    def wait_for(self, match, since: int = 0, timeout: float = 5.0) -> float | None:
        started = time.monotonic()
        while time.monotonic() - started < timeout:
            for at, state in self.frames[since:]:
                if match(state):
                    return at
            time.sleep(0.005)
        return None

    def close(self) -> None:
        self.server.stopping.set()
        self.sock.close()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stream():
    value = _Stream()
    yield value
    value.close()


def test_seek_and_external_pause_are_pushed_at_once_not_on_the_resend_tick(stream):
    # Before #4000 both waited for the 10 s resend; allow a loaded CI host 2 s.
    for state, match in (
        ({**FILM, "position": 300.0}, lambda s: s.get("position", 0) >= 299),
        ({**FILM, "state": "EXTERNAL", "position": 50.0,
          "external": {"title": "Clip", "position": 50.0, "paused": False}},
         lambda s: s.get("state") == "EXTERNAL"),
        ({**FILM, "state": "EXTERNAL", "position": 50.0,
          "external": {"title": "Clip", "position": 50.0, "paused": True}},
         lambda s: (s.get("external") or {}).get("paused") is True),
    ):
        since = len(stream.frames)
        published = time.monotonic()
        stream.snapshot.publish(state)
        at = stream.wait_for(match, since, timeout=5.0)
        assert at is not None and at - published < 2.0, state


def test_bursts_coalesce_to_at_most_ten_frames_a_second_and_end_on_the_latest(stream):
    since = len(stream.frames)
    for index in range(59):  # a seek storm; CI scheduling can stretch the burst
        stream.snapshot.publish({**FILM, "position": 100.0 + index * 5})
        time.sleep(0.015)
    published = time.monotonic()
    stream.snapshot.publish({**FILM, "position": 395.0})
    at = stream.wait_for(lambda s: s.get("position") == 395.0, since, timeout=3.0)
    assert at is not None and at - published < 3.0
    frames = [at for at, _state in stream.frames[since:]]
    assert 1 <= len(frames)
    window = frames[-1] - frames[0]
    # At most one frame per 100 ms (plus the first), whatever the host load.
    assert len(frames) <= int(window / portal.EVENT_MIN_FRAME_SECONDS) + 2, (len(frames), window)



def test_seek_during_initial_snapshot_is_pushed_without_waiting_for_resend():
    value = _Stream(first_seek=300.0)
    try:
        assert value.frames[0][1]["position"] == FILM["position"]
        at = value.wait_for(lambda s: s.get("position") == 300.0, since=1, timeout=3.0)
        assert at is not None and at - value.frames[0][0] < 3.0
    finally:
        value.close()


def test_ordinary_playback_publishes_do_not_push_frames(stream):
    since = len(stream.frames)
    started = time.monotonic()
    for step in range(8):  # the clock moving as projected is not a change
        time.sleep(0.1)
        stream.snapshot.publish({**FILM, "position": 10.0 + (time.monotonic() - started)})
    time.sleep(0.3)
    assert stream.frames[since:] == []


def test_streams_without_a_wake_hook_keep_the_polling_fallback():
    value = _Stream(wake=False)
    try:
        since = len(value.frames)
        published = time.monotonic()
        value.snapshot.publish({**FILM, "state": "PAUSED"})
        at = value.wait_for(lambda s: s.get("state") == "PAUSED", since)
        assert at is not None and at - published < 2.0
    finally:
        value.close()


# -- external observation: quick after commands and at track ends, cheap when idle ---------
class _Port:
    name = "192.168.1.20:8009"

    def __init__(self, info):
        self.info = info

    def external_info(self):
        return self.info


def _watch(info, ours=False, *, settled=True):
    model = he.ExternalPlayback()
    port = _Port(info)
    watch = he.ExternalWatch(model, lambda: port, lambda: ours, lambda: None)
    watch.port = port
    watch.tick()
    while settled and watch._follow:  # past the new-media burst
        watch.next_interval()
    return watch


PLAYING = {"player_state": "PLAYING", "current_time": 61.0, "duration": 600.0,
           "content_id": "abc", "display_name": "YouTube", "supported_media_commands": 3}


def test_commands_get_a_bounded_burst_of_quick_reads_then_the_active_cadence():
    watch = _watch(dict(PLAYING))
    assert watch.next_interval() == he.ACTIVE_INTERVAL
    watch.poke()
    burst = [watch.next_interval() for _ in range(he.FOLLOW_READS)]
    assert burst == [he.FOLLOW_INTERVAL] * he.FOLLOW_READS
    assert watch.next_interval() == he.ACTIVE_INTERVAL
    assert he.COMMAND_SETTLE < 0.4  # tighter than the old settle


def test_a_new_cast_or_track_is_read_at_4hz_for_5s_then_settles():
    watch = _watch(dict(PLAYING), settled=False)
    burst = [watch.next_interval() for _ in range(he.NEW_MEDIA_READS)]
    assert burst == [0.25] * 20 and sum(burst) == 5.0
    assert watch.next_interval() == he.ACTIVE_INTERVAL
    watch.tick()  # the same media again: no new burst
    assert watch.next_interval() == he.ACTIVE_INTERVAL
    watch.port.info = {**PLAYING, "content_id": "next-track"}
    watch.tick()
    assert watch.next_interval() == he.NEW_MEDIA_INTERVAL
    watch.poke()  # a command during the burst does not slow it down
    assert watch.next_interval() == he.NEW_MEDIA_INTERVAL


def test_idle_receivers_stay_on_the_cheap_cadence_even_after_a_poke():
    watch = _watch({"player_state": "IDLE"})
    watch.poke()
    assert watch.next_interval() == he.IDLE_INTERVAL
    assert watch.next_interval() == he.IDLE_INTERVAL


def test_the_next_read_lands_just_after_a_playing_track_ends():
    watch = _watch({**PLAYING, "current_time": 599.4})
    interval = watch.next_interval()
    assert he.END_MARGIN < interval < 0.6 + he.END_MARGIN + 0.1
    ended = _watch({**PLAYING, "current_time": 600.0})
    assert ended.next_interval() == he.ACTIVE_INTERVAL  # no tight loop once past the end
    paused = _watch({**PLAYING, "player_state": "PAUSED", "current_time": 599.4})
    assert paused.next_interval() == he.ACTIVE_INTERVAL


def test_time_from_a_receiver_change_to_the_frame_a_page_gets(stream, monkeypatch, capsys):
    """Fake receiver, real watch thread, real event stream: how late the playhead is (#4000)."""
    port = _Port({**PLAYING, "player_state": "PAUSED", "title": "Clip"})
    model, reads, settled = he.ExternalPlayback(), [], threading.Event()

    def external_info():
        reads.append(1)
        if len(reads) == 2:
            settled.set()
        return port.info
    port.external_info = external_info

    def publish():
        shown = model.snapshot() or {}
        stream.snapshot.publish({**FILM, "state": "EXTERNAL", "position": shown.get("position"),
                                 "external": shown})
    watch = he.ExternalWatch(model, lambda: port, lambda: False, publish)
    monkeypatch.setattr(he, "NEW_MEDIA_READS", 1)
    late = {}

    def change(name, *, command, **info):
        since, port.info = len(stream.frames), {**port.info, **info}
        changed = time.monotonic()
        if command:
            watch.poke()
        want = info.get("current_time")
        at = stream.wait_for(lambda s: (s.get("external") or {}).get("position") == want, since, timeout=15.0)
        assert at is not None, f"{name}: no frame"
        late[name] = at - changed

    watch.start()
    try:
        assert stream.wait_for(lambda s: (s.get("external") or {}).get("position") == 61.0)
        assert settled.wait(5)                              # past the quick read a new cast gets
        change("seek with the TV remote", command=False, current_time=200.0)
        monkeypatch.setattr(he, "ACTIVE_INTERVAL", 60.0)    # from here only the early read can explain a frame
        change("one last ordinary read", command=False, current_time=250.0)
        change("seek from the page", command=True, current_time=300.0)
    finally:
        watch.close()
    with capsys.disabled():
        print("\n" + "; ".join(f"{name}: {seconds:.2f} s" for name, seconds in late.items()
                               if not name.startswith("one last")))
    assert late["seek with the TV remote"] < 1.5 + 2.0      # one ordinary read, and a loaded host
    assert late["seek from the page"] < he.COMMAND_SETTLE + 2.0


# -- page: optimistic seek and pause, reconcile, frame-synced painting ---------------------
def _playhead_source() -> str:
    source = portal._HTML
    # The harness's clock stub travels with the slice it serves.
    return ("const clock=pos=>pos.toFixed(1);\n"
            + source[source.index("function projectPosition("):source.index("let queueRenderKey=")])


def _optimistic_source() -> str:
    source = portal._HTML
    start = source.index("let transportRollback=null;")
    end = source.index("function optimisticTransport(")
    return source[start:source.index("\nfunction ", end + 1)]


HARNESS = r"""
const assert=require("node:assert/strict");
let now=0,frames=[],cancelled=0,toggles=[];
const editingControls=new Set(),pendingControls=new Map(),document={hidden:false};
let csrf="token",stalePage=false;
const performance={now:()=>now};
function setTimeout(fn){return 0}function clearTimeout(){}
function requestAnimationFrame(fn){frames.push(fn);return frames.length}
function cancelAnimationFrame(){cancelled++;frames=[]}
const nodes={dashboard:{dataset:{}}};
const $=id=>nodes[id]??={value:0,textContent:"",hasAttribute:()=>true};
const renderPlaybackToggle=s=>toggles.push(s),monitorText=()=>{};
function frame(ms){now+=ms;const run=frames;frames=[];for(const f of run)f(now)}
const shown=()=>Number($("seek").value);
"""


def _assert_node(scenario: str) -> None:
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    result = subprocess.run(["node", "-"], input=HARNESS + _playhead_source() + _optimistic_source() + scenario,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_optimistic_seek_paints_at_once_and_ignores_frames_from_before_the_seek():
    _assert_node(r"""
const film={title:"Film",session_id:"s",state:"PLAYING",position:10,duration:600,rate:1};
trackPlayhead(film);
assert.equal(frames.length,1,"frame-synced while on screen");
optimisticTransport("seek",300);
assert.equal(shown(),300,"the playhead lands where the guest let go");
frame(500);
assert.ok(Math.abs(shown()-300.5)<1e-6,"and keeps running from there");
trackPlayhead({...film,position:10.6});            // the receiver has not applied it yet
assert.ok(Math.abs(shown()-300.5)<1e-6,"a stale frame never jumps back");
now+=500;trackPlayhead({...film,position:301.2});  // agrees within tolerance: confirmed
assert.equal(playheadHold,null);
assert.ok(Math.abs(shown()-301)<1e-6,"no jump on confirmation");
frame(600);
assert.ok(Math.abs(shown()-301.8)<1e-6,"drift glides onto the receiver clock");
""")


def test_a_disagreeing_receiver_wins_after_the_hold_and_failures_release_it():
    _assert_node(r"""
const film={title:"Film",session_id:"s",state:"PLAYING",position:10,duration:600,rate:1};
trackPlayhead(film);
optimisticTransport("seek",300);
now+=4100;trackPlayhead({...film,position:14});
assert.equal(shown(),14,"after the hold the receiver is authoritative");
optimisticTransport("seek",200);
assert.equal(shown(),200);
rollbackTransport();
assert.equal(playheadHold,null);
assert.ok(Math.abs(shown()-14)<1e-6,"a failed seek restores the playhead it replaced");
trackPlayhead({...film,position:14.1});
frame(600);
assert.ok(Math.abs(shown()-14.7)<1e-6,"and the next snapshot is followed, with no hold");
optimisticTransport("seek",250);
trackPlayhead({...film,title:"Next film",position:0});
assert.equal(shown(),0,"other media is never held back");
""")


def test_optimistic_pause_holds_until_the_receiver_reports_it():
    _assert_node(r"""
const film={title:"Film",session_id:"s",state:"PLAYING",position:10,duration:600,rate:1};
trackPlayhead(film);
now+=1000;optimisticTransport("play_pause");
assert.deepEqual(toggles,["PAUSED"]);
assert.equal(shown(),11);assert.equal(frames.length,0,"a paused playhead stops painting");
now+=300;trackPlayhead({...film,position:11.2});   // still playing on the receiver
assert.equal(shown(),11,"the old state does not restart the clock");
assert.equal(frames.length,0);
trackPlayhead({...film,state:"PAUSED",position:11.3});
assert.equal(playheadHold,null);assert.equal(shown(),11.3);
""")


def test_frame_synced_painting_stops_when_hidden_paused_or_ended():
    _assert_node(r"""
const film={title:"Film",session_id:"s",state:"PLAYING",position:10,duration:600,rate:1};
trackPlayhead(film);
assert.equal(frames.length,1);
document.hidden=true;frame(16);
assert.equal(frames.length,0,"hidden tabs do not paint or re-arm");
document.hidden=false;schedulePlayhead();assert.equal(frames.length,1);
stopPlayhead();assert.equal(cancelled,1);assert.equal(playheadRaf,0);
trackPlayhead({...film,state:"PAUSED"});assert.equal(frames.length,0);
trackPlayhead({...film,position:600});assert.equal(frames.length,0);
""")


def test_a_seek_parked_behind_a_command_in_flight_lands_at_once_and_stays_put():
    """#5480: releasing the thumb while another control is in flight used to snap back."""
    _assert_node(r"""
const film={title:"Film",session_id:"s",state:"PLAYING",position:10,duration:600,rate:1};
trackPlayhead(film);
optimisticTransport("seek",100);                    // first seek is in flight
pendingControls.set("seek:",{action:"seek",value:500,extra:{}});
paintParkedSeek(500);                               // second seek waits behind it
assert.equal(shown(),500,"the parked seek lands where the guest let go");
assert.equal(transportRollback.playhead.s.position,10,"the rollback keeps the truth before the command in flight");
frame(500);
assert.ok(Math.abs(shown()-500.5)<1e-6,"and keeps running from there");
trackPlayhead({...film,position:100.6});            // the receiver confirms only the first seek
assert.ok(Math.abs(shown()-500.5)<1e-6,"the first seek's confirmation never pulls the thumb back");
now+=6000;trackPlayhead({...film,position:107});    // slow receiver: still parked after the hold window
assert.ok(Math.abs(shown()-506.5)<1e-6,"a waiting seek keeps its place past the hold window");
pendingControls.delete("seek:");                    // superseded (Stop) or lost: nothing left to wait for
trackPlayhead({...film,position:107});
assert.equal(shown(),107,"then the receiver is authoritative again");
paintParkedSeek(-1);paintParkedSeek(NaN);
assert.equal(shown(),107,"an invalid value paints nothing");
""")


def test_page_paints_a_parked_seek_before_it_waits():
    script = portal._HTML
    parked = script.split('pendingControls.set(key,{action,value,extra});', 1)[1].split("return;", 1)[0]
    assert 'if(action==="seek")paintParkedSeek(value);' in parked


def test_seek_bar_owns_its_touch_gesture_so_a_diagonal_drag_is_not_cancelled():
    """#5480: a drag that turned into a page scroll fired pointercancel and dropped the seek."""
    import re
    rule = re.search(r"#seek\{appearance:none[^}]*\}", portal._HTML)
    assert rule and "touch-action:none" in rule.group(0)
    assert '$("seek").addEventListener("pointercancel",cancelSeekPreview);' in portal._HTML


def test_page_sends_seek_optimistically_and_releases_on_failure():
    script = portal._HTML
    assert 'if(!busy&&action==="seek")optimisticTransport(action,value);' in script
    rollback = script.split("function rollbackTransport(", 1)[1].split("function optimisticTransport(", 1)[0]
    assert "playheadHold=null;" in rollback and "if(!queueEdit)rollbackTransport();" in script


@pytest.mark.parametrize("before,after", [
    ({"session_id": "old"}, {"session_id": "new"}),
    ({"receiver": "TV 1"}, {"receiver": "TV 2"}),
    ({"external_app": "App 1"}, {"external_app": "App 2"}),
    ({"session_id": None}, {"session_id": None}),
    ({"duration": 601}, {"duration": 600}),
])
def test_drift_correction_never_crosses_timeline_identity(before, after):
    _assert_node(r"""
const film={title:"Film",session_id:"s",receiver:"TV",state:"PLAYING",position:50,duration:600,rate:1};
trackPlayhead({...film,...BEFORE});
trackPlayhead({...film,position:50.7,...AFTER});
assert.equal(shown(),50.7,"new timeline must paint the authoritative position immediately");
""".replace("BEFORE", json.dumps(before)).replace("AFTER", json.dumps(after)))


def test_drift_correction_never_holds_an_old_endpoint():
    _assert_node(r"""
const film={title:"Film",session_id:"s",receiver:"TV",state:"PLAYING",position:600,duration:600,rate:1};
trackPlayhead(film);
assert.equal(frames.length,0);
trackPlayhead({...film,position:599});
assert.equal(shown(),599);
assert.equal(frames.length,1,"a corrected endpoint must resume the timer");
frame(600);
assert.ok(Math.abs(shown()-599.6)<1e-6);
""")


def test_drift_correction_does_not_overshoot_a_known_end():
    _assert_node(r"""
const film={title:"Film",session_id:"s",receiver:"TV",state:"PLAYING",position:599.9,duration:600,rate:1};
trackPlayhead(film);
trackPlayhead({...film,position:599.8});
assert.equal(shown(),599.8);
frame(200);
assert.equal(shown(),600);
assert.equal($("elapsed").textContent,"600.0");
assert.equal(frames.length,0);
""")


def test_small_same_timeline_drift_still_glides():
    _assert_node(r"""
const film={title:"Film",session_id:"s",receiver:"TV",state:"PLAYING",position:50,duration:600,rate:1};
trackPlayhead(film);
trackPlayhead({...film,position:50.7});
assert.equal(shown(),50);
frame(600);
assert.ok(Math.abs(shown()-51.3)<1e-6);
""")
