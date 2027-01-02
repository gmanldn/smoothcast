"""#10178: the live transcript may start by itself, only after the host asked for that."""
import json
import shutil
import subprocess

import pytest

import config_defaults
import portal_transcript
import settings_catalog
import subtitle_engine
import transcript_auto
from test_ring1_transcript_tv import Child, Room


class Host(Room):
    """The daemon's shape: no speech engine exists until something needs one."""

    def __init__(self, tmp_path, monkeypatch, **cfg):
        super().__init__(tmp_path, monkeypatch)
        self.model, self.free, self.started = tmp_path / "model", 10**10, []
        self.cfg, self._speech, self._auto_tried = {"auto_transcript": True, **cfg}, None, None
        del self.speech

    def __getattr__(self, name):
        if name != "speech":
            raise AttributeError(name)
        if self._speech is None:
            self._speech = subtitle_engine.SpeechEngine(
                popen=self.spawn, present=lambda: True, folder=lambda: self.model,
                free_bytes=lambda: self.free)
        return self._speech

    def spawn(self, command, **_kw):
        self.started.append(command)
        self.child = Child()
        return self.child

    def publish(self, times=3):
        for _ in range(times):
            portal_transcript.watch(self)
            transcript_auto.watch(self)


@pytest.fixture
def host(tmp_path, monkeypatch):
    built = Host(tmp_path, monkeypatch)
    yield built
    if built._speech is not None:
        built._speech.close()


def test_off_by_default_and_the_hosts_alone():
    control = settings_catalog.HOST_CONTROLS["auto_transcript"]
    assert config_defaults.DEFAULTS["auto_transcript"] is False and control["default"] is False
    assert "auto_transcript" in settings_catalog.HOST_ADMIN_KEYS


@pytest.mark.parametrize("value", [False, None, "yes", 1])
def test_without_a_real_yes_nothing_starts_or_is_even_built(host, value):
    host.cfg["auto_transcript"] = value
    host.publish()
    assert host._speech is None and host.started == []


def test_a_film_starts_once_from_where_it_is_playing(host):
    host.loading = True
    host.publish()
    assert host.started == []  # no position yet, so no attempt is used up
    host.loading = False
    host.publish()
    assert len(host.started) == 1 and "100.000" in host.started[0]
    assert host.ask()["state"] == "running" and host.ask()["auto"] is True
    host.finish()
    host.publish()
    assert len(host.started) == 1


def test_stop_holds_for_this_cast_and_the_next_cast_starts_again(host):
    host.publish()
    host.ask("stop")
    host.publish()
    host._auto_tried = None  # even with no memory of the attempt, a Stop is a Stop
    host.publish()
    assert len(host.started) == 1
    host.owner.cast_session += 1
    host.publish()
    assert len(host.started) == 2


def test_a_press_is_never_replaced(host):
    host.cfg["auto_transcript"] = False
    host.ask("start")
    host.cfg["auto_transcript"] = True
    host.publish()
    assert len(host.started) == 1
    host.cfg["auto_transcript"] = False
    host.publish()
    assert host.ask()["state"] == "running"  # switching off ends only what started by itself


def test_switching_off_ends_it_and_on_again_waits_for_the_next_cast(host):
    host.publish()
    host.cfg["auto_transcript"] = False
    host.publish()
    assert host.ask()["state"] == "ready"
    host.cfg["auto_transcript"] = True
    host.publish()
    assert len(host.started) == 1


def test_a_refusal_is_said_once_and_not_retried(host):
    host.free = 0
    host.publish()
    assert "memory" in host.ask()["error"] and host.started == []
    host.free = 10**10
    host.publish()
    assert host.started == []


def test_it_waits_for_the_speech_engine_to_be_installed(host):
    (host.model / "ready").unlink()
    host.publish()
    assert host.started == []
    (host.model / "ready").write_text("tiny")
    host.publish()
    assert len(host.started) == 1


@pytest.mark.parametrize("item", ["https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://example.test/a.mp4"])
def test_only_a_file_on_this_computer(host, item):
    host.media = item
    host.publish()
    assert host._speech is None and host.started == []


def test_another_apps_playback_and_idle_are_left_alone(host):
    host.status = "idle"
    host.publish()
    host.status = "playing"
    host.owner.room.snapshot = lambda: {"playback": {"owner": "other", "status": "playing", "item": host.media}}
    host.publish()
    assert host.started == []


_PAGE = r"""
const nodes={},node=id=>nodes[id]||(nodes[id]={hidden:false,textContent:"",checked:false,
  addEventListener(kind,fn){this[kind]=fn}});
global.document={getElementById:node,hidden:false};global.csrf="t";
let host=true,auto=false,refuse=false,timer;const saved=[];
global.post=async(path,body)=>{
  if(path==="/api/settings"){saved.push(body);if(refuse)throw new Error("Not saved.");auto=body.value;return {}}
  return {state:"ready",line:"",can_control:host,auto}};
global.setInterval=fn=>{timer=fn};
eval(SCRIPT);
(async()=>{const box=node("transcriptAuto"),out={};node("subtitlesDialog").open=true;
  await timer();out.off=box.checked;out.shown=!node("transcriptAutoRow").hidden;
  box.checked=true;await box.change();await timer();out.on=box.checked;
  refuse=true;box.checked=false;await box.change();out.refused=[box.checked,node("transcriptStatus").textContent];
  host=false;await timer();out.guest=node("transcriptAutoRow").hidden;out.saved=saved[0];
  console.log(JSON.stringify(out))})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_tick_box_on_live_saves_and_rolls_back():
    script = portal_transcript.panel_html().split('<script type="text/javascript">')[1].split("</script>")[0]
    done = subprocess.run(["node", "-e", f"const SCRIPT={json.dumps(script)};\n{_PAGE}"],
                          capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(done.stdout) == {
        "off": False, "shown": True, "on": True, "refused": [True, "Not saved."], "guest": True,
        "saved": {"key": "auto_transcript", "value": True}}
