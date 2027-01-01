"""The transcript reads the soundtrack people hear, says when it holds no speech, and never loses what it read (#8530)."""
from __future__ import annotations

import json
import queue
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import portal_transcript
import portal_transcript_view
import speech_models
import streamer
import subtitle_transcribe
from portal_errors import PortalRequestError
from test_ring1_transcript_tv import Child, Room, settle

FFMPEG = shutil.which("ffmpeg")


@pytest.fixture
def room(tmp_path, monkeypatch):
    """A film with a French soundtrack first and an English one, marked as default, after it."""
    built = Room(tmp_path, monkeypatch)
    streams = [streamer.AudioTrack(0, "aac", 2, "fra"), streamer.AudioTrack(1, "aac", 2, "eng", default=True)]
    built.port.preview_media = lambda media: SimpleNamespace(audio_streams=streams, path=media)
    built.commands = []

    def popen(command, **_kw):
        built.commands.append(command)
        built.child = Child()
        return built.child

    built.speech._popen = popen
    yield built
    built.speech.stop()


def ask(room, op, **more):
    return portal_transcript.apply(room, {"op": op, "_portal_auth_key": "host", "_portal_host": True, **more})


def start(room, **more):
    return ask(room, "start_full", cast_session=room.owner.cast_session, **more)


def finish(room, **more):
    room.child.say(finished=True, **more)
    room.child.rows.put(None)
    settle(lambda: ask(room, "cues")["state"] == "finished")


def test_the_soundtrack_on_the_tv_is_the_one_read(room):
    before = ask(room, "cues")
    assert before["sound"] == 1 and [row["index"] for row in before["sounds"]] == [0, 1]
    start(room)
    assert room.commands[0][-1] == "1"


def test_a_silent_soundtrack_is_named_as_such_and_another_can_be_read(room):
    start(room, sound=0)
    assert room.commands[0][-1] == "0"
    finish(room, silent=True)
    found = ask(room, "cues")
    assert found["ending"] == "This soundtrack is silent. Choose another soundtrack to read that one instead."
    assert "ENG" in found["sounds"][1]["label"]
    start(room, sound=1)
    assert room.commands[1][-1] == "1" and ask(room, "cues")["state"] == "running"


def test_no_speech_is_its_own_ending(room):
    start(room)
    finish(room)
    assert ask(room, "cues")["ending"].startswith("No speech was found in this soundtrack.")


def test_a_soundtrack_the_film_does_not_have_is_refused(room):
    with pytest.raises(PortalRequestError) as refused:
        start(room, sound=7)
    assert refused.value.status == 409 and not room.commands


@pytest.mark.parametrize("op", ["start", "start_full"])
def test_starting_again_never_throws_a_finished_transcript_away(room, op):
    start(room)
    room.child.say(cue={"start": 1.0, "end": 2.0, "text": "kept"})
    finish(room)
    token = ask(room, "cues")["token"]
    ask(room, op, cast_session=room.owner.cast_session)
    after = ask(room, "cues")
    assert after["token"] == token and [cue["text"] for cue in after["cues"]] == ["kept"]
    assert after["ending"] == "" and len(room.commands) == 1


@pytest.mark.parametrize("how", [{"again": True}, {"language": "de"}])
def test_a_text_is_not_given_up_for_one_that_cannot_begin(room, how):
    start(room)
    room.child.say(cue={"start": 1.0, "end": 2.0, "text": "kept"})
    finish(room)
    enough, room.speech._free = room.speech._free, lambda: 10**6
    with pytest.raises(PortalRequestError, match="Not enough free memory"):
        start(room, **how)
    assert [cue["text"] for cue in ask(room, "cues")["cues"]] == ["kept"] and len(room.commands) == 1
    room.speech._free = enough
    start(room, **how)
    settle(lambda: len(room.commands) == 2)
    assert ask(room, "cues")["cues"] == []


