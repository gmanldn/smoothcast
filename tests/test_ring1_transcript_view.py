"""#9948 the full transcript: reading it, filling it in, and the view's text."""
from __future__ import annotations

import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import portal
import portal_transcript
import portal_transcript_view
import subtitle_asr
import subtitle_engine
from portal_errors import PortalRequestError
from test_ring1_transcript_tv import Room, settle


@pytest.fixture
def room(tmp_path, monkeypatch):
    built = Room(tmp_path, monkeypatch)
    built.ask("start")
    yield built
    built.speech.stop()


def read(room, token=0, since=0, who="guest", host=False):
    return portal_transcript.apply(room, {"op": "cues", "token": token, "since": since,
                                          "_portal_auth_key": who, "_portal_host": host})


def test_a_guest_reads_only_what_is_new(room):
    room.heard(100.0, 110.0, "one")
    first = read(room)
    assert [c["text"] for c in first["cues"]] == ["one"] and first["total"] == 1
    assert first["position"] == 100.0 and first["begins"] == 100.0 and first["can_control"] is False
    room.heard(110.0, 120.0, "two")
    assert [c["text"] for c in read(room, first["token"], 1)["cues"]] == ["two"]
    assert [c["text"] for c in read(room, first["token"] - 1, 1)["cues"]] == ["one", "two"]
    with pytest.raises(PortalRequestError) as refused:
        read_op = {"op": "whole", "_portal_auth_key": "guest", "_portal_host": False}
        portal_transcript.apply(room, read_op)
    assert refused.value.status == 403
    assert "all\n" not in room.child.stdin.getvalue()  # reading never changes the job
    room.owner.playback_display = lambda item: (101.0, 7200.0, "PLAYING")  # the owner's real shape
    assert portal_transcript.follow(room, {"op": "cues"})["total"] == 2
    room.ask("stop")
    assert read(room, first["token"], 2)["token"] == 0


def test_the_whole_film_stays_wanted_with_no_tv_and_no_page(room):
    room.ask("whole")
    room.publish()
    room.ask("status")  # neither may put the look-ahead limit back
    room.ask("tv_on")
    room.ask("tv_off")
    sent = room.child.stdin.getvalue()
    assert sent.count("all\n") == 1 and "limit\n" not in sent
    assert read(room)["whole"] is True
    before = room.child.stdin.getvalue().count("pos ")
    room.child.say(done=140.0)  # each chunk answers with a position: the child's idle exit waits for one
    settle(lambda: room.child.stdin.getvalue().count("pos ") > before)


def test_speaker_is_passed_on_only_when_it_is_a_number():
    engine = subtitle_engine.SpeechEngine()
    engine._cues = subtitle_asr.CueSession("film")
    engine._cues.cues = [SimpleNamespace(start=0.0, end=1.0, text="a", **extra)
                         for extra in ({"speaker": 2}, {"speaker": True}, {"speaker": -1}, {})]
    engine._serial = 7
    assert [row.get("speaker") for row in engine.page(7, 0)["cues"]] == [2, None, None, None]


def test_word_duration_survives_page_but_not_trimming_or_invalid_data():
    engine = subtitle_engine.SpeechEngine()
    session = engine._cues = subtitle_asr.CueSession("film")
    engine._serial = 7
    for start, end, measured in [(0.0, 5.0, 2.0), (4.0, 6.0, 1.5),
                                 (7.0, 8.0, float("nan")), (8.0, 9.0, 2.0)]:
        assert session.accept("film", 0, subtitle_asr.Cue(start, end, "line", speech_seconds=measured))
    assert [row.get("speech_seconds") for row in engine.page(7, 0)["cues"]] == [2.0, None, None, None]


def test_word_evidence_is_generation_fenced_and_survives_valid_page():
    engine = subtitle_engine.SpeechEngine()
    session = engine._cues = subtitle_asr.CueSession("film")
    engine._serial = 9
    words = [{"text": " one", "start": 0.2, "end": 0.6, "probability": 0.91},
             {"text": " two", "start": 0.9, "end": 1.4, "probability": 0.88}]
    cue = subtitle_asr.Cue(0.0, 2.0, "one two", word_timing=words)
    assert not session.accept("other", 0, cue)
    assert not session.accept("film", 1, cue)
    assert session.accept("film", 0, cue)
    assert engine.page(9, 0)["cues"][0]["word_timing"] == words
    shifted = [dict(word, start=word["start"] + 1.5, end=word["end"] + 1.5) for word in words]
    assert session.accept("film", 0, subtitle_asr.Cue(1.5, 3.5, "one two", word_timing=shifted))
    assert "word_timing" not in engine.page(9, 0)["cues"][1]
    assert session.accept("film", 0, subtitle_asr.Cue(4.0, 5.0, "not the words", word_timing=words))
    assert "word_timing" not in engine.page(9, 0)["cues"][2]
    session.fence()
    assert not session.accept("film", 0, cue)
    assert engine.page(9, 0)["cues"] == []


