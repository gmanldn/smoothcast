"""Observe-only decoder ladder in the cast path (Refs #8200 slice 1); fake probes only."""
from types import SimpleNamespace as NS

import cast_path
import decoder_fallback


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
