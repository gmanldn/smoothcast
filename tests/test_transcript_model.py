"""The larger speech model: the host's choice, fetched by a press of its own, and what it changes (#8530)."""
from __future__ import annotations

import hashlib
import json
import math
import queue
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

import portal_speech_model
import portal_transcript
import portal_transcript_view
import settings_catalog
import speech_models
import subtitle_engine
import subtitle_transcribe
import transcript_kept
import transcript_track
from test_ring1_transcript_tv import settle
from test_transcript_queue import desk, end, say, state  # noqa: F401 - a fixture

SMALL = speech_models.LARGER["small"]


@pytest.fixture
def engine(tmp_path):
    """An installed engine whose install steps are small real processes, ended by the ``gate`` file."""
    folder, gate = tmp_path / "model", tmp_path / "gate"
    folder.mkdir()
    (folder / "ready").touch()
    built = subtitle_engine.SpeechEngine(present=lambda: True, folder=lambda: folder, free_bytes=lambda: 10**10,
                                         wanted=lambda: built.chosen)
    built.chosen, built.model, built.gate, built.steps, built.fails = "small", folder, gate, [], False
    tracked = built._run

    def run(command, **kwargs):
        built.steps.append(command[2:])
        wait = ("import pathlib,sys,time\nwhile not pathlib.Path(sys.argv[1]).exists(): time.sleep(0.01)\n"
                "sys.exit(int(sys.argv[2]))")
        tracked([sys.executable, "-c", wait, str(gate), str(int(built.fails))], **kwargs)

    built._run = run
    yield built
    gate.touch()
    built.close()


def room(engine):
    return SimpleNamespace(_larger_model=lambda: engine.chosen, speech=engine)


def ask(engine, op):
    return portal_transcript.apply(room(engine), {"op": op, "_portal_host": True})


def test_nothing_is_fetched_before_the_press_and_films_can_be_read_meanwhile(engine):
    told = ask(engine, "model")
    assert (told["name"], told["here"], told["fetching"], told["megabytes"]) == ("Whisper small", False, None, 486)
    assert "huggingface.co/Systran/faster-whisper-small" in told["about"] and "MIT" in told["about"]
    assert "nobody speaks" not in told["about"]
    assert "can write a line where nobody speaks. It comes from" in portal_speech_model.answer(
        SimpleNamespace(_larger_model=lambda: "turbo"), engine, "model")["about"]
    assert engine.steps == [] and engine.larger() == ""
    (engine.model / "small").mkdir()
    with (engine.model / "small" / "model.bin").open("wb") as file:
        file.truncate(40 * 10**6)
    ask(engine, "model_get")
    settle(lambda: ask(engine, "model")["fetching"] == {"step": "models", "done": 40, "total": 486})
    assert engine.available() == "ready" and engine.larger() == ""
    assert engine.install_larger("small") is False  # one at a time
    engine.gate.touch()
    settle(lambda: ask(engine, "model")["here"])
    settle(lambda: ask(engine, "model")["fetching"] is None)
    folder = str(engine.model)
    assert engine.steps == [["--download", folder, "small"], ["--check", str(engine.model / "small")]]
    assert engine.larger() == "small" and engine.ready()


@pytest.mark.parametrize("fails", [True, False])
def test_a_download_that_fails_or_is_cancelled_leaves_the_engine_as_it_was(engine, fails):
    engine.fails = fails
    ask(engine, "model_get")
    settle(lambda: engine.steps)
    engine.gate.touch() if fails else engine.cancel_install()
    settle(lambda: ask(engine, "model")["fetching"] is None)
    told = ask(engine, "model")
    assert told["here"] is False and bool(told["error"]) is fails and engine.ready() and engine.larger() == ""


def test_it_says_when_the_disk_or_the_engine_is_missing(engine):
    engine._free_disk = lambda: 10**8
    assert "not enough free disk space: this needs 1011 MB" in ask(engine, "model_get")["error"]
    assert engine.steps == []
    (engine.model / "ready").unlink()
    assert ask(engine, "model")["engine"] is False and engine.install_larger("small") is False


