"""What people do with a transcript: jump to a line, correct it, download it, say which language is spoken (#8530)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

import portal_transcript
import portal_transcript_view
import queue_metadata
import subtitle_asr
import subtitle_engine
import subtitle_transcribe
import transcript_track
import transcript_tv
import transcript_words
from portal_errors import PortalRequestError
from test_ring1_transcript_tv import Room, settle
from test_transcript_queue import desk, end, say  # noqa: F401 - a fixture


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setattr(transcript_track, "_texts", [])
    built = Room(tmp_path, monkeypatch)
    built.ask("start")
    yield built
    built.speech.stop()


def ask(room, op, host=True, **more):
    return portal_transcript.apply(room, {"op": op, "_portal_auth_key": "k", "_portal_host": host, **more})


def hear(room, start, text):
    """A line, once it has arrived: one from an earlier part changes nothing else to wait for."""
    before = ask(room, "cues")["total"]
    room.heard(start, start + 4, text)
    settle(lambda: ask(room, "cues")["total"] == before + 1)


def words(page):
    return [cue["text"] for cue in page["cues"]]


def test_a_corrected_line_reaches_every_page_once(room):
    hear(room, 100.0, "a wreck of nice beach")
    hear(room, 104.0, "second")
    first = ask(room, "cues", host=False)
    ask(room, "correct", token=first["token"], line=0, text="  recognise \n speech ")
    known = {"token": first["token"], "since": 2, "fixes": 0}
    after = ask(room, "cues", host=False, **known)
    assert after["fixed"] == [[0, "recognise speech"]] and after["fixes"] == 1 and after["cues"] == []
    assert ask(room, "cues", host=False, **{**known, "fixes": 1})["fixed"] == []
    assert words(ask(room, "cues", host=False)) == ["recognise speech", "second"]  # a page opened later


def test_the_right_line_is_corrected_when_an_earlier_part_was_read_afterwards(room):
    hear(room, 100.0, "late")
    hear(room, 10.0, "early")
    page = ask(room, "cues")
    assert words(page) == ["late", "early"]  # arrival order
    ask(room, "correct", token=page["token"], line=1, text="EARLY")
    assert words(ask(room, "cues")) == ["late", "EARLY"]
    assert [cue.text for cue in room.speech.transcript()[0]] == ["EARLY", "late"]  # film order
    hear(room, 200.0, "later still")
    assert words(ask(room, "cues"))[2] == "later still"


def test_a_removed_line_is_shown_and_saved_nowhere(room):
    hear(room, 100.0, "Thanks for watching!")
    hear(room, 104.0, "real")
    page = ask(room, "cues")
    before = transcript_track.rows(room.media)["revision"]
    ask(room, "correct", token=page["token"], line=0, text="")
    track = transcript_track.rows(room.media)
    assert [cue[2] for cue in track["cues"]] == ["real"] and track["revision"] > before
    assert transcript_tv.srt(room.speech.transcript()[0]).startswith("1\n00:01:44,000") and page["total"] == 2


@pytest.mark.parametrize(("who", "body", "status"), [
    ("guest", {"line": 0, "text": "x"}, 403), ("host", {"line": 5, "text": "x"}, 409), ("host", {"line": -1, "text": "x"}, 409),
    ("host", {"line": 0, "text": "x", "token": 1}, 409), ("host", {"line": 0, "text": "x" * 501}, 400),
    ("host", {"line": 0, "text": "a\u202eb"}, 400), ("host", {"line": True, "text": "x"}, 400), ("host", {"line": 0}, 400)])
def test_a_correction_that_does_not_fit_changes_nothing(room, who, body, status):
    hear(room, 100.0, "kept")
    token = ask(room, "cues")["token"]
    with pytest.raises(PortalRequestError) as refused:
        ask(room, "correct", host=who == "host", **{"token": token, **body})
    assert refused.value.status == status and words(ask(room, "cues")) == ["kept"]


def test_letters_that_need_joiners_can_be_written(room):
    hear(room, 100.0, "x")
    persian = "می\u200cخواهم"
    ask(room, "correct", token=ask(room, "cues")["token"], line=0, text=persian)
    assert words(ask(room, "cues")) == [persian]


def test_a_chosen_language_reaches_the_child_and_reads_a_finished_film_again(desk):  # noqa: F811
    film = desk.films[0]
    assert desk.reader.start(film, None, None) == ""
    settle(lambda: desk.children)
    assert desk.children[0].command[8:] == ["19", ""]
    say(desk.children[0], 1.0, "nonsense")
    end(desk.children[0])
    settle(lambda: desk.reader.view(film)["state"] == "finished")
    assert desk.reader.view(film)["language"] == "en" and desk.reader.view(film)["asked"] == ""
    assert desk.reader.start(film, None, None) == "" and len(desk.children) == 1  # nobody chose anything new
    assert desk.reader.start(film, None, "cy") == ""
    settle(lambda: len(desk.children) == 2)
    assert desk.children[1].command[8:] == ["19", "cy"] and desk.reader.view(film)["asked"] == "cy"
    assert desk.reader.view(film)["total"] == 0  # the old lines are gone, not mixed with the new


def test_the_child_reads_in_the_language_it_was_given(monkeypatch):
    seen = {}
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=lambda *_a, **_kw: "model"))
    monkeypatch.setattr(subtitle_transcribe.task_runtime, "shared", lambda: SimpleNamespace(
        scope=lambda: None, spawn_daemon=lambda *_a, **_kw: None))
    monkeypatch.setattr(subtitle_transcribe, "run", lambda *args: seen.update(language=args[8], sound=args[7]))
    monkeypatch.setattr(subtitle_transcribe.speaker_voices, "open_voices", lambda _folder: None)
    monkeypatch.setattr(subtitle_transcribe.os, "nice", lambda by: seen.update(nice=by), raising=False)
    monkeypatch.setattr(subtitle_transcribe, "keep_cache_beside", lambda _folder: None)
    start = ["--run", "models", "film", "0.000", "ffmpeg", "1"]
    assert subtitle_transcribe.main([*start, "19", "cy"]) == 0 and seen == {"language": "cy", "sound": 1, "nice": 19}
    assert subtitle_transcribe.main([*start, "19", ""]) == 0 and seen["language"] is None
    assert subtitle_transcribe.main(start) == 0 and seen == {"language": None, "sound": 1, "nice": 10}


def test_a_film_of_the_queue_shows_its_place_only_while_it_plays(desk):  # noqa: F811
    film, other = desk.films[:2]
    room = SimpleNamespace(queue=desk.films, transcripts=desk.reader, speech=object(), owner=SimpleNamespace(
        playback_display=lambda item: (12.5, 60.0) if item == film else None))
    for path, place in ((film, 12.5), (other, None)):
        answer = portal_transcript.apply(room, {"op": "cues", "film": queue_metadata.portal_queue_id(path), "_portal_host": True})
        assert answer["_answer"]()["position"] == place


def test_a_chosen_language_without_a_line_is_doubted_after_a_minute(desk, monkeypatch):  # noqa: F811
    film = desk.films[0]
    now = [100.0]
    monkeypatch.setattr(transcript_track, "time", SimpleNamespace(monotonic=lambda: now[0]))
    doubt = lambda: desk.reader.view(film)["doubt"]  # noqa: E731
    desk.reader.start(film, None, "cy")
    settle(lambda: desk.children)
    now[0] += 61
    assert doubt() is False  # nobody has said anything yet
    desk.children[0].say(done=30.0, heard=12.0)
    settle(doubt)
    now[0] -= 30
    assert doubt() is False  # give it its minute
    now[0] += 30
    say(desk.children[0], 40.0, "Bore da")
    settle(lambda: desk.reader.view(film)["total"] == 1)
    assert doubt() is False  # too early to call one line few
    desk.children[0].say(done=44.0, heard=40.0)
    settle(doubt)  # one line in 52 seconds of speech
    say(desk.children[0], 45.0, "Mae hyn yn llawer o eiriau. " * 8)
    settle(lambda: not doubt())
    assert desk.reader.start(film, None, "") == ""  # recognise it instead, while it is still being read
    settle(lambda: len(desk.children) == 2)
    assert desk.children[1].command[8:] == ["19", ""]
    now[0] += 61
    desk.children[1].say(done=30.0, heard=12.0)
    settle(lambda: transcript_track.find(film).heard)
    assert doubt() is False  # nobody chose this language


def test_a_finished_film_without_a_line_is_doubted_at_once(desk):  # noqa: F811
    film = desk.films[0]
    desk.reader.start(film, None, "cy")
    settle(lambda: desk.children)
    desk.children[0].say(done=9.0, heard=5.0)
    end(desk.children[0])
    settle(lambda: desk.reader.view(film)["state"] == "finished")
    assert desk.reader.view(film)["doubt"] is True


def test_only_a_known_language_is_accepted(room):
    for bad in ("klingon", "EN", "../x"):
        with pytest.raises(PortalRequestError) as refused:
            ask(room, "start", language=bad)
        assert refused.value.status == 400


def test_the_list_is_the_one_the_speech_model_knows():
    tokenizer = pytest.importorskip("faster_whisper.tokenizer")
    known = set(tokenizer._LANGUAGE_CODES) - {"yue"}  # only the largest models know Cantonese
    assert set(transcript_words.LANGUAGES) == known


def test_a_program_nobody_waits_for_takes_the_lowest_place_on_windows(monkeypatch):
    monkeypatch.setattr(subtitle_engine, "sys", SimpleNamespace(platform="win32"))
    assert subtitle_engine._priority(True) == {"creationflags": 0x40}
    assert subtitle_engine._priority(False) == {"creationflags": 0x4000}
    monkeypatch.setattr(subtitle_engine, "sys", SimpleNamespace(platform="linux"))
    assert subtitle_engine._priority(True) == {}


def test_a_language_is_the_one_most_lines_are_in():
    session = subtitle_asr.CueSession("x")
    session.cues = [subtitle_asr.Cue(n, n + 1, "a", language=code) for n, code in enumerate(["en", "de", "de"])]
    assert transcript_track.spoken(session) == "de" and transcript_track.spoken(subtitle_asr.CueSession("y")) == ""


_PEOPLE = r"""
const nodes={},made=[];
function node(tag){const n={tag,hidden:false,disabled:false,textContent:"",value:"",className:"",handlers:{},open:false,kids:[],style:{},attrs:{},
  append(...k){for(const x of k)if(x&&typeof x==="object")x.parent=n;n.kids.push(...k)},replaceChildren(...k){n.kids=k;for(const x of k)if(x&&typeof x==="object")x.parent=n},
  setAttribute(k,v){n.attrs[k]=v},removeAttribute(k){delete n.attrs[k]},focus(){global.focused=n},
  insertBefore(k){k.parent=n;n.kids.push(k)},replaceWith(k){n.parent.kids[n.parent.kids.indexOf(n)]=k;k.parent=n.parent},
  addEventListener(k,f){n.handlers[k]=f},dispatchEvent(e){n.sent=(n.sent||[]).concat([[e.type,n.value]])},
  click(){return n.handlers.click&&n.handlers.click()},remove(){},showModal(){n.open=true}};return n}
