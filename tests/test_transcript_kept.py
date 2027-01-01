"""Transcripts kept on disk when the host wants that, and reading on after a restart (#8530)."""
from __future__ import annotations

import errno
import json
import math
import os
import shutil
import subprocess
from pathlib import Path
import queue
import stat
from types import SimpleNamespace

import pytest

import portal_host_ops
import portal_mix_project_ui
import portal_transcript
import portal_transcript_kept
import queue_metadata
import store
import subtitle_transcribe
import transcript_kept
import transcript_queue
import transcript_track
from portal_errors import PortalRequestError
from test_ring1_transcript_tv import settle
from test_transcript_queue import desk, end, say  # noqa: F401 - a fixture


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "data" / "transcripts"
    monkeypatch.setattr(transcript_kept, "folder", lambda: folder)
    monkeypatch.setattr(transcript_kept, "EVERY", 0.0)
    return folder


@pytest.fixture
def room(desk, home, tmp_path):  # noqa: F811
    """The desk with the setting on, a saved queue, and a way to start again after a kill."""
    desk.on, desk.uploads, desk.waiting = True, tmp_path / "uploads", tmp_path / "room-transcripts.json"
    desk.uploads.mkdir()
    made = [desk.reader]

    def again():
        """A new run: nothing in memory, the files as they are."""
        old = desk.reader
        old._scope.cancel()
        old._engine.stop()
        settle(lambda: not old._working and not old.kept._working)  # a killed run writes nothing more
        transcript_track._texts.clear()
        desk.children.clear()
        desk.reader = transcript_queue.Reader(old._first, old._ffmpeg, engine=old._engine, probe=old._probe, converting=old._converting,
                                              kept=transcript_kept.Kept(lambda: desk.on, lambda: desk.uploads), waiting=desk.waiting)
        made.append(desk.reader)

    desk.again = again
    again()
    yield desk
    for reader in made:
        reader._scope.cancel()
    settle(lambda: not any(reader.kept._working for reader in made))  # or it writes into the next test's folder


def texts(home):
    rows = []
    for path in sorted(home.glob("*.json")):
        try:
            rows.append(json.loads(path.read_bytes()))
        except FileNotFoundError:  # deleted since it was listed
            continue
    return rows


def read(desk, film, *lines):  # noqa: F811
    count = len(desk.children)
    assert desk.reader.start(film) == ""
    settle(lambda: len(desk.children) > count)
    for n, line in enumerate(lines):
        say(desk.children[-1], n * 3, line)
    end(desk.children[-1])
    settle(lambda: desk.reader.view(film)["state"] == "finished")


def shown(desk, film):  # noqa: F811
    return [cue["text"] for cue in desk.reader.view(film)["cues"]]


def test_with_the_setting_off_no_word_reaches_the_disk(room, home, tmp_path):
    room.on = False
    film = room.films[0]
    room.reader.keep(room.films)
    read(room, film, "a word nobody else may find")
    room.reader.keep(room.films)
    assert shown(room, film) == ["a word nobody else may find"] and not home.exists()
    assert not [path for path in tmp_path.rglob("*") if path.is_file() and b"nobody else" in path.read_bytes()]


def test_a_kept_transcript_is_there_after_a_restart_with_its_corrections(room, home):
    film = room.films[0]
    room.reader.keep(room.films)
    read(room, film, "one", "tow", "three")
    transcript_track.correct(transcript_track.find(film).session, 1, "two")
    settle(lambda: room.reader.keep(room.films) or [cue["text"] for row in texts(home) for cue in row["cues"]] == ["one", "two", "three"])
    room.again()
    room.reader.restore(room.films)
    room.reader.keep(room.films)
    settle(lambda: shown(room, film) == ["one", "two", "three"])
    view = room.reader.view(film)
    assert (view["state"], view["keeps"], view["unkept"], view["joined"]) == ("finished", True, False, 0.0) and not room.children


def test_it_comes_back_with_its_film_and_not_with_a_changed_one(room, home):
    film = room.films[0]
    room.reader.keep(room.films)
    read(room, film, "one")
    settle(lambda: texts(home) and texts(home)[0]["finished"])
    room.reader.keep(room.films[1:])
    assert transcript_track.find(film) is None
    settle(lambda: room.reader.keep(room.films) or shown(room, film) == ["one"])  # asked again while a save ends, as the room does
    room.reader.keep(room.films[1:])
    Path(film).write_bytes(b"another film")
    settle(lambda: room.reader.keep(room.films) or texts(home) == [])
    assert shown(room, film) == []