def test_every_file_is_pinned_to_a_revision_and_a_checksum(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr("model_files.fetch", lambda folder, files: asked.extend([(folder, *file) for file in files]))
    monkeypatch.setattr(subtitle_transcribe, "keep_cache_beside", lambda _folder: None)
    assert subtitle_transcribe.main(["--download", str(tmp_path), "small"]) == 0
    assert {row[0] for row in asked} == {tmp_path} and {row[3] for row in asked} == {"config.json", "tokenizer.json", "vocabulary.txt", "model.bin"}
    assert all(len(row[2]) == 40 and len(row[4]) == 64 and row[5] == "small" for row in asked)


def test_what_karaoke_has_of_the_same_model_is_not_fetched_again(tmp_path, monkeypatch):
    import karaoke_child
    theirs = {file.name: file.sha256 for file in karaoke_child.FILES if file.folder == karaoke_child.SPEECH}
    assert theirs == {file.name: file.sha256 for file in speech_models.LARGER["turbo"].files}
    data, models = b"weights", tmp_path / "speech-model-tiny"
    speech = tmp_path / "karaoke-models" / "speech"
    speech.mkdir(parents=True)
    (speech / "model.bin").write_bytes(data)
    pin = speech_models.Pinned("somewhere", "0" * 40, "model.bin", hashlib.sha256(data).hexdigest(), "turbo")
    monkeypatch.setitem(speech_models.LARGER, "turbo", speech_models.LARGER["turbo"]._replace(files=(pin,)))
    monkeypatch.setattr("model_files._one", lambda *_a: pytest.fail("downloaded"))
    speech_models.fetch_larger(models, "turbo")
    assert (models / "turbo" / "model.bin").samefile(speech / "model.bin")


def test_every_model_the_setting_offers_has_files_and_a_size(monkeypatch):
    offered = {value for _label, value in settings_catalog.HOST_CONTROLS["speech_model"]["choices"]} - {speech_models.STANDARD}
    assert offered == set(speech_models.LARGER) and len(offered) == 2
    for name, larger in speech_models.LARGER.items():
        assert larger.model.licence == "MIT" and larger.needs > larger.model.size > 10**8 and 0.35 < larger.surest < 0.6
        assert {file.folder for file in larger.files} == {name} and "model.bin" in {file.name for file in larger.files}


def test_short_memory_is_told_before_anything_starts(engine, tmp_path):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"film")
    (engine.model / "small").mkdir()
    (engine.model / "small" / "ready").touch()
    engine._free = lambda: 1_200_000_000
    assert engine.start(str(film), 0.0, 60.0, "ffmpeg") == (
        "The more accurate speech model needs 1.7 GB of free memory and this computer has 1.2 GB. "
        "Close other programs, or choose the standard model in Settings.")
    engine.chosen = ""
    assert engine.short_of_memory() == ""


def child_reads(tmp_path, monkeypatch, capsys, first, *more, confidence=(0.45, 0.55)):
    """What the child loads and prints for two lines the model is this sure of."""
    loaded = []

    class Model:
        def __init__(self, folder, **_how):
            loaded.append(str(folder))

        def transcribe(self, _samples, **_how):
            lines = [SimpleNamespace(start=n * 2.0, end=n * 2.0 + 1.5, text=f"line {n}", avg_logprob=math.log(sure),
                                     no_speech_prob=0.0, words=None) for n, sure in enumerate(confidence)]
            return iter(lines), SimpleNamespace(language="fr", language_probability=0.9)

    parts = iter([True, False])
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=Model))
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda *_a, **_kw: next(parts))
    monkeypatch.setattr(subtitle_transcribe, "load", lambda _path: bytes(5 * 16000))
    monkeypatch.setattr(subtitle_transcribe, "keep_cache_beside", lambda _folder: None)
    monkeypatch.setattr(subtitle_transcribe, "_read_positions", lambda positions: positions.put(float("inf")))
    monkeypatch.setattr(subtitle_transcribe.speaker_voices, "open_voices", lambda _folder: None)
    monkeypatch.setattr(subtitle_transcribe.os, "nice", lambda _by: 0, raising=False)  # Windows has none
    assert subtitle_transcribe.main([first, str(tmp_path), "film", "0", "ffmpeg", "0", *more]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return loaded, [row["cue"]["text"] for row in rows if "cue" in row], [row["model"] for row in rows if "model" in row]


def test_the_larger_model_is_loaded_named_and_its_unsure_lines_are_left_out(tmp_path, monkeypatch, capsys):
    assert child_reads(tmp_path, monkeypatch, capsys, "--run=small") == ([str(tmp_path / "small")], ["line 1"], ["small"])
    assert child_reads(tmp_path, monkeypatch, capsys, "--run") == ([str(tmp_path)], ["line 0", "line 1"], [])


@pytest.mark.parametrize("nice, other", [("10", "base"), ("19", None)])
def test_only_a_film_somebody_waits_for_falls_back_to_a_quicker_model(tmp_path, monkeypatch, nice, other):
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "ready").touch()
    given = {}

    def run(_model, _source, _start, _ffmpeg, _positions, _voices, smaller, *_rest, **how):
        given.update(how, smaller=smaller and smaller())

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=lambda folder, **_how: str(folder)))
    monkeypatch.setattr(subtitle_transcribe, "run", run)
    monkeypatch.setattr(subtitle_transcribe, "keep_cache_beside", lambda _folder: None)
    monkeypatch.setattr(subtitle_transcribe, "_read_positions", lambda _positions: None)
    monkeypatch.setattr(subtitle_transcribe.speaker_voices, "open_voices", lambda _folder: None)
    monkeypatch.setattr(subtitle_transcribe.os, "nice", lambda _by: 0, raising=False)  # Windows has none
    assert subtitle_transcribe.main(["--run=small", str(tmp_path), "film", "0", "ffmpeg", "0", nice, ""]) == 0
    assert given == {"surest": 0.5, "smaller": other and str(tmp_path / other)}


