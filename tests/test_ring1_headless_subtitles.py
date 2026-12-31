"""Headless cast subtitles (#8526): what the encoder is given, and the room's controls."""
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import cast_receiver_subtitles as subs
from portal_errors import PortalRequestError
import portal_page_js
from headless_portal_subtitles import HeadlessSubtitlesMixin

SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"
TRACK = SimpleNamespace(index=0, codec="subrip", label="EN", forced=False, default=True,
                        language="en", is_supported=True)


class Port(subs.CastReceiverSubtitlesMixin):
    def preview_media(self, media):
        return object()


def film(tmp_path, *, tracks=(), sidecar=True, audio_only=False):
    path = tmp_path / "Film.mkv"
    path.write_bytes(b"x")
    if sidecar:
        (tmp_path / "Film.srt").write_text(SRT)
    return SimpleNamespace(path=path, subtitle_tracks=list(tracks), is_audio_only=audio_only,
                           browser_source=None)


def test_sidecar_loads_by_default_and_off_setting_loads_none(tmp_path):
    info, port = film(tmp_path), Port()
    args = port._subtitle_args(str(info.path), info, {"subs": "auto"})
    assert args["burn_subs"] is True and args["subs_file"] == tmp_path / "Film.srt"
    assert port._subtitle_args(str(info.path), info, {"subs": "off"}) == {"subs_file": None, "burn_subs": False}
    assert port.subtitle_view(str(info.path))["selected"] == subs.OFF


def test_embedded_track_is_opt_in_and_choice_survives_a_reload(tmp_path):
    info, port = film(tmp_path, tracks=[TRACK], sidecar=False), Port()
    media = str(info.path)
    assert port._subtitle_args(media, info, {"subs": "auto"})["burn_subs"] is False
    assert port.choose_subtitle(media, index=0)
    for _reload in range(2):
        assert port._subtitle_args(media, info, {"subs": "auto"})["embedded_subtitle_index"] == 0
    assert port.choose_subtitle(media, delay_ms=300)
    assert port._subtitle_args(media, info, {"subs": "auto"})["subtitle_delay_ms"] == 300
    assert port.choose_subtitle(media, toggle=True)
    assert port._subtitle_args(media, info, {"subs": "auto"})["burn_subs"] is False


def test_a_failed_encoder_start_does_not_repeat_the_captions(tmp_path):
    info, port = film(tmp_path), Port()
    media = str(info.path)
    assert port._subtitle_args(media, info, {"subs": "auto"})["burn_subs"] is True
    port._drop_failed_subtitles(media, None)
    assert port._subtitle_args(media, info, {"subs": "auto"})["burn_subs"] is False


def test_bad_choices_change_nothing_and_audio_only_takes_none(tmp_path):
    info, port = film(tmp_path), Port()
    media = str(info.path)
    port._subtitle_args(media, info, {"subs": "off"})
    (tmp_path / "Film.srt").write_bytes(b"")
    assert port.choose_subtitle(media, index=subs.SIDECAR) is False  # unreadable now
    assert port.choose_subtitle(media, index=7) is False
    assert port.choose_subtitle(media, delay_ms=100) is False  # nothing showing
    song = film(tmp_path, audio_only=True)
    assert port._subtitle_args(media, song, {"subs": "auto"}) == {"subs_file": None, "burn_subs": False}
    assert port.subtitle_view(media) is None


class Host(HeadlessSubtitlesMixin):
    def __init__(self, port, media, accepted=True):
        self.cfg, self.saved, self.calls, self.accepted = {}, [], [], accepted
        room = SimpleNamespace(snapshot=lambda: {"playback": {"item": media}})
        self.owner = SimpleNamespace(room=room, _load_generation=3, subtitle_view=port.subtitle_view,
                                     handle=self._handle, loading=lambda: False)

    def _handle(self, command, args, **_kw):
        self.calls.append((command, args))
        return {"accepted": self.accepted, "reason": "subtitles_unavailable"}

    def _save(self, cfg):
        self.saved.append(dict(cfg))

    def _publish_portal_status(self):
        pass


def test_room_controls_publish_choose_and_time(tmp_path):
    info, port = film(tmp_path, tracks=[TRACK]), Port()
    media = str(info.path)
    port._subtitle_args(media, info, {"subs": "auto"})
    host = Host(port, media)
    status = host._subtitle_status(media)
    labels = {row["label"]: row["id"] for row in status["subtitle_tracks"]}
    assert status["can_delay_subtitles"] and status["can_select_subtitle_track"]
    assert status["selected_subtitle_track"] == labels["File: Film.srt"]
    host._subtitle_command("subtitle_track", {"track_id": labels["EN"]})
    host._subtitle_command("subtitle_delay", {"value": 1})
    assert host.calls == [("subtitles", {"index": 0}), ("subtitles", {"delay_ms": 100})]
    assert host.saved[-1]["subtitle_delay_by_file"] == {media: 100}
    with pytest.raises(PortalRequestError):
        host._subtitle_command("subtitle_track", {"track_id": "t000000000000"})
    refused = Host(port, media, accepted=False)
    with pytest.raises(PortalRequestError):
        refused._subtitle_command("subtitle_delay", {"value": 1})
    assert refused.saved == []


