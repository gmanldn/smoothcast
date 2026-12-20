"""Per-film maps refresh recency on write and stay bounded (#5984)."""
import os
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import av_track_choice
import config_control
import config_defaults
import recency_map


def _full(key, n=recency_map.MAX_ENTRIES):
    return {key: {f"/m/{i}.mkv": float(i) for i in range(n)}}


def test_rewatching_an_old_film_survives_a_save_at_the_cap():
    cfg = _full("positions")
    recency_map.remember(cfg, "positions", "/m/0.mkv", 99.0)
    assert list(cfg["positions"])[-1] == "/m/0.mkv"
    recency_map.remember(cfg, "positions", "/m/new.mkv", 5.0)
    assert len(cfg["positions"]) == recency_map.MAX_ENTRIES
    assert "/m/0.mkv" in cfg["positions"] and "/m/1.mkv" not in cfg["positions"]
    loaded = config_control.sanitise_config(dict(cfg), config_defaults.DEFAULTS)
    assert loaded["positions"]["/m/0.mkv"] == 99.0


def test_write_never_grows_past_the_cap():
    cfg = _full("picture_by_file")
    for i in range(5):
        recency_map.remember(cfg, "picture_by_file", f"/m/x{i}", {"brightness": 0.1})
    assert len(cfg["picture_by_file"]) == recency_map.MAX_ENTRIES


def test_track_choice_refreshes_recency(monkeypatch):
    monkeypatch.setattr(av_track_choice, "save_config", lambda cfg: None)
    cfg = {"audio_track_by_file": {"/m/old.mkv": 1, "/m/b.mkv": 2}}
    w = NS(cfg=cfg, _syncing=False, media=NS(path="/m/old.mkv", duration=1.0,
           audio_streams=[NS(index=2)]), external=False, busy=False,
           session=NS(mode="local", state=NS(file="/m/old.mkv", audio_track_index=1)),
           tracker=NS(value=lambda: 1.0, device_update=lambda *a: None),
           _refresh_direct_note=lambda: None, _refresh_controls=lambda: None,
           _restart_at=lambda *a, **k: None, toast=lambda *_: None)
    assert av_track_choice.apply_audio_track_choice(w, 2)
    assert list(cfg["audio_track_by_file"]) == ["/m/b.mkv", "/m/old.mkv"]