def test_route_forwards_the_place_read_to():
    sent = []
    server = SimpleNamespace(
        session_participant=lambda _t: "guest", _session_key=lambda _t: "key",
        session_key_has_capability=lambda _k, capability: capability == "room:read",
        dispatch=lambda _n, payload: sent.append(payload) or {})
    handler = SimpleNamespace(server=server, _cookie_token=lambda: "t",
                              _error=lambda *a: pytest.fail(str(a)), _send=lambda *a: None)
    portal_transcript.respond(handler, {"op": "cues", "token": 5, "since": -1})
    assert sent == [{"op": "cues", "token": 5, "_portal_auth_key": "key", "_portal_host": False}]


def test_the_page_has_the_button_and_the_view():
    page = portal._page_template()
    assert 'id="transcriptOpen"' in page and 'id="transcriptDialog"' in page
    # The view's script binds the button as it parses, so the button must come first.
    assert page.index('id="transcriptOpen"') < page.index('id="transcriptDialog"')
    assert "innerHTML" not in portal_transcript_view._SCRIPT


def _luminance(colour):
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def test_speaker_backgrounds_keep_text_readable_in_both_themes():
    # The room's --text in each theme; rows use only that colour on a speaker background.
    for theme, text in ((0, "#0B1220"), (1, "#F4F7FB")):
        for pair in portal_transcript_view.SPEAKER_COLOURS:
            low, high = sorted((_luminance(pair[theme]), _luminance(text)))
            assert (high + 0.05) / (low + 0.05) >= 4.5, pair[theme]


