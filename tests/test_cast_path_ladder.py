"""Observe-only decoder ladder in the cast path (Refs #8200 slice 1); fake probes only."""
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

import cast_path
import decoder_fallback
import portal_page_js


def _media(v="h264", audio=("aac",)):
    return NS(vcodec=v, acodec=audio[0] if audio else "",
              audio_streams=[NS(codec=a) for a in audio])


def test_direct_reports_original_reason():
    out = cast_path.observe_ladder(_media(), "Chromecast Ultra", direct=True)
    assert out == {"rung": "direct", "reason": decoder_fallback.REASONS["direct"]}


def test_mixed_streams_choose_selective_with_reason():
    out = cast_path.observe_ladder(_media("h264", ("ac3",)), "Chromecast Ultra", direct=False)
    assert out["rung"] == "selective"
    assert out["reason"] == decoder_fallback.REASONS["selective"]


def test_all_unsupported_chooses_transcode():
    out = cast_path.observe_ladder(_media("mpeg2video", ("ac3",)), "Chromecast Ultra", direct=False)
    assert out["rung"] == "transcode"


def test_probe_failure_never_raises():
    class Bad:
        @property
        def vcodec(self):
            raise RuntimeError("boom")
    assert cast_path.observe_ladder(Bad(), "x", direct=True) is None


def test_ladder_fields_only_for_matching_media():
    a, b = object(), object()
    host = NS(_decoder_ladder={"media": a, "rung": "direct", "reason": "r"})
    assert cast_path._ladder_fields(host, a) == {"rung": "direct", "rung_reason": "r"}
    assert cast_path._ladder_fields(host, b) == {}
    assert cast_path._ladder_fields(NS(), a) == {}


def test_delivered_step_reports_what_started_not_what_was_predicted():
    video, audio = NS(is_audio_only=False), NS(is_audio_only=True)
    assert cast_path.delivered_step(video, NS(), direct=True)["rung"] == "direct"
    assert cast_path.delivered_step(video, NS(video_copied=False), direct=False)["rung"] == "transcode"
    copied = cast_path.delivered_step(video, NS(video_copied=True), direct=False)
    assert copied["reason"] == "Video is copied unchanged; audio is re-encoded."
    assert "audio" in cast_path.delivered_step(audio, NS(), direct=False)["reason"]


def test_queue_note_only_for_the_confirmed_non_direct_cast_on_this_receiver():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    source = portal_page_js.__file__
    js = Path(source).read_text(encoding="utf-8")
    start = js.index("function deliveryNote(state){")
    body = js[start:js.index("function renderSharedQueue(s){")]
    feedback = {"receiver": "TV", "state": "confirmed", "rung": "transcode", "rung_reason": "why"}
    states = [{"receiver": "TV", "cast_feedback": feedback},
              {"receiver": "Other", "cast_feedback": feedback},
              {"receiver": "TV", "external_view": True, "cast_feedback": feedback},
              {"receiver": "TV", "cast_feedback": {**feedback, "rung": "direct"}},
              {"receiver": "TV", "cast_feedback": {**feedback, "state": "failed"}},
              {"receiver": "TV"}]
    script = body + "console.log(JSON.stringify(%s.map(deliveryNote)))" % json.dumps(states)
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(out.stdout) == ["why", "", "", "", "", ""]
