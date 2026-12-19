"""Guard and persistence branches of av_picture_choice with a fake window."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import av_picture_choice as apc
import picture_adjustments as pa

FILM = str(Path.cwd() / "films" / "a.mkv")


class Win:
    def __init__(self, **kw):
        self._syncing = False
        self.external = False
        self.busy = False
        self.media = SimpleNamespace(path=Path(FILM), duration=100.0)
        self.session = SimpleNamespace(state=SimpleNamespace(file=FILM), mode="cast")
        self.cfg = {}
        self.calls = []
        self.tracker = SimpleNamespace(
            value=lambda: self._pos,
            device_update=lambda p, d: self.calls.append(("device_update", p, d)))
        self._pos = 12.5
        self.__dict__.update(kw)

    def _refresh_controls(self):
        self.calls.append(("refresh",))

    def _restart_at(self, session, pos):
        self.calls.append(("restart", session, pos))

    def toast(self, msg):
        self.calls.append(("toast", msg))


@pytest.fixture
def saved(monkeypatch):
    log = []
    monkeypatch.setattr(apc, "save_config", lambda cfg: log.append(dict(cfg)))
    return log


@pytest.mark.parametrize("mutate", [
    lambda w: setattr(w, "_syncing", True),
    lambda w: setattr(w, "media", None),
    lambda w: setattr(w, "external", True),
    lambda w: setattr(w, "busy", True),
    lambda w: setattr(w, "session", None),
    lambda w: setattr(w, "session", SimpleNamespace(state=None, mode="cast")),
    lambda w: setattr(w, "session", SimpleNamespace(state=SimpleNamespace(file="/other"), mode="cast")),
    lambda w: setattr(w, "session", SimpleNamespace(state=SimpleNamespace(file=FILM), mode="dlna")),
])
def test_apply_refuses_when_not_applicable(mutate, saved):
    w = Win()
    mutate(w)
    assert apc.apply_picture_choice(w, "picture_hue", 10.0) is False
    assert not saved and w.calls == [] and w.cfg == {}


def test_apply_unknown_key_refused(saved):
    w = Win()
    assert apc.apply_picture_choice(w, "picture_gamma", 1.0) is False
    assert not saved


def test_apply_saves_preset_and_restarts_at_position(saved):
    w = Win()
    assert apc.apply_picture_choice(w, "picture_contrast", 1.2) is True
    assert w.cfg[pa.CONFIG_KEY] == {FILM: {**pa.DEFAULTS, "picture_contrast": 1.2}}
    assert len(saved) == 1 and w.busy is True
    kinds = [c[0] for c in w.calls]
    assert kinds == ["refresh", "device_update", "restart", "toast"]
    assert w.calls[1] == ("device_update", 12.5, 100.0)
    assert w.calls[2][2] == 12.5


def test_apply_noop_when_value_unchanged(saved):
    w = Win(cfg={pa.CONFIG_KEY: {FILM: {"picture_hue": 30.0}}})
    assert apc.apply_picture_choice(w, "picture_hue", 30.0) is True
    assert not saved and w.calls == [] and w.busy is False


@pytest.mark.parametrize("hostile", [999, "x", None, float("nan"), True])
def test_apply_hostile_value_normalises_to_neutral(hostile, saved):
    w = Win(cfg={pa.CONFIG_KEY: {FILM: {"picture_hue": 30.0}}})
    assert apc.apply_picture_choice(w, "picture_hue", hostile) is True
    assert w.cfg[pa.CONFIG_KEY][FILM]["picture_hue"] == 0.0


def test_apply_replaces_non_dict_presets_and_zero_position(saved):
    w = Win(cfg={pa.CONFIG_KEY: "junk"})
    w.tracker.value = lambda: None
    assert apc.apply_picture_choice(w, "picture_saturation", 0.5) is True
    assert isinstance(w.cfg[pa.CONFIG_KEY], dict)
    assert w.calls[1][1] == 0.0


@pytest.mark.parametrize("mutate", [
    lambda w: setattr(w, "_syncing", True),
    lambda w: setattr(w, "media", None),
    lambda w: setattr(w, "external", True),
    lambda w: setattr(w, "busy", True),
    lambda w: setattr(w, "session", None),
    lambda w: setattr(w, "session", SimpleNamespace(state=None, mode="cast")),
    lambda w: setattr(w, "session", SimpleNamespace(state=SimpleNamespace(file="/o"), mode="cast")),
    lambda w: setattr(w, "session", SimpleNamespace(state=SimpleNamespace(file=FILM), mode="dlna")),
])
def test_reset_refuses_when_not_applicable(mutate, saved):
    w = Win(cfg={pa.CONFIG_KEY: {FILM: {"picture_hue": 5.0}}})
    mutate(w)
    assert apc.reset_picture(w) is False
    assert not saved and w.cfg[pa.CONFIG_KEY] == {FILM: {"picture_hue": 5.0}}


@pytest.mark.parametrize("cfg", [{}, {pa.CONFIG_KEY: "junk"}, {pa.CONFIG_KEY: {"/x": {}}}])
def test_reset_already_original_is_noop(cfg, saved):
    w = Win(cfg=cfg)
    assert apc.reset_picture(w) is True
    assert not saved and w.calls == []


def test_reset_removes_only_this_film_and_restarts(saved):
    w = Win(cfg={pa.CONFIG_KEY: {FILM: {"picture_hue": 5.0}, "/x": {"picture_hue": 1.0}}})
    assert apc.reset_picture(w) is True
    assert w.cfg[pa.CONFIG_KEY] == {"/x": {"picture_hue": 1.0}}
    assert len(saved) == 1 and w.busy is True
    assert [c[0] for c in w.calls] == ["refresh", "device_update", "restart", "toast"]