_HARNESS = r"""
const nodes={};
function node(){const n={children:[],hidden:false,textContent:"",value:"",className:"",attrs:{},handlers:{},open:false,
  append(...c){n.children.push(...c)},replaceChildren(...c){n.children=c},
  insertBefore(c,at){n.children.splice(n.children.indexOf(at),0,c)},remove(){},
  setAttribute(k,v){n.attrs[k]=v},removeAttribute(k){delete n.attrs[k]},
  addEventListener(k,f){n.handlers[k]=f},dispatchEvent(e){n.handlers[e.type]?.(e)},
  showModal(){n.open=true},click(){}};return n}
const get=id=>nodes[id]||(nodes[id]=node());
global.document={getElementById:get,createElement:node,hidden:false};
global.csrf="t";global.shortcutState={active:true};get("title").textContent="Film";
const saved=[],posts=[];
global.Blob=class{constructor(p){saved.push(p.join(""))}};
URL.createObjectURL=()=>"blob:x";URL.revokeObjectURL=()=>{};
global.copyField=async field=>{saved.push(field.value);return true};
const cue=(start,end,text,speaker)=>speaker===undefined?{start,end,text}:{start,end,text,speaker};
let reply={token:3,from:0,total:4,state:"running",whole:false,can_control:true,begins:0,covered:30,position:10,
  cues:[cue(0,4,"hello <b>",0),cue(5,9,"again",0),cue(9,11,"reply",1),cue(20,22,"noise")]};
global.post=async(_,body)=>{posts.push(body);return reply};
let timer;global.setInterval=fn=>{timer=fn};
eval(SCRIPT);
(async()=>{
  await get("transcriptOpen").handlers.click();
  const sections=get("transcriptList").children.filter(n=>n.className.startsWith("section"));
  const out={ops:posts.map(p=>p.op),heads:sections.map(s=>s.children[0].textContent),
    colours:sections.map(s=>s.className)};
  get("transcriptText").handlers.click();get("transcriptSrt").handlers.click();
  // Stopped: the server has nothing, the page keeps its copy.
  reply={token:0,from:0,total:0,state:"ready",can_control:true,cues:[],position:null};
  await timer();await get("transcriptCopy").handlers.click();
  [out.text,out.srt,out.copy]=saved;out.status=get("transcriptViewStatus").textContent;
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_sections_rollup_downloads_and_a_copy_that_outlives_stop():
    script = portal_transcript_view._SCRIPT
    source = f"const SCRIPT={json.dumps(script)};\n{_HARNESS}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    out = json.loads(done.stdout)
    assert out["ops"] == ["cues"]
    assert out["heads"] == ["Speaker 1 · 00:00:00 – 00:00:09 · 9.0 s",
                            "Speaker 2 · 00:00:09 – 00:00:11 · 2.0 s",
                            "Unknown speaker · 00:00:20 – 00:00:22 · 2.0 s"]
    assert out["colours"] == ["section sp0", "section sp1", "section"]
    assert len(portal_transcript_view.SPEAKER_COLOURS) == 8
    for line in ("Speaker 1: 8.0 s, 66.7%, 1 section", "Speaker 2: 2.0 s, 16.7%, 1 section",
                 "Unknown speaker: 2.0 s, 16.7%, 1 section", "All speech: 12.0 s in 3 sections.",
                 "so far: 00:00:00 to 00:00:30", "00:00:00  hello <b>"):
        assert line in out["text"]
    assert out["srt"].startswith("1\n00:00:00,000 --> 00:00:04,000\nSpeaker 1: hello b\n\n2\n")
    assert "All speech" not in out["srt"] and "\nnoise\n" in out["srt"]
    assert "when it stopped" in out["copy"] and "stopped" in out["status"]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_rollup_uses_word_timing_and_keeps_unknown_speech():
    script = portal_transcript_view._SCRIPT
    harness = _HARNESS.replace(
        'cue(0,4,"hello <b>",0),cue(5,9,"again",0)',
        '{...cue(0,4,"hello <b>",0),speech_seconds:1},'
        '{...cue(5,9,"again",0),speech_seconds:1}')
    source = f"const SCRIPT={json.dumps(script)};\n{harness}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    out = json.loads(done.stdout)
    assert "Speaker 1: 2.0 s, 33.3%" in out["text"]
    assert "Unknown speaker: 2.0 s, 33.3%" in out["text"]
    assert "All speech: 6.0 s" in out["text"]
    assert "includes estimates from caption spans" in out["text"]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_stopped_copy_keeps_speaker_names_and_silence_clears_highlight():
    script = portal_transcript_view._SCRIPT
    harness = _HARNESS[:_HARNESS.index("(async()=>{")] + r"""
(async()=>{
  reply.names={"0":"Anna"};reply.position=2;
  await get("transcriptOpen").handlers.click();
  const section=()=>get("transcriptList").children.find(n=>n.className.startsWith("section"));
  const first=section().children[1];
  const active=first.attrs["aria-current"];
  reply={...reply,from:4,cues:[],position:4.5};await timer();
  const silent=first.attrs["aria-current"]===undefined;
  reply={token:0,from:0,total:0,state:"ready",can_control:true,cues:[],position:null,names:{"0":"Wrong"}};
  await timer();await get("transcriptCopy").handlers.click();
  const retained=saved[0],renameHidden=get("transcriptNames").hidden;
  reply={token:8,from:0,total:1,state:"finished",can_control:true,begins:0,covered:4,
    cues:[cue(0,4,"new",0)],position:1,names:{"0":"Bo"}};
  await timer();
  console.log(JSON.stringify({active,silent,retained,renameHidden,head:section().children[0].textContent}));
})();
"""
    source = f"const SCRIPT={json.dumps(script)};\n{harness}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    out = json.loads(done.stdout)
    assert out["active"] == "true" and out["silent"]
    assert "Anna: 8.0 s" in out["retained"] and "Wrong" not in out["retained"]
    assert out["renameHidden"]
    assert out["head"].startswith("Bo ·")


def test_a_stop_is_remembered_for_this_cast_only(room):
    ask = {"_portal_auth_key": "host", "_portal_host": True}

    def stopped():
        return portal_transcript.apply(room, {"op": "cues", **ask})["stopped"]

    assert stopped() is False
    room.ask("stop")
    assert stopped() is True
    room.new_cast()
    assert stopped() is False
    room.ask("stop")
    room.ask("start")
    assert stopped() is False


def _rename(room, speaker, name, host=True):
    return portal_transcript.apply(room, {"op": "rename", "speaker": speaker, "name": name,
                                          "_portal_auth_key": "k", "_portal_host": host})


def test_the_host_names_speakers_for_one_cast_and_guests_see_them(room, tmp_path):
    _rename(room, 0, "  Anna \n Lee ")
    assert read(room)["names"] == {"0": "Anna Lee"}
    room.ask("stop")
    assert read(room)["names"] == {"0": "Anna Lee"}  # still this cast
    with pytest.raises(PortalRequestError) as refused:
        _rename(room, 0, "Mallory", host=False)
    assert refused.value.status == 403
    for speaker, name in ((0, "<b>"), (0, "a\u202eb"), (0, "x" * 41), (-1, "a"), (True, "a"), (0, None)):
        with pytest.raises(PortalRequestError) as refused:
            _rename(room, speaker, name)
        assert refused.value.status == 400, (speaker, name)
    _rename(room, 0, "")
    assert read(room)["names"] == {}
    _rename(room, 1, "Bo")
    room.new_cast()
    room.publish()
    assert room.speech._names[1] == {} and read(room)["names"] == {}
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and b"Anna" in p.read_bytes()]


_OPEN = r"""
const nodes={};
function node(){const n={hidden:false,textContent:"",value:"",handlers:{},open:false,
  append(){},replaceChildren(){},setAttribute(){},removeAttribute(){},
  addEventListener(k,f){n.handlers[k]=f},showModal(){n.open=true}};return n}