def test_nobody_can_tell_the_film_from_the_folder(room, home):
    film = room.films[0]
    room.reader.keep(room.films)
    read(room, film, "one")
    settle(lambda: texts(home))
    names = [path.name for path in home.iterdir()]
    assert not any(queue_metadata.portal_queue_id(film) in name for name in names)
    assert all(film not in path.read_text("latin-1") and Path(film).name not in path.read_text("latin-1") for path in home.iterdir())
    if os.name == "posix":
        assert {stat.S_IMODE(path.stat().st_mode) for path in home.iterdir()} == {0o600} and stat.S_IMODE(home.stat().st_mode) == 0o700
    first = transcript_kept.Kept(lambda: True)._name(film)
    room.reader.kept.purge()
    home.mkdir(parents=True)
    assert transcript_kept.Kept(lambda: True)._name(film) != first  # another key, another name


def test_reading_goes_on_where_it_was_after_a_restart(room, home):
    film = room.films[0]
    room.reader.keep(room.films)
    room.reader.start(film)
    settle(lambda: room.children)
    room.children[0].say(cue={"start": 1.0, "end": 3.0, "text": "before", "language": "en", "speaker": 1}, done=20.0, heard=9.0)
    settle(lambda: texts(home) and texts(home)[0]["reached"] == 20.0)
    room.children[0].say(cue={"start": 21.0, "end": 23.0, "text": "not yet finished with", "language": "en"})
    settle(lambda: len(texts(home)[0]["cues"]) == 2)
    room.again()
    room.reader.restore(room.films)
    room.reader.keep(room.films)
    settle(lambda: room.children)
    command = room.children[0].command
    assert command[5] == "20.000" and command[8:] == ["19", "en", "joined"]
    room.children[0].say(cue={"start": 22.0, "end": 24.0, "text": "after", "language": "en", "speaker": 0}, done=40.0)
    settle(lambda: shown(room, film) == ["before", "after"])
    view = room.reader.view(film)
    assert [cue["speaker"] for cue in view["cues"]] == [1, 2] and view["joined"] == 20.0 and view["asked"] == ""
    end(room.children[0])
    settle(lambda: texts(home)[0]["finished"] and not room.waiting.exists())
    assert texts(home)[0]["joined"] == 20.0


def test_a_language_somebody_chose_is_still_theirs_after_a_restart(room, home):
    film = room.films[0]
    room.reader.keep(room.films)
    room.reader.start(film, None, "cy")
    settle(lambda: room.children)
    room.children[0].say(cue={"start": 1.0, "end": 3.0, "text": "before", "language": "cy"}, done=20.0, heard=9.0)
    settle(lambda: texts(home) and texts(home)[0]["reached"] == 20.0)
    room.again()
    room.reader.restore(room.films)
    room.reader.keep(room.films)
    settle(lambda: room.children)
    assert room.children[0].command[8:] == ["19", "cy", "chosen"]


def test_with_the_setting_off_it_starts_again_from_the_beginning(room, home):
    room.on = False
    a, b, c = room.films
    for film in room.films:
        room.reader.start(film, None, "de" if film == b else None)
    settle(lambda: room.children)
    say(room.children[0], 1.0, "secret words")
    noted = room.waiting.read_text()
    assert json.loads(noted) == [[queue_metadata.portal_queue_id(a), 0, ""], [queue_metadata.portal_queue_id(b), 1, "de"],
                                 [queue_metadata.portal_queue_id(c), 0, ""]]
    room.again()
    room.reader.restore([a, b])  # c has left the queue meanwhile
    settle(lambda: room.children)
    assert room.children[0].command[5] == "0.000" and "joined" not in room.children[0].command
    assert [job.film for job in room.reader._jobs] == [a, b] and room.reader._jobs[1].asked == "de" and len(json.loads(room.waiting.read_text())) == 2
    room.reader.keep([b])
    assert len(json.loads(room.waiting.read_text())) == 1
    room.reader.cancel(b)
    assert not room.waiting.exists() and not home.exists()


def test_a_room_that_saves_no_queue_notes_nothing(desk, tmp_path):  # noqa: F811
    desk.reader.start(desk.films[0])
    settle(lambda: desk.children)
    assert not list(tmp_path.glob("*.json"))


def test_what_was_cancelled_does_not_stay_on_the_disk(room, home):
    film = room.films[0]
    room.reader.keep(room.films)
    room.reader.start(film)
    settle(lambda: room.children)
    say(room.children[0], 1.0, "half")
    settle(lambda: texts(home))
    room.reader.cancel(film)
    settle(lambda: texts(home) == [])
    assert room.reader.view(film)["total"] == 0 and not room.waiting.exists()