const get=id=>nodes[id]||(nodes[id]=node(id));
global.document={getElementById:get,createElement:tag=>{const n=node(tag);made.push(n);return n},hidden:false};
global.csrf="t";global.setInterval=()=>{};global.shortcutState={active:true};
let saved="";global.Blob=class{constructor(p){saved=p[0]}};
global.URL={createObjectURL:()=>"blob:x",revokeObjectURL(){}};global.setTimeout=()=>{};
const lines=[{start:1,end:3,text:"one"},{start:3.5,end:5,text:"a < b & c",speaker:0},{start:6,end:8,text:"three"}];
const log=[],posts=[];let position=4,have=2;
global.post=async(_,b)=>{
  posts.push(b);
  if(b.op==="correct"){log.push([b.line,b.text]);lines[b.line]={...lines[b.line],text:b.text};return {}}
  const same=b.token===4;
  return {state:"finished",token:4,from:same?b.since:0,total:have,cues:lines.slice(same?b.since:0,have).map(c=>({...c})),fixes:log.length,
    fixed:same?log.slice(b.fixes):[],can_control:true,cast_session:7,sound:0,sounds:[],begins:0,covered:9,position,asked:"",language:"de"};
};
const about={};  // what the next answers say besides
const answer=global.post;global.post=async(...a)=>({...await answer(...a),...about});
const shown=()=>{const out=[];const walk=n=>{if(n.className==="cue"&&!n.hidden)out.push(n);(n.kids||[]).forEach(k=>typeof k==="object"&&walk(k))};walk(get("transcriptList"));return out};
const text=row=>row.kids[1].kids.join("");
const settled=()=>new Promise(r=>setImmediate(()=>setImmediate(r)));
(async()=>{
  get("seek").hidden=false;
  eval(SCRIPT);await get("transcriptOpen").handlers.click();
  have=3;await get("transcriptOpen").handlers.click();  // the third line arrives by itself, later
  const out={spoken:get("transcriptSpoken").textContent,warned:!get("transcriptOneLanguage").hidden,lines:shown().map(text)};
  shown()[2].kids[0].click();out.jump=get("seek").sent;out.hint=!get("transcriptJump").hidden;
  get("transcriptVtt").click();out.vtt=saved;
  out.editable=shown()[0].kids.length;
  get("transcriptFix").click();out.editing=shown()[0].kids.length;
  const before=shown()[1];before.kids[2].click();const box=before.kids[1];
  out.field=box.kids[0].value;box.kids[0].value="gone wrong";
  box.kids[1].click();await settled();out.saved=posts.filter(p=>p.op==="correct")[0];out.after=shown().map(text);
  get("transcriptUndo").click();await settled();out.undone=shown().map(text);
  const gone=shown()[0];gone.kids[2].click();gone.kids[1].kids[0].value="";gone.kids[1].kids[1].click();await settled();out.removed=shown().map(text);
  get("transcriptUndo").click();await settled();out.back=shown().map(text);
  const last=shown()[2];last.kids[2].click();last.kids[1].kids[0].value="3";last.kids[1].kids[1].click();await settled();
  out.third=[posts.filter(p=>p.op==="correct").pop().line,...shown().map(text)];
  position=null;await get("transcriptOpen").handlers.click();out.jumpable=!shown()[0].kids[0].disabled;
  const told=get("seek").sent.length;shown()[0].kids[0].click();out.quiet=get("seek").sent.length===told;
  get("transcriptLanguage").value="cy";get("transcriptLanguage").handlers.change();out.again=!get("transcriptViewStart").hidden;
  await get("transcriptViewStart").handlers.click();out.start=posts.filter(p=>p.op==="start_full")[0];
  Object.assign(about,{asked:"cy",doubt:true,state:"running",whole:true,queued:true});posts.length=0;
  await scTranscript("film-1","A film");out.chosen=!get("transcriptOneLanguage").hidden;out.doubted=[get("transcriptViewStatus").textContent,!get("transcriptRecognise").hidden,!get("transcriptViewStart").hidden];
  Object.assign(about,{doubt:false,why:"This computer is busy.",slow:true});await scTranscript("film-1","A film");out.busy=get("transcriptViewStatus").textContent;
  about.slow=false;await scTranscript("film-1","A film");out.held=get("transcriptViewStatus").textContent;Object.assign(about,{doubt:true,why:""});await scTranscript("film-1","A film");
  await get("transcriptRecognise").handlers.click();out.instead=posts.filter(p=>p.op==="start_full")[0];
  const kept=()=>get("transcriptKept").textContent;
  Object.assign(about,{doubt:false,state:"ready",keeps:true,can_control:false});await scTranscript("film-1","A film");out.before=kept();out.guestForget=!get("transcriptForget").hidden;
  Object.assign(about,{state:"running",unkept:true,can_control:true,joined:75});await scTranscript("film-1","A film");out.unkept=kept();out.joined=get("transcriptBegins").textContent;
  global.confirm=()=>false;await get("transcriptForget").handlers.click();out.asks=!posts.some(p=>p.op==="forget");global.confirm=()=>true;await get("transcriptForget").handlers.click();out.forgets=posts.filter(p=>p.op==="forget")[0];
  about.can_control=false;await scTranscript("film-2","Another");out.guest=!get("transcriptRecognise").hidden;
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_jumps_corrects_undoes_and_saves():
    source = f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n{_PEOPLE}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout)
    three = ["one", "a < b & c", "three"]
    assert out["lines"] == three and out["spoken"] == "Language: German, recognised."
    assert out["jump"] == [["change", "6"]] and out["hint"] is True
    assert out["vtt"] == ("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\none\n\n"
                          "00:00:03.500 --> 00:00:05.000\n<v Speaker 1>a &lt; b &amp; c\n\n"
                          "00:00:06.000 --> 00:00:08.000\nthree\n\n")
    assert out["editable"] == 2 and out["editing"] == 3 and out["field"] == "a < b & c"
    assert out["saved"] == {"op": "correct", "token": 4, "line": 1, "text": "gone wrong"}
    assert out["after"] == ["one", "gone wrong", "three"] and out["undone"] == three
    assert out["removed"] == three[1:] and out["back"] == three
    assert out["third"] == [2, "one", "a < b & c", "3"]
    assert out["jumpable"] is False and out["quiet"] is True  # nothing of this film is playing
    assert out["doubted"] == ["People speak here, but hardly anything is clear in Welsh. Perhaps it is another language.", True, False]
    assert out["instead"] == {"op": "start_full", "language": "", "film": "film-1"} and out["guest"] is False
    assert out["warned"] is True and out["chosen"] is False
    assert (out["busy"], out["held"]) == ("This computer is busy.", "Paused. This computer is busy.")
    assert out["before"] == "Kept on this computer until the host deletes it." and out["guestForget"] is False
    assert out["unkept"].startswith("This transcript could not be written") and "restarted at 00:01:15 of this film" in out["joined"]
    assert out["asks"] is True and out["forgets"] == {"op": "forget", "film": "film-1"}
    assert out["again"] is True and out["start"]["language"] == "cy"