const get=id=>nodes[id]||(nodes[id]=node());
global.document={getElementById:get,createElement:node,hidden:false};
global.csrf="t";global.setInterval=()=>{};
(async()=>{
  const out={};
  for(const [name,first,extra] of [["host","ready",{}],["guest","ready",{can_control:false}],
      ["stopped","ready",{stopped:true}],["complete","finished",{}],["running","running",{whole:true}],
      ["partial","running",{whole:false}],["idle","ready",{casting:false}],["missing","missing",{}],
      ["unknown","ready",{source_duration:null}],["refused","ready",{refuse:"Turn it on."}]]){
    for(const id in nodes)delete nodes[id];
    let state=first;const posts=[];global.shortcutState={active:extra.casting!==false};
    global.post=async(_,body)=>{posts.push(body);
      if(body.op==="start_full"){if(extra.refuse)throw new Error(extra.refuse);state="running";extra.whole=true}
      return {token:0,total:0,cues:[],can_control:true,whole:true,cast_session:7,source_duration:120,
        ...extra,state,analysis:state==="running"?{fraction:.25,eta_seconds:[30,60]}:null}};
    eval(SCRIPT);
    await get("transcriptOpen").handlers.click();
    const initial={ops:posts.filter(p=>p.op!=="cues"),estimate:get("transcriptViewEstimate").textContent,
      install:!get("transcriptViewInstall").hidden};
    if(["host","guest","stopped","partial","running","idle","refused"].includes(name))
      await get("transcriptViewStart").handlers.click();
    out[name]={...initial,started:posts.filter(p=>p.op!=="cues"),
      status:get("transcriptViewStatus").textContent,after:get("transcriptViewEstimate").textContent};
  }
  console.log(JSON.stringify(out));
})();
"""


def _opened():
    source = f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n{_OPEN}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_opening_the_view_starts_only_for_a_host_who_has_not_stopped():
    """#10210: opening starts nothing for anyone, so a host's Stop holds until they press Start."""
    out = _opened()
    assert {name: row["ops"] for name, row in out.items()} == {
        "host": [], "guest": [], "stopped": [], "complete": [], "running": [], "partial": [], "idle": [],
        "missing": [], "unknown": [], "refused": []}
    # Pressing Start names the cast that was reviewed; a guest, an idle room or a full job sends nothing.
    assert {name: row["started"] for name, row in out.items() if row["started"]} == {
        name: [{"op": "start_full", "cast_session": 7}] for name in ("host", "stopped", "partial", "refused")}
    assert [name for name, row in out.items() if row["install"]] == ["missing"]
    assert out["refused"]["status"] == "Turn it on."


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_full_file_time_is_worded_as_an_estimate():
    out = _opened()
    assert out["host"]["estimate"].startswith("Recording: ") and "Planning estimate" in out["host"]["estimate"]
    assert "It may take longer" in out["host"]["estimate"] and out["guest"]["estimate"] == ""
    assert "1 min 00 s – 4 min 00 s" in out["host"]["estimate"]
    assert "not benchmarked" in out["host"]["estimate"]
    assert "25%" in out["host"]["after"] and "Estimated remaining" in out["host"]["after"]
    assert "duration is known" in out["unknown"]["estimate"]