def test_owner_restarts_at_the_confirmed_position_only():
    from headless_owner import HeadlessOwner, OWNER_ID

    played, chosen = [], []
    owner = HeadlessOwner.__new__(HeadlessOwner)
    owner.room = SimpleNamespace(snapshot=lambda: {"playback": {"owner": OWNER_ID, "status": "playing",
                                                               "item": "/a.mkv"}})
    owner._play = lambda port, media, start=0.0: played.append((media, start)) or {"accepted": True}
    port = SimpleNamespace(position=lambda: None,
                           choose_subtitle=lambda media, **kw: chosen.append(kw) or True)
    assert owner._receiver_command(port, "subtitles", {"index": 0})["accepted"] is False
    assert not chosen and not played
    port.position = lambda: 42.0
    assert owner._receiver_command(port, "subtitles", {"index": 0})["accepted"] is True
    assert played == [("/a.mkv", 42.0)]


def test_a_restart_keeps_the_cast_session_and_a_stop_ends_it():
    from headless_owner import HeadlessOwner, OWNER_ID

    forgotten, seen = [], []
    owner = HeadlessOwner.__new__(HeadlessOwner)
    owner.room = SimpleNamespace(snapshot=lambda: {"playback": {"owner": OWNER_ID, "status": "playing",
                                                               "item": "/a.mkv"}})
    owner._play = lambda port, media, start=0.0: seen.append(owner._restarting) or {"accepted": True}
    port = SimpleNamespace(position=lambda: 42.0, choose_subtitle=lambda media, **kw: True,
                           forget_generated=lambda: forgotten.append(True))
    owner._port = port
    owner._receiver_command(port, "subtitles", {"index": 0})
    assert seen == [True] and owner._restarting is False and owner.cast_session == 0
    owner._new_cast_session()
    assert owner.cast_session == 1 and forgotten == [True]


class Restartable:
    """A receiver that autoplays every LOAD, like the real one."""
    name = "tv"

    def __init__(self):
        self.playing, self.observed = False, None

    def load(self, media, start=0.0):
        self.playing = True
        return True

    def pause(self):
        self.playing = False
        return True

    def resume(self):
        self.playing = True
        return True

    def position(self):
        return 40.0

    def playback_display(self, media):
        return None if self.observed is None else (40.0, 1.0, self.observed)

    def reload_at_seek(self, position):
        return True

    def choose_subtitle(self, media, **kwargs):
        return True


@pytest.mark.parametrize("command,args", [("subtitles", {"index": 0}), ("seek", {"position": 90.0})])
@pytest.mark.parametrize("worker", [False, True])  # inline LOAD, and the daemon's load worker
def test_a_restart_of_a_paused_film_stays_paused(command, args, worker):
    from headless_owner import HeadlessOwner
    from room_service import RoomService

    queued, port = [], Restartable()
    owner = HeadlessOwner(RoomService(), spawn=queued.append if worker else None)
    owner.attach(port)

    def run(name, arguments):
        assert owner.handle(name, arguments)["accepted"]
        while queued:
            queued.pop(0)()

    run("play", {"media": "/a.mkv"})
    run(command, args)
    assert port.playing  # playing stays playing
    run("pause", {})
    run(command, args)
    assert not port.playing and owner.room.snapshot()["playback"]["status"] == "paused"
    run("resume", {})
    assert port.playing
    port.playing, port.observed = False, "PAUSED"  # paused with the TV's own remote
    run(command, args)
    assert not port.playing

def test_off_by_track_id_turns_captions_off_once(tmp_path):
    info, port = film(tmp_path), Port()
    media = str(info.path)
    port._subtitle_args(media, info, {"subs": "auto"})
    host = Host(port, media)
    host._subtitle_command("subtitle_track", {"track_id": "off"})
    assert host.calls == [("subtitles", {"index": subs.OFF})]
    port._subtitle_args(media, info, {"subs": "off"})
    assert "already off" in host._subtitle_command("subtitle_track", {"track_id": "off"})
    assert len(host.calls) == 1


def test_picker_stays_locked_while_the_same_film_restarts(tmp_path):
    info, port = film(tmp_path), Port()
    media = str(info.path)
    port._subtitle_args(media, info, {"subs": "auto"})
    host = Host(port, media)
    loading = [False]
    host.owner.loading = lambda: loading[0]
    before = host._subtitle_status(media)
    host._subtitle_command("subtitle_track", {"track_id": "off"})
    host.owner.subtitle_view, loading[0] = (lambda _media: None), True
    during = host._subtitle_status(media)
    assert during["subtitle_tracks"] == before["subtitle_tracks"]
    assert during["selected_subtitle_track"] == before["subtitle_tracks"][0]["id"]
    assert not during["can_select_subtitle_track"] and not during["can_delay_subtitles"]
    assert host._subtitle_status("/other.mkv") == {}
    loading[0] = False
    assert host._subtitle_status(media) == {}


