"""GTK-free host operations (#2007): effects are a port, behaviour is unchanged."""
from __future__ import annotations

import pytest

import portal_host_ops
from portal_errors import PortalRequestError


class _Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, *args))


def _cfg():
    return {"color_scheme": "prefer-dark", "auto_theme": True, "quality": "auto",
            "quality_auto": True, "accent": "default", "density": "comfortable"}


def test_color_scheme_ends_auto_theme_and_notifies_effects_in_order():
    cfg, saved, fx = _cfg(), [], _Recorder()
    values = portal_host_ops.settings_update(
        cfg, {"key": "color_scheme", "value": "force-light"}, save=saved.append, effects=fx)
    assert cfg["auto_theme"] is False and values["color_scheme"] == "force-light"
    assert saved == [cfg]
    assert [c[0] for c in fx.calls] == ["color_scheme", "widget", "saved"]


@pytest.mark.parametrize("key,value,effect", [
    ("accent", "teal", "accent"), ("density", "compact", "density")])
def test_appearance_keys_use_their_effect(key, value, effect):
    fx = _Recorder()
    cfg = _cfg()
    portal_host_ops.settings_update(cfg, {"key": key, "value": value},
                                    save=lambda _c: None, effects=fx)
    assert fx.calls[0][0] == effect and cfg[key] == value


def test_choosing_quality_ends_automatic_quality_without_widgets():
    cfg = _cfg()
    portal_host_ops.settings_update(cfg, {"key": "quality", "value": "high"},
                                    save=lambda _c: None)
    assert cfg["quality_auto"] is False and cfg["quality"] == "high"


def test_invalid_setting_is_400_and_not_saved():
    saved = []
    with pytest.raises(PortalRequestError) as err:
        portal_host_ops.settings_update(_cfg(), {"key": "nope", "value": 1}, save=saved.append)
    assert err.value.status == 400 and saved == []


@pytest.mark.parametrize("server,key", [
    (None, "k"), (object(), "k"),
    (type("S", (), {"session_key_is_host": lambda self, k: False})(), "k"),
    (type("S", (), {"session_key_is_host": lambda self, k: True})(), None)])
def test_require_host_refuses_non_host(server, key):
    with pytest.raises(PortalRequestError) as err:
        portal_host_ops.require_host(server, key, "no")
    assert err.value.status == 403 and err.value.message == "no"


def test_require_host_accepts_host():
    server = type("S", (), {"session_key_is_host": lambda self, k: k == "k"})()
    portal_host_ops.require_host(server, "k", "no")


def test_rename_room_saves_and_notifies_only_on_change():
    cfg, saved, changed = {"room_name": "Den"}, [], []
    assert portal_host_ops.rename_room(cfg, " Den ", save=saved.append,
                                       changed=lambda: changed.append(1)) == "Den"
    assert saved == [] and changed == []
    assert portal_host_ops.room_rename(cfg, {"name": "Loft\n"}, save=saved.append,
                                       changed=lambda: changed.append(1)) == {"name": "Loft"}
    assert cfg["room_name"] == "Loft" and saved == [cfg] and changed == [1]


def test_music_autogain_requires_a_real_boolean_and_persists():
    cfg, saved = {}, []
    assert portal_host_ops.music_autogain(cfg, {"value": False},
                                          save=saved.append) == "Music autogain disabled."
    assert cfg == {"music_autogain": False} and saved == [cfg]
    for bad in (1, "true", None):
        with pytest.raises(PortalRequestError) as err:
            portal_host_ops.music_autogain(cfg, {"value": bad}, save=saved.append)
        assert err.value.status == 400
    assert len(saved) == 1