def test_a_full_disk_does_not_stop_the_reading_and_the_page_is_told(room, home, monkeypatch):
    film, write, tries = room.films[0], store.replace_bytes, []

    def full(path, payload, **more):
        if Path(path).suffix == ".json" and Path(path).parent == home:
            tries.append(path)
            raise OSError(errno.ENOSPC, "No space left on device")
        write(path, payload, **more)

    monkeypatch.setattr(store, "replace_bytes", full)
    room.reader.keep(room.films)
    read(room, film, "one", "two")
    settle(lambda: room.reader.keep(room.films) or room.reader.view(film)["unkept"])
    assert shown(room, film) == ["one", "two"] and texts(home) == []
    monkeypatch.setattr(transcript_kept, "EVERY", 600.0)
    settle(lambda: not room.reader.kept._working)
    before = len(tries)
    for _ in range(20):
        room.reader.keep(room.films)
        settle(lambda: not room.reader.kept._working)
    assert len(tries) == before  # not with every look
    monkeypatch.setattr(transcript_kept, "EVERY", 0.0)
    monkeypatch.setattr(store, "replace_bytes", write)
    settle(lambda: room.reader.keep(room.films) or texts(home))  # tried again, though nothing of it has changed
    settle(lambda: not room.reader.view(film)["unkept"])
    assert [cue["text"] for cue in texts(home)[0]["cues"]] == ["one", "two"]


def test_deleting_leaves_nothing_and_nothing_comes_back(room, home):
    a, b, _c = room.films
    room.reader.keep(room.films)
    read(room, a, "one")
    read(room, b, "two")
    settle(lambda: len(texts(home)) == 2)
    room.reader.forget(a)
    settle(lambda: len(texts(home)) == 1)
    assert shown(room, a) == [] and shown(room, b) == ["two"]
    (home / ".half-written.tmp").write_bytes(b"words")
    room.reader.start(a)
    settle(lambda: len(room.children) == 3)
    say(room.children[2], 1.0, "three")
    settle(lambda: len(texts(home)) == 2)
    room.reader.forget_all()
    settle(lambda: not room.reader._working)
    room.reader.keep(room.films)
    settle(lambda: not room.reader.kept._working)
    assert not home.exists() and shown(room, a) == shown(room, b) == [] and transcript_kept.count() == 0


def test_a_writer_that_comes_too_late_writes_nothing(room, home):
    film = room.films[0]
    room.reader.keep(room.films)
    read(room, film, "one")
    settle(lambda: texts(home) and not room.reader.kept._working)
    text = transcript_track.find(film)
    room.reader.forget(film)
    assert room.reader.kept.save(text) is False and texts(home) == []
    transcript_track.add(text)
    room.on = False
    assert room.reader.kept.save(text) is False and texts(home) == []


def test_a_start_removes_what_a_killed_run_left(room, home):
    room.reader.keep(room.films)
    read(room, room.films[0], "one")
    settle(lambda: texts(home))
    (home / ".x.json-abc.tmp").write_bytes(b"half a transcript")
    (home / ".x.json-def.tmp").write_bytes(b'{"upload":false}')  # written in full, not yet in place
    (home / "damaged.json").write_bytes(b"{")
    room.again()
    room.reader.restore(room.films)
    assert sorted(path.suffix for path in home.iterdir()) == ["", ".json"]
    room.on = False  # switched off while the room was down
    room.again()
    room.reader.restore(room.films)
    assert not home.exists()


@pytest.mark.parametrize("while_running", [True, False])
def test_the_text_of_a_sent_file_goes_with_it(room, home, while_running):
    sent = room.uploads / "holiday.mkv"
    sent.write_bytes(b"sent")
    here = [*room.films, str(sent)]
    room.reader.keep(here)
    read(room, room.films[0], "of the host")
    read(room, str(sent), "of a guest")
    settle(lambda: room.reader.keep(here) or len(texts(home)) == 2)
    if while_running:
        room.reader.keep(room.films)
    else:
        room.again()
        room.reader.restore(room.films)
    settle(lambda: len(texts(home)) == 1)
    assert texts(home)[0]["cues"][0]["text"] == "of the host"