def test_picker_is_locked_while_loading_even_before_the_old_view_goes(tmp_path):
    info, port = film(tmp_path), Port()
    media = str(info.path)
    port._subtitle_args(media, info, {"subs": "auto"})
    host = Host(port, media)
    host.owner.loading = lambda: True
    status = host._subtitle_status(media)
    assert status["subtitle_tracks"] and not status["can_select_subtitle_track"]
    assert not status["can_delay_subtitles"] and not status["can_toggle_subtitles"]


def test_every_file_beside_the_film_can_be_picked_and_keeps_its_place_in_the_list(tmp_path):
    info, port = film(tmp_path), Port()
    media, french = str(info.path), tmp_path / "Film.fr.srt"
    french.write_text("1\n00:00:01,000 --> 00:00:02,000\nBonjour\n", encoding="utf-8")
    (tmp_path / "Film.sup").write_bytes(b"PG")
    port._subtitle_args(media, info, {"subs": "auto"})
    rows = {row["label"]: row for row in port.subtitle_view(media)["rows"]}
    assert list(rows) == ["Subtitles off", "File: Film.srt", "File: fr.srt", "File: Film.sup"]
    assert port.choose_subtitle(media, index=rows["File: Film.sup"]["index"]) is False and rows["File: Film.sup"]["reason"]
    assert port.choose_subtitle(media, index=rows["File: fr.srt"]["index"])
    (tmp_path / "Film.da.srt").write_bytes(french.read_bytes())            # a new file must not move the choice
    assert port._subtitle_args(media, info, {"subs": "auto"})["subs_file"].name == "Film.fr.srt"
    french.unlink()
    assert port._subtitle_args(media, info, {"subs": "auto"})["burn_subs"] is False


def test_one_request_may_move_the_words_by_many_steps(tmp_path):
    info, port = film(tmp_path), Port()
    media = str(info.path)
    port._subtitle_args(media, info, {"subs": "auto"})
    host = Host(port, media)
    host._subtitle_command("subtitle_delay", {"value": -14})
    assert host.calls == [("subtitles", {"delay_ms": -1400})]
    with pytest.raises(PortalRequestError):
        host._subtitle_command("subtitle_delay", {"value": 10**6})


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_presses_in_a_row_go_out_as_one_change():
    source = portal_page_js.JS
    script = """
const sent=[],told=[],box={textContent:""},$=()=>box;
let subtitlePending=false,shortcutState={can_delay_subtitles:true},due=[];
const setTimeout=(work,wait)=>{due.push(work);return due.length},clearTimeout=id=>{due[id-1]=null};
const changeSubtitles=async(action,payload)=>{sent.push([action,payload.value])};
const run=async()=>{for(const work of due.splice(0))await work?.()};
""" + source[source.index("let delaySteps=0"):source.index("// Only a deliberate device-play action")] + """
(async()=>{
  for(let i=0;i<4;i++)pressDelay(1);
  const text=box.textContent;await run();told.push(sent.splice(0));
  subtitlePending=true;pressDelay(-1);await run();told.push(sent.splice(0));
  pressDelay(-1);subtitlePending=false;await run();told.push(sent.splice(0));
  pressDelay(1);pressDelay(0);await run();await run();told.push(sent.splice(0));
  console.log(JSON.stringify([text,...told]));
})().catch(error=>{console.error(error);process.exit(1)});
"""
    page = subprocess.run(["node", "-e", script], check=True, timeout=20, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    text, four, meanwhile, afterwards, reset = json.loads(page.stdout)
    assert "0.4 s later" in text and four == [["subtitle_delay", 4]]
    assert meanwhile == [] and afterwards == [["subtitle_delay", -2]]       # while a change is under way: waits, is not lost
    assert reset == [["subtitle_delay", 0]]


def test_a_track_picked_for_a_film_is_there_again_after_the_room_restarts(tmp_path):
    info, port = film(tmp_path, tracks=[TRACK]), Port()
    media, cfg = str(info.path), {"subs": "auto"}
    port._subtitle_args(media, info, cfg)
    host = Host(port, media)
    host.cfg = cfg
    labels = {row["label"]: row["id"] for row in host._subtitle_status(media)["subtitle_tracks"]}
    host._subtitle_command("subtitle_track", {"track_id": labels["EN"]})
    assert Port()._subtitle_args(media, info, host.saved[-1])["embedded_subtitle_index"] == 0
    host._subtitle_command("subtitle_track", {"track_id": labels["File: Film.srt"]})
    assert Port()._subtitle_args(media, info, host.saved[-1])["subs_file"].name == "Film.srt"