def test_a_film_that_fell_back_keeps_the_quicker_models_lines_and_says_so(monkeypatch, capsys):
    clock = [0.0]

    def model(name, seconds):
        def transcribe(_samples, **_how):
            clock[0] += seconds
            line = SimpleNamespace(start=0.0, end=1.0, text=name, avg_logprob=math.log(0.4), no_speech_prob=0.0, words=None)
            return iter([line]), SimpleNamespace(language="fr", language_probability=0.9)
        return SimpleNamespace(transcribe=transcribe)

    parts = iter([True] * 5 + [False])
    monkeypatch.setattr(subtitle_transcribe.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda *_a, **_kw: next(parts))
    monkeypatch.setattr(subtitle_transcribe, "load", lambda _path: bytes(20 * 16000))
    monkeypatch.setattr(subtitle_transcribe, "silence_cut", lambda samples, _window: len(samples))
    positions = queue.Queue()
    positions.put(float("inf"))
    subtitle_transcribe.run(model("slow", 60.0), "film", 0.0, "ffmpeg", positions, smaller=lambda: model("quick", 1.0), surest=0.5)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["model"] for row in rows if "model" in row] == [""]
    assert {row["cue"]["text"] for row in rows if "cue" in row} == {"quick"}


def test_a_finished_text_stays_until_somebody_asks_for_it_again(desk, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(transcript_kept, "folder", lambda: tmp_path / "kept")
    film, chosen, engine = desk.films[0], [""], desk.reader._engine
    engine._wanted = lambda: chosen[0]
    desk.reader.start(film)
    settle(lambda: desk.children)
    say(desk.children[0], 1, "standard")
    end(desk.children[0])
    settle(lambda: state(desk, film) == "finished")
    (engine._folder() / "small").mkdir()
    (engine._folder() / "small" / "ready").touch()
    chosen[0] = "small"
    view = desk.reader.view(film)
    assert (view["model"], view["better"]) == ("", "small")
    assert desk.reader.start(film) == "" and len(desk.children) == 1  # the choice alone reads nothing again
    enough, desk.free = desk.free, 1_200_000_000
    refused = desk.reader.start(film, again=True)
    assert "needs 1.7 GB of free memory and this computer has 1.2 GB" in refused
    assert [cue["text"] for cue in desk.reader.view(film)["cues"]] == ["standard"]  # not gone for a text that cannot begin
    desk.free = enough
    assert desk.reader.start(film, again=True) == ""
    settle(lambda: len(desk.children) == 2)
    assert desk.children[0].command[2] == "--run" and desk.children[1].command[2] == "--run=small"
    desk.children[1].say(model="small")
    say(desk.children[1], 1, "better")
    end(desk.children[1])
    settle(lambda: state(desk, film) == "finished")
    view = desk.reader.view(film)
    assert view["model"] == "small" and [cue["text"] for cue in view["cues"]] == ["better"]
    text = transcript_track.find(film)
    keeper = transcript_kept.Kept(lambda: True)
    assert keeper.save(text) and [back.model for back in keeper.load(film)] == ["small"]


def test_the_press_to_read_again_reaches_the_room():
    sent, answers = [], []
    server = SimpleNamespace(session_participant=lambda _token: "host", _session_key=lambda token: token,
                             session_key_has_capability=lambda _key, _what: True,
                             dispatch=lambda what, payload: sent.append((what, payload)) or {"state": "ready"})
    handler = SimpleNamespace(server=server, _cookie_token=lambda: "key", _send=lambda *a: answers.append(a), _error=lambda *a: answers.append(a))
    portal_transcript.respond(handler, {"op": "start_full", "film": "f", "again": True, "sound": 1})
    portal_transcript.respond(handler, {"op": "start_full", "film": "f", "again": "yes"})
    assert [(what, payload.get("again"), payload["film"]) for what, payload in sent] == [("transcript", True, "f"), ("transcript", None, "f")]
    assert answers == [(200, {"ok": True, "state": "ready"})] * 2


_PAGE = r"""
const nodes={},on={},out={posts:[]};let seen=null,next=null,told={name:"Whisper small",here:false,engine:true,fetching:null,error:"",megabytes:486,about:"Licence: MIT.",why:"No engine."};
const node=id=>nodes[id]??={id,textContent:"",hidden:false,handlers:{},addEventListener(t,f){this.handlers[t]=f},closest:()=>({after(box){out.beside=box.id}})};
global.document={getElementById:node,addEventListener:(type,run)=>{on[type]=run}};global.csrf="x";global.clearTimeout=()=>{};global.setTimeout=run=>{next=run};
global.IntersectionObserver=class{constructor(run){seen=run}observe(){}};
global.post=async(_path,body)=>{out.posts.push(body.op);if(body.op==="model_get")told.fetching={done:3,total:486};if(body.op==="install_cancel")told.fetching=null;return {...told}};
const rest=()=>new Promise(done=>setImmediate(done)),now=()=>[nodes.speechModelStatus.textContent,nodes.speechModelGet.hidden?"":nodes.speechModelGet.textContent];
eval(SCRIPT);
(async()=>{
  seen([{isIntersecting:true}]);await rest();out.missing=now();
  await nodes.speechModelGet.handlers.click();await rest();out.fetching=now();
  await nodes.speechModelGet.handlers.click();await rest();out.cancelled=now();
  told.here=true;on.change({target:{id:"hostSetting-speech_model"}});next();await rest();out.here=now();
  told.name="";on.change({target:{id:"hostSetting-speech_model"}});next();await rest();out.standard=now();
  Object.assign(told,{name:"Whisper small",here:false,engine:false});seen([{isIntersecting:true}]);await rest();out.bare=now();
  console.log(JSON.stringify(out));
})();"""


def node(source: str) -> dict:
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_settings_name_size_and_licence_before_the_press():
    script = portal_speech_model.panel_html().split('<script type="text/javascript">')[1].split("</script>")[0]
    out = node(f"const SCRIPT={json.dumps(script)};{_PAGE}")
    absent = "Not on this computer yet, so the standard model is used. "
    assert out["beside"] == "speechModel"
    assert out["missing"] == [absent + "Licence: MIT.", "Download Whisper small (486 MB)"] == out["cancelled"]
    assert out["fetching"] == ["Downloading: 3 of 486 MB.", "Cancel the download"]
    assert out["posts"][:4] == ["model", "model_get", "install_cancel", "model"]
    assert out["here"] == ["Whisper small is on this computer.", ""] and out["standard"] == ["", ""]
    assert out["bare"] == [absent + "No engine.", ""]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_transcript_proposes_the_larger_model_and_offers_to_read_again():
    from test_transcript_people import _PEOPLE
    steps = r"""
  Object.assign(about,{better:""});await scTranscript("film-1","A film");const see=()=>[get("transcriptAdvice").textContent,!get("transcriptBetter").hidden];
  const out={german:see()};
  about.language="en";await scTranscript("film-1","A film");out.english=see();
  Object.assign(about,{language:"de",better:"small",model:""});await scTranscript("film-1","A film");out.chosen=see();out.offer=get("transcriptBetter").textContent;
  global.confirm=()=>false;await get("transcriptBetter").handlers.click();out.asks=!posts.some(p=>p.op==="start_full");
  global.confirm=()=>true;await get("transcriptBetter").handlers.click();out.again=posts.filter(p=>p.op==="start_full")[0];
  about.model="small";await scTranscript("film-1","A film");out.done=[...see(),get("transcriptSpoken").textContent];
  Object.assign(about,{model:"",better:"",can_control:false});await scTranscript("film-1","A film");out.guest=see();
  console.log(JSON.stringify(out));
})();
"""
    first, rest = _PEOPLE.split("  const out={", 1)
    assert rest
    out = node(f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n{first}{steps}")
    assert out["german"] == ["The more accurate speech models make fewer mistakes in German. You can choose one in Settings, under Sound and subtitles.", False]
    assert out["english"] == ["", False] and out["chosen"] == ["", True] and out["guest"] == ["", False]
    assert out["asks"] is True and out["offer"] == "Transcribe again with the more accurate model" and out["again"] == {"op": "start_full", "again": True, "sound": 0, "film": "film-1"}
    assert out["done"] == ["", False, "Language: German, recognised. Read with the more accurate speech model."]