def test_the_route_passes_the_chosen_soundtrack_on():
    sent = []
    server = SimpleNamespace(session_participant=lambda _t: "p", _session_key=lambda _t: "key",
                             session_key_has_capability=lambda _k, _c: True,
                             dispatch=lambda _n, payload: sent.append(payload) or {})
    handler = SimpleNamespace(server=server, _cookie_token=lambda: "t", _error=pytest.fail, _send=lambda *a: None)
    portal_transcript.respond(handler, {"op": "start_full", "cast_session": 3, "sound": 1})
    portal_transcript.respond(handler, {"op": "start_full", "cast_session": 3, "sound": True})
    assert [body.get("sound") for body in sent] == [1, None]


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg is not installed")
def test_the_asked_soundtrack_is_the_one_taken_out_of_the_film(tmp_path):
    film, wav = tmp_path / "two.mkv", tmp_path / "chunk.wav"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-f", "lavfi", "-i",
                    "sine=500:r=16000", "-t", "2", "-map", "0", "-map", "1", "-c:a", "pcm_s16le", str(film)],
                   check=True, timeout=60)
    loud = []
    for sound in (0, 1):
        assert subtitle_transcribe.extract(FFMPEG, str(film), 0.0, str(wav), 1.0, sound)
        loud.append(any(wav.read_bytes()[100:]))
    assert loud == [False, True]


class Samples(list):
    """Stands in for the engine's array, so that this runs without numpy."""

    def __abs__(self):
        return Samples(abs(x) for x in self)

    def max(self):
        return max(self)


@pytest.mark.parametrize(("level", "ending"), [(0.0, {"finished": True, "silent": True}), (0.2, {"finished": True})])
def test_the_child_tells_silence_from_sound_without_speech(monkeypatch, capsys, level, ending):
    chunks = iter([True, False])
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda *a: next(chunks))
    monkeypatch.setattr(subtitle_transcribe, "load", lambda _path: Samples([level] * 1600))
    model = SimpleNamespace(transcribe=lambda _audio, **_kw: (
        [], SimpleNamespace(language="en", language_probability=0.1)))
    subtitle_transcribe.run(model, "film", 0.0, "ffmpeg", queue.Queue())
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == ending


def test_the_page_names_every_download_before_the_press():
    for page in (portal_transcript.panel_html(), portal_transcript_view.DIALOG):
        for model in speech_models.MODELS:
            assert model.name in page and model.licence_url in page and model.source in page
            assert speech_models.megabytes(model.size) in page
        assert "WeSpeaker project" in page and "used unchanged" in page and "__SC_" not in page
        assert f"about {speech_models.total_mb()} MB" in page
    assert "few hundred MB" not in portal_transcript.panel_html() + portal_transcript_view.DIALOG


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_list_is_open_when_an_install_is_offered():
    page = _PAGE.replace('state:"finished"', 'state:"missing"').split("  const out={status")[0]
    source = f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n{page}" + """
  const about=get("transcriptViewAbout");
  console.log(JSON.stringify([!about.hidden,about.open,!get("transcriptViewInstall").hidden]))})();"""
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(done.stdout) == [True, True, True]


_PAGE = r"""
const nodes={};
function node(tag){const n={tag,hidden:false,textContent:"",value:"",handlers:{},open:false,kids:[],
  append(...k){n.kids.push(...k)},replaceChildren(...k){n.kids=k},setAttribute(){},removeAttribute(){},insertBefore(){},
  addEventListener(k,f){n.handlers[k]=f},showModal(){n.open=true}};return n}
const get=id=>nodes[id]||(nodes[id]=node());
global.document={getElementById:get,createElement:node,hidden:false};
global.csrf="t";global.setInterval=()=>{};global.shortcutState={active:true};
const posts=[],reply={state:"finished",ending:"This soundtrack is silent.",token:4,from:0,total:0,cues:[],can_control:true,
  cast_session:7,sound:0,sounds:[{index:0,label:"FRA"},{index:1,label:"ENG"}],begins:0,covered:9};
global.post=async(_,body)=>{posts.push(body);return reply};
(async()=>{
  eval(SCRIPT);await get("transcriptOpen").handlers.click();
  const out={status:get("transcriptViewStatus").textContent,row:!get("transcriptSoundRow").hidden,
    names:get("transcriptSound").kids.map(o=>o.textContent),before:!get("transcriptViewStart").hidden};
  get("transcriptSound").value="1";get("transcriptSound").handlers.change();
  out.after=!get("transcriptViewStart").hidden;
  await get("transcriptViewStart").handlers.click();
  out.sent=posts.filter(p=>p.op!=="cues");console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_offers_the_other_soundtracks_by_name():
    source = f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n{_PAGE}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(done.stdout) == {
        "status": "This soundtrack is silent.", "row": True, "names": ["FRA", "ENG"], "before": False, "after": True,
        "sent": [{"op": "start_full", "cast_session": 7, "sound": 1}]}
