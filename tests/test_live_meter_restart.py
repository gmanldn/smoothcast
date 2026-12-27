"""Meters must stay alive across a restart: new sessions, late and short envelopes."""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import live_levels
import portal
import portal_audio_panel
import session_meter
from test_portal import PortalRig, login
from test_portal_event_stream_client_gone import _read_until, open_stream


class _Monitor:
    def start(self, *args, **kwargs): pass

    def stop(self): pass

    def sample_at(self, position):
        return SimpleNamespace(in_l=-20, in_r=-20, in_rms=-20, out_rms=-23, out_l=-23,
                               out_r=-23, out_peak=-10, ref_rms=-20)


def _session(offset):
    return SimpleNamespace(audio_chain=["acompressor"],
                           state=SimpleNamespace(offset=offset, audio_track_index=0))


def _dynamics_after_restarts():
    """What the daemon publishes before and after a seek (each a new session and meter)."""
    meter = session_meter.SessionMeter(lambda: live_levels.Levels(monitor_factory=_Monitor))
    out = []
    for offset in (0, 100):
        session = _session(offset)
        meter.start("a.mkv", session)
        out.append(meter.view(session, offset + 1, paused=False)["dynamics"])
        meter.stop(session)
    return out


def test_a_restarted_meter_never_reuses_a_generation():
    first, second = _dynamics_after_restarts()
    assert first["source"] != second["source"]
    assert second["generation"] != first["generation"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_accepts_reduction_from_the_restarted_meter():
    script = pathlib.Path(portal_audio_panel.__file__).read_text(encoding="utf-8")
    start = script.index("function reductionOf(sample){")
    body = script[start:script.index("window.scAudioDynamics=", start)]
    samples = json.dumps(_dynamics_after_restarts())
    program = f"let fenced=null;{body}process.stdout.write(JSON.stringify({samples}.map(reductionOf)))"
    result = subprocess.run(["node", "-e", program], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(result.stdout) == [3.0, 3.0]


def _key(state):
    handler = SimpleNamespace(server=SimpleNamespace(
        status_peek=lambda: (1, state), uploads=None, link_jobs=None, screens=None,
        room=SimpleNamespace(seq=0)))
    return portal._Handler._event_key(handler)


def test_event_key_wakes_pages_when_levels_arrive_or_change_source_only():
    def levels(source, level):
        return {"l": level, "frames": [[level]], "fence": {"source": source, "generation": 7, "position": level}}

    silent = _key({"levels": None})
    live = _key({"levels": levels("a", -20)})
    assert live != silent
    assert _key({"levels": levels("a", -9)}) == live  # moving levels are not news
    assert _key({"levels": levels("b", -20)}) != live


def test_a_short_envelope_is_replaced_before_the_page_runs_out():
    def state(frames, **extra):
        return {"state": "PLAYING", "rate": 1.0, "levels": {"frames": [[0]] * frames, "frame_s": 0.1}, **extra}

    assert portal._meter_envelope_deadline(state(30), 100.0) == pytest.approx(102.0)
    assert portal._meter_envelope_deadline(state(140), 100.0) >= 100.0 + portal.EVENT_RESEND_SECONDS
    assert portal._meter_envelope_deadline(state(5), 100.0) == pytest.approx(101.0)
    assert portal._meter_envelope_deadline(state(30, state="PAUSED"), 100.0) is None
    assert portal._meter_envelope_deadline({"state": "PLAYING", "levels": None}, 100.0) is None


def test_the_stream_sends_a_frame_when_the_envelope_runs_out(monkeypatch):
    monkeypatch.setattr(portal, "EVENT_RESEND_SECONDS", 120)
    monkeypatch.setattr(portal, "_meter_envelope_deadline", lambda state, now: now + 0.3)
    rig = PortalRig()
    try:
        _status, _, cookie = login(rig, name="Sam")
        sock, _status = open_stream(rig, cookie)
        assert _read_until(sock, b"event: state", 10) is not None
        assert _read_until(sock, b"event: state", 10) is not None, "no frame before the resend"
        sock.close()
    finally:
        rig.close()