@pytest.mark.parametrize("limit", ["MOST", "ROOM"])
def test_the_oldest_go_when_there_are_too_many(room, home, monkeypatch, limit):
    room.reader.keep(room.films)
    for n, film in enumerate(room.films):
        read(room, film, f"film {n}")
        settle(lambda: room.reader.keep(room.films) or len(texts(home)) == n + 1)  # noqa: B023 - asked at once
        for path in home.glob("*.json"):
            os.utime(path, (path.stat().st_mtime - 100,) * 2)
    monkeypatch.setattr(transcript_kept, limit, 2 if limit == "MOST" else 2 * max(path.stat().st_size for path in home.glob("*.json")) + 9)
    transcript_track.correct(transcript_track.find(room.films[0]).session, 0, "film 0!")
    left = lambda: sorted(row["cues"][0]["text"] for row in texts(home))  # noqa: E731 - asked twice
    settle(lambda: room.reader.keep(room.films) or left() == ["film 0!", "film 2"])
    assert left() == ["film 0!", "film 2"]


def test_the_child_reads_only_what_comes_after_the_part_already_read(monkeypatch):
    read_from = []
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda _ffmpeg, _film, at, _wav, _wanted, **_kw: read_from.append(at) or at < 30)
    monkeypatch.setattr(subtitle_transcribe, "load", lambda _wav: [0.0] * subtitle_transcribe.RATE)
    monkeypatch.setattr(subtitle_transcribe, "emit", lambda **_row: None)
    model = SimpleNamespace(transcribe=lambda _samples, **_kw: ([], SimpleNamespace(language="en", language_probability=0.1)))
    for joined in (True, False):
        positions = queue.Queue()
        positions.put(math.inf)
        subtitle_transcribe.run(model, "film", 25.0, "ffmpeg", positions, joined=joined)
        assert (min(read_from) >= 25.0) is joined, read_from


def test_only_the_host_counts_and_deletes(room, home):
    film = room.films[0]
    room.reader.keep(room.films)
    read(room, film, "one")
    settle(lambda: texts(home))
    stopped = []
    w = SimpleNamespace(speech=SimpleNamespace(stop=lambda **how: stopped.append(how)), transcripts=room.reader)
    for op in ("kept", "forget_all", "forget"):
        assert portal_transcript.OPS[op] == "room:host" and op not in portal_transcript.READS
        with pytest.raises(portal_transcript.PortalRequestError) as refused:
            portal_transcript.apply(w, {"op": op})
        assert refused.value.status == 403
    assert portal_transcript.apply(w, {"op": "kept", "_portal_host": True})["_answer"]() == {"count": 1, "stuck": 0}
    assert portal_transcript.apply(w, {"op": "forget_all", "_portal_host": True})["_answer"]() == {"count": 0, "stuck": 0}
    assert stopped == [{"discard": True}] and not home.exists()


_SETTINGS = r"""
const nodes={},on={},out={posts:[]};let kept=2,stuck=0,answer=true,seen=null;
const node=id=>nodes[id]??={id,textContent:"",hidden:false,handlers:{},addEventListener(t,f){this.handlers[t]=f},closest:()=>({after(box){out.beside=box.id}})};
const document={getElementById:node,addEventListener:(type,run,capture)=>{on[type]=run;out.capture=capture}};
const window={confirm:text=>{out.asked=text;return answer}},csrf="x";
global.document=document;global.window=window;global.csrf=csrf;global.setTimeout=run=>run();
global.IntersectionObserver=class{constructor(run){seen=run}observe(){}};
global.post=async(_path,body)=>{out.posts.push(body.op);if(body.op==="forget_all")kept=0;return {count:kept,stuck}};
const rest=()=>new Promise(done=>setImmediate(done));
eval(SCRIPT);
(async()=>{
  seen([{isIntersecting:true}]);await rest();out.two=[nodes.keptTranscriptsCount.textContent,nodes.keptTranscriptsDelete.hidden];
  let stopped=0;const change=checked=>{const input={id:"hostSetting-keep_transcripts",checked};on.change({target:input,stopPropagation(){stopped++}});return input.checked};
  answer=false;out.refused=[change(false),stopped];nodes.keptTranscriptsDelete.handlers.click();out.untouched=!out.posts.includes("forget_all");
  answer=true;out.agreed=[change(false),stopped];out.asked="";change(true);out.onAsks=out.asked;await rest();
  await nodes.keptTranscriptsDelete.handlers.click();await rest();out.none=[nodes.keptTranscriptsCount.textContent,nodes.keptTranscriptsDelete.hidden];
  stuck=2;seen([{isIntersecting:true}]);await rest();out.stuck=nodes.keptTranscriptsCount.textContent;
  console.log(JSON.stringify(out));
})();"""