def test_full_start_retains_current_child_and_rejects_stale_cast(room):
    first = read(room, host=True)
    assert first["source_duration"] == 7200 and first["cast_session"] == room.owner.cast_session
    payload = {"op": "start_full", "cast_session": first["cast_session"], "_portal_host": True}
    with pytest.raises(PortalRequestError) as forbidden:
        portal_transcript.apply(room, {**payload, "_portal_host": False})
    assert forbidden.value.status == 403
    assert "all\n" not in room.child.stdin.getvalue()
    child = room.speech._child
    for _press in range(2):  # a second press never starts a second job
        portal_transcript.apply(room, payload)
    assert room.speech._child is child
    room.publish()  # nobody is reading: closing the view leaves the full job running
    assert room.speech._child is child
    assert read(room, host=True)["whole"] is True
    assert read(room, host=True)["token"] == first["token"]
    assert room.child.stdin.getvalue().count("all\n") == 1
    room.new_cast()
    with pytest.raises(PortalRequestError) as stale:
        portal_transcript.apply(room, payload)
    assert stale.value.status == 409


def test_the_route_forwards_the_reviewed_cast_only_for_a_host():
    sent, errors = [], []
    server = SimpleNamespace(session_participant=lambda _t: "p", _session_key=lambda _t: "key",
                             dispatch=lambda _n, payload: sent.append(payload) or {})
    handler = SimpleNamespace(server=server, _cookie_token=lambda: "t",
                              _error=lambda status, _text: errors.append(status), _send=lambda *a: None)
    for allowed in ("room:read", "room:host"):
        server.session_key_has_capability = lambda _k, capability, allowed=allowed: capability == allowed
        portal_transcript.respond(handler, {"op": "start_full", "cast_session": 3})
    assert errors == [403]
    assert sent == [{"op": "start_full", "cast_session": 3, "_portal_auth_key": "key", "_portal_host": True}]


def test_earlier_lines_are_served_after_later_ones_and_the_view_sorts_them(room):
    room.heard(100.0, 110.0, "later")
    first = read(room)
    room.child.say(ended=True)
    room.heard(5.0, 111.0, "earlier")
    assert [c["text"] for c in read(room, first["token"], 1)["cues"]] == ["earlier"]
    assert [c.text for c in room.speech.transcript()[0]] == ["earlier", "later"]
    assert read(room)["earlier"] is True and read(room)["begins"] == 100.0
    room.finish()
    assert read(room)["earlier"] is False and read(room)["begins"] == 0.0


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_view_orders_lines_that_arrive_late():
    harness = _HARNESS.split("(async()=>{")[0] + r"""
(async()=>{
  await get("transcriptOpen").handlers.click();
  reply={token:3,from:4,total:5,state:"finished",can_control:true,begins:0,covered:30,position:10,
    upgrade:true,cues:[cue(1,2,"first",1)]};
  await timer();get("transcriptSrt").handlers.click();
  console.log(JSON.stringify({srt:saved[0],install:!get("transcriptViewInstall").hidden,
    label:get("transcriptViewInstall").textContent}));
})();
"""
    source = f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n{harness}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    out = json.loads(done.stdout)
    assert out["srt"].startswith("1\n00:00:00,000 --> 00:00:04,000")
    assert "2\n00:00:01,000" in out["srt"] and out["srt"].count(" --> ") == 5
    assert out["install"] and out["label"] == "Install better speech models"


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_open_button_keeps_its_place_until_the_first_status_arrives():
    """#9787: the timer must not hide the button the last-known picture reserved, or the Live card moves."""
    head = f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n" + _HARNESS.split("(async()=>{", 1)[0]
    case = """(async()=>{
  const open=get("transcriptOpen"),out=[],tick=async()=>{await timer();out.push([open.hidden,open.disabled])};
  global.shortcutState=null;get("playback").dataset={stale:"1"};open.hidden=false;open.disabled=true;
  await tick();
  delete get("playback").dataset.stale;global.shortcutState={active:true};await tick();
  global.shortcutState={active:false};await tick();
  console.log(JSON.stringify(out));
})();"""
    result = subprocess.run(["node", "-e", head + case], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [[False, True], [False, False], [True, False]]
