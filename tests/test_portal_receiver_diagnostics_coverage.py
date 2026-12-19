"""Receiver diagnostics: op dispatch, locking and finish() with injected probes."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_receiver_diagnostics as prd
from portal_errors import PortalRequestError


class Feed:
    cleared = 0

    def clear(self):
        self.cleared += 1


class Win:
    def __init__(self, renderer=None, host="10.0.0.5", media=None, console=True):
        self._renderer, self._host, self.media = renderer, host, media
        self.console_cleared = 0
        if console:
            self._clear_console = self._cc

    def _cc(self):
        self.console_cleared += 1

    def _device(self):
        return "dev"

    def _dlna_renderer(self, device):
        return self._renderer

    def _device_host(self, device):
        return self._host


def test_clear_activity_clears_feed_and_console():
    feed, w = Feed(), Win()
    assert prd.run(w, SimpleNamespace(activity_feed=feed), "clear_activity") == {"cleared": True}
    assert feed.cleared == 1 and w.console_cleared == 1


def test_clear_activity_tolerates_missing_feed_and_console():
    w = Win(console=False)
    assert prd.run(w, SimpleNamespace(), "clear_activity") == {"cleared": True}


def test_clear_activity_ignores_non_callable_console():
    w = Win(console=False)
    w._clear_console = "nope"
    assert prd.run(w, SimpleNamespace(), "clear_activity") == {"cleared": True}


def test_check_film_without_selection_is_400():
    with pytest.raises(PortalRequestError) as e:
        prd.run(Win(media=None), SimpleNamespace(), "check_film")
    assert e.value.status == 400


def test_check_film_returns_media_facts_with_default_stream(tmp_path):
    media = SimpleNamespace(path=tmp_path / "f.mkv", duration=60.0, width=1920, height=1080)
    out = prd.run(Win(media=media), SimpleNamespace(), "check_film")
    assert out == {"film": [str(media.path), 60.0, 1920, 1080, 0]}


def test_check_film_uses_video_stream_index():
    media = SimpleNamespace(path="/f", duration=1, width=2, height=3, video_stream_index=4)
    assert prd.run(Win(media=media), SimpleNamespace(), "check_film")["film"][-1] == 4


def test_check_resolves_host():
    assert prd.run(Win(), SimpleNamespace(), "check") == {"check_host": "10.0.0.5"}


def test_check_rejects_dlna_and_missing_host():
    with pytest.raises(PortalRequestError) as e:
        prd.run(Win(renderer=object()), SimpleNamespace(), "check")
    assert e.value.status == 400 and "DLNA" in e.value.message
    with pytest.raises(PortalRequestError) as e:
        prd.run(Win(host=""), SimpleNamespace(), "check")
    assert e.value.status == 400


def _install(monkeypatch, **mods):
    for name, attrs in mods.items():
        monkeypatch.setitem(sys.modules, name, types.SimpleNamespace(**attrs))


def test_check_route_summarises_report_and_releases_lock(monkeypatch):
    _install(monkeypatch,
             network_route_ui={"summary": lambda r: f"sum:{r}"},
             network_routes={"report": lambda h: h.upper()})
    assert prd.check_route("abc") == "sum:ABC"
    assert prd._CHECK.acquire(blocking=False)
    prd._CHECK.release()


def test_check_route_busy_is_429_and_does_not_steal_lock(monkeypatch):
    _install(monkeypatch, network_route_ui={"summary": str}, network_routes={"report": str})
    assert prd._CHECK.acquire(blocking=False)
    try:
        with pytest.raises(PortalRequestError) as e:
            prd.check_route("h")
        assert e.value.status == 429
        assert prd._CHECK.locked()
    finally:
        prd._CHECK.release()


def test_check_route_releases_lock_when_probe_raises(monkeypatch):
    def boom(host):
        raise RuntimeError("x")
    _install(monkeypatch, network_route_ui={"summary": str}, network_routes={"report": boom})
    with pytest.raises(RuntimeError):
        prd.check_route("h")
    assert not prd._CHECK.locked()


def test_check_film_passes_stream_and_describes(monkeypatch):
    seen = {}

    def preview(path, dur, w, h, video_stream):
        seen["args"] = (path, dur, w, h, video_stream)
        return "found"
    _install(monkeypatch, video_policy={"preview": preview,
                                         "describe": lambda f, w, h: f"{f}@{w}x{h}"})
    assert prd.check_film(["/f", 9, 1280, 720, 2]) == "found@1280x720"
    assert seen["args"] == ("/f", 9, 1280, 720, 2)
    assert not prd._FILM.locked()


def test_check_film_busy_429_and_bad_shape_releases_lock(monkeypatch):
    _install(monkeypatch, video_policy={"preview": None, "describe": None})
    assert prd._FILM.acquire(blocking=False)
    try:
        with pytest.raises(PortalRequestError) as e:
            prd.check_film([])
        assert e.value.status == 429
    finally:
        prd._FILM.release()
    with pytest.raises(ValueError):
        prd.check_film(["only", "two"])
    assert not prd._FILM.locked()


def test_finish_pops_keys_and_adds_detail(monkeypatch):
    monkeypatch.setattr(prd, "check_route", lambda h: f"route:{h}")
    monkeypatch.setattr(prd, "check_film", lambda f: f"film:{f}")
    assert prd.finish({"check_host": "h"}) == {"detail": "route:h"}
    assert prd.finish({"film": ["x"]}) == {"detail": "film:['x']"}
    assert prd.finish({"cleared": True}) == {"cleared": True}
    assert prd.finish({"film": [], "check_host": ""}) == {}


def test_ui_snippets_reference_ops():
    for op in prd.OPS:
        assert f'op:"{op}"' in prd.SCRIPT
    for ident in ("hostReceiverCheck", "hostActivityClear", "hostFilmCheck"):
        assert ident in prd.BUTTONS and ident in prd.SCRIPT