def test_switching_off_asks_first_and_the_settings_say_how_many_are_kept():
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node.js")
    script = portal_transcript_kept.panel_html().split('<script type="text/javascript">')[1].split("</script>")[0]
    done = subprocess.run([node, "-e", "const SCRIPT=" + json.dumps(script) + ";" + _SETTINGS],
                          capture_output=True, text=True, timeout=30, check=True)
    out = json.loads(done.stdout)
    assert out["beside"] == "keptTranscripts" and out["capture"] is True  # before the listener that saves
    assert out["two"] == ["2 transcripts are kept on this computer.", False]
    assert out["refused"] == [True, 1] and out["untouched"] is True and out["agreed"] == [False, 1] and out["onAsks"] == ""
    assert out["stuck"].startswith("2 files could not be deleted.")
    assert out["none"] == ["No transcript is kept on this computer.", True]


def test_however_the_setting_goes_off_what_was_kept_goes(room, home):
    """A restored project or a changed settings file never uses the switch."""
    cfg = {"keep_transcripts": True}
    room.reader.kept.on = lambda: cfg["keep_transcripts"]
    w = SimpleNamespace(_speech=None, _transcripts=room.reader, held_items=lambda: room.films)
    portal_transcript.watch(w)
    read(room, room.films[0], "one")
    settle(lambda: len(texts(home)) == 1)
    cfg["keep_transcripts"] = False
    portal_transcript.watch(w)
    settle(lambda: not home.exists())
    assert shown(room, room.films[0]) == ["one"]  # as with the setting off: until the film leaves
    cfg["keep_transcripts"] = True
    portal_transcript.watch(w)
    settle(lambda: len(texts(home)) == 1)
    cfg["keep_transcripts"] = False
    portal_transcript.watch(w)
    settle(lambda: not home.exists())


@pytest.mark.parametrize("found_by", ["start", "film", "writing"])
def test_texts_without_their_key_go(room, home, found_by):
    a = room.films[0]
    room.reader.keep([a])
    read(room, a, "one")
    settle(lambda: len(texts(home)) == 1 and not room.reader.kept._working)
    (home / "key").unlink()
    if found_by == "writing":
        transcript_track.correct(transcript_track.find(a).session, 0, "ONE")
        room.reader.keep([a])
        settle(lambda: [row["cues"][0]["text"] for row in texts(home)] == ["ONE"])  # and not the old one beside it
    else:
        room.again()
        room.reader.restore(room.films) if found_by == "start" else room.reader.keep([a])
        settle(lambda: not home.exists())
    assert transcript_kept.count() == len(texts(home)) and all(row["seen"] for row in texts(home))


def test_what_cannot_be_deleted_is_told_unreadable_and_deleted_at_the_next_start(room, home, monkeypatch):
    room.reader.keep(room.films)
    for film in room.films:
        read(room, film, "words")
    settle(lambda: len(texts(home)) == 3 and not room.reader.kept._working)
    held, unlink, asked = sorted(home.glob("*.json"))[0], Path.unlink, []

    def refuse(path, **how):
        if path.parent == home:
            asked.append(path.name)
        if path == held:
            raise PermissionError(errno.EACCES, "in use")
        unlink(path, **how)

    monkeypatch.setattr(Path, "unlink", refuse)
    for film in room.films:  # one at a time: only the one that is still there is complained about
        if held.name.startswith(room.reader.kept._name(film)):
            with pytest.raises(PortalRequestError) as refused:
                room.reader.forget(film)
            assert str(refused.value) == transcript_queue.NOT_DELETED
    assert texts(home) and len(texts(home)) == 3
    asked.clear()
    w = SimpleNamespace(speech=SimpleNamespace(stop=lambda **_how: None), transcripts=room.reader)
    assert portal_transcript.apply(w, {"op": "forget_all", "_portal_host": True})["_answer"]() == {"count": 1, "stuck": 1}
    assert asked[0] == "key" and list(home.iterdir()) == [held]  # the others are gone, and so is the key
    monkeypatch.setattr(Path, "unlink", unlink)
    room.again()
    room.reader.restore(room.films)
    assert not home.exists() and room.reader.kept.stuck == 0


@pytest.mark.parametrize("key", ["keep_transcripts", "transcribe_unasked"])
def test_a_project_neither_carries_nor_changes_what_the_host_decided_about_transcripts(key):
    """A project can be older than the decision, or come from somebody else."""
    cfg, saved = {key: True}, []
    with pytest.raises(PortalRequestError) as refused:
        portal_host_ops.settings_update(cfg, {"settings": {"mix": {}, "subtitle": {key: False}}}, save=saved.append)
    assert refused.value.status == 400 and cfg == {key: True} and saved == []
    assert key not in portal_mix_project_ui.SUBTITLE_KEYS and portal_mix_project_ui.SUBTITLE_KEYS
