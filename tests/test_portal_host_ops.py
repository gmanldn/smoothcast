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


def test_project_audio_and_caption_choices_use_one_validated_save():
    cfg, saved, fx = _cfg(), [], _Recorder()
    settings = {"mix": {"audio": "original", "audio_gain": 9},
                "subtitle": {"preferred_subtitle_languages": ["en", "fr"]}}
    values = portal_host_ops.settings_update(
        cfg, {"settings": settings}, save=saved.append, effects=fx)
    assert cfg["audio"] == "original" and cfg["audio_gain"] == 9
    assert cfg["preferred_subtitle_languages"] == ["eng", "fra"]
    assert len(saved) == 1 and saved[0] == cfg
    assert values["audio"] == "original"
    assert [call[0] for call in fx.calls] == ["widget", "widget", "widget", "saved"]


@pytest.mark.parametrize("settings", [
    {"mix": {"color_scheme": "force-light"}, "subtitle": {}},
    {"mix": {"audio": "not-a-profile"}, "subtitle": {}},
    {"mix": {}, "subtitle": {"storage_folder": "/tmp/secret"}},
    {"mix": {"audio": "original"}},
])
def test_invalid_project_choices_do_not_mutate_or_save(settings):
    cfg, saved = _cfg(), []
    before = dict(cfg)
    with pytest.raises(PortalRequestError) as err:
        portal_host_ops.settings_update(cfg, {"settings": settings}, save=saved.append)
    assert err.value.status == 400 and cfg == before and saved == []


def test_project_choice_write_failure_leaves_host_config_unchanged():
    cfg = _cfg()
    before = dict(cfg)
    def fail(_candidate):
        raise OSError("disk full")
    with pytest.raises(PortalRequestError) as err:
        portal_host_ops.settings_update(
            cfg, {"settings": {"mix": {"audio": "original"}, "subtitle": {}}},
            save=fail)
    assert err.value.status == 503 and cfg == before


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


def _target(cfg=None, **kw):
    args = {"receiver": "Den TV", "host": "192.0.2.9", "state": "IDLE",
            "has_info": True, "active": False}
    args.update(kw)
    return portal_host_ops.upload_target(cfg or {}, **args)


def test_upload_target_is_a_stable_hash_of_receiver_host_and_uuid():
    import hashlib
    cfg = {"device_uuid": "u-1"}
    first = _target(cfg)
    assert first["target_id"] == hashlib.sha256(
        "\\0".join(("Den TV", "192.0.2.9", "u-1")).encode()).hexdigest()
    assert _target(cfg, active=True)["active"] is True
    assert _target(cfg, host="192.0.2.10")["target_id"] != first["target_id"]


@pytest.mark.parametrize("override", [
    {"receiver": ""}, {"host": None}, {"state": "OFFLINE"}])
def test_upload_target_refuses_unreachable_receiver(override):
    with pytest.raises(PortalRequestError) as err:
        _target(**override)
    assert err.value.status == 409 and err.value.message == portal_host_ops.NO_RECEIVER


def test_manual_receiver_needs_device_info():
    cfg = {"cast_targets": ["Den TV"]}
    with pytest.raises(PortalRequestError):
        _target(cfg, has_info=False)
    assert _target(cfg, has_info=True)["receiver"] == "Den TV"


def _compressor_request(cfg):
    import dialogue_compressor as dc
    import settings_catalog

    current = settings_catalog.host_setting_values(cfg)
    return {"key": "compressor_preset", "value": {
        "parameters": dc.settings_for("broadcast"),
        "expected": {"preset": current["compressor_preset"],
                     "parameters": {name: current[dc.config_key(name)] for name in dc.RANGES}},
    }}


def test_compressor_snapshot_is_validated_twice_and_saved_as_one_complete_state():
    import dialogue_compressor as dc
    import settings_catalog

    cfg, saved, fx = {**_cfg(), "audio": "dialogue"}, [], _Recorder()
    payload = _compressor_request(cfg)
    key, value = settings_catalog.validate_host_setting(payload["key"], payload["value"])
    assert settings_catalog.validate_host_setting(key, value) == (key, value)
    result = portal_host_ops.settings_update(cfg, {"key": key, "value": value},
                                             save=lambda c: saved.append(dict(c)), effects=fx)
    assert saved == [cfg]
    assert result["compressor_preset"] == cfg["compressor_preset"] == "custom"
    assert all(result[dc.config_key(k)] == v for k, v in dc.settings_for("broadcast").items())
    assert cfg["quality"] == "auto"
    assert len(fx.calls) == 10 and fx.calls[-1] == ("saved",)
    assert settings_catalog.host_setting_values({"compressor_preset": value})["compressor_preset"] == dc.DEFAULT_PRESET


@pytest.mark.parametrize("fault", ["missing", "extra", "bool", "infinite", "range", "expected", "nested"])
def test_invalid_compressor_snapshot_never_mutates_or_saves(fault):
    cfg, saved, fx = {**_cfg(), "audio": "dialogue"}, [], _Recorder()
    before = dict(cfg)
    payload = _compressor_request(cfg)
    value = payload["value"]
    if fault == "missing":
        value["parameters"].pop("ratio")
    elif fault == "extra":
        value["parameters"]["density"] = "compact"
    elif fault == "bool":
        value["parameters"]["ratio"] = True
    elif fault == "infinite":
        value["parameters"]["ratio"] = float("inf")
    elif fault == "range":
        value["parameters"]["ratio"] = 100
    elif fault == "expected":
        value["expected"]["parameters"].pop("mix")
    else:
        value["expected"]["preset"] = {"parameters": {}}
    with pytest.raises(PortalRequestError) as err:
        portal_host_ops.settings_update(cfg, payload, save=saved.append, effects=fx)
    assert err.value.status == 400
    assert cfg == before and saved == [] and fx.calls == []


@pytest.mark.parametrize("changed", [{"compressor_ratio": 7}, {"compressor_preset": "warm"}, {"audio": "night"}])
def test_stale_or_inactive_compressor_snapshot_never_mutates_or_saves(changed):
    cfg, saved = {**_cfg(), "audio": "dialogue"}, []
    payload = _compressor_request(cfg)
    cfg.update(changed)
    before = dict(cfg)
    with pytest.raises(PortalRequestError) as err:
        portal_host_ops.settings_update(cfg, payload, save=saved.append)
    assert err.value.status == 409 and cfg == before and saved == []


def test_failed_compressor_snapshot_save_does_not_publish_partial_settings():
    cfg, fx = {**_cfg(), "audio": "dialogue"}, _Recorder()
    before = dict(cfg)

    def fail(_candidate):
        raise OSError("disk full")

    with pytest.raises(OSError):
        portal_host_ops.settings_update(cfg, _compressor_request(cfg), save=fail, effects=fx)
    assert cfg == before and fx.calls == []


def _eq_request(cfg, preset="custom", bypass=True):
    import parametric_eq as eq
    import settings_catalog

    current = settings_catalog.host_setting_values(cfg)
    return {"key": "eq_preset", "value": {
        "state": {"preset": preset, "bands": eq.format_bands(eq.bands_for("speech")), "bypass": bypass},
        "expected": {"preset": current["eq_preset"], "bands": current["eq_bands"],
                     "bypass": current["eq_bypass"]},
    }}


@pytest.mark.parametrize("preset,bypass", [("custom", True), ("speech", False), ("flat", True)])
def test_eq_snapshot_preserves_preset_saved_custom_curve_and_bypass(preset, bypass):
    import settings_catalog

    cfg, saved, fx = _cfg(), [], _Recorder()
    payload = _eq_request(cfg, preset, bypass)
    key, value = settings_catalog.validate_host_setting(payload["key"], payload["value"])
    assert settings_catalog.validate_host_setting(key, value) == (key, value)
    result = portal_host_ops.settings_update(cfg, {"key": key, "value": value},
                                             save=lambda c: saved.append(dict(c)), effects=fx)
    assert saved == [cfg]
    assert result["eq_preset"] == preset
    assert result["eq_bands"] == payload["value"]["state"]["bands"]
    assert result["eq_bypass"] is bypass
    assert cfg["quality"] == "auto"
    assert [c[:2] for c in fx.calls] == [
        ("widget", "eq_preset"), ("widget", "eq_bands"), ("widget", "eq_bypass"), ("saved",)]
    assert settings_catalog.host_setting_values({"eq_preset": value})["eq_preset"] == "flat"


def test_eq_snapshot_roundtrip_to_empty_saved_custom_curve():
    cfg, saved = _cfg(), []
    first = _eq_request(cfg)
    original = first["value"]["expected"]
    result = portal_host_ops.settings_update(cfg, first, save=saved.append)
    restore = {"key": "eq_preset", "value": {
        "state": original,
        "expected": {"preset": result["eq_preset"], "bands": result["eq_bands"], "bypass": result["eq_bypass"]},
    }}
    result = portal_host_ops.settings_update(cfg, restore, save=saved.append)
    assert result["eq_preset"] == original["preset"]
    assert result["eq_bands"] == original["bands"] == ""
    assert result["eq_bypass"] == original["bypass"]
    assert len(saved) == 2


@pytest.mark.parametrize("fault", ["missing", "extra", "nested", "unknown", "bands", "bypass", "expected"])
def test_invalid_eq_snapshot_never_mutates_or_saves(fault):
    cfg, saved, fx = _cfg(), [], _Recorder()
    before = dict(cfg)
    payload = _eq_request(cfg)
    state = payload["value"]["state"]
    if fault == "missing":
        state.pop("bands")
    elif fault == "extra":
        state["quality"] = "high"
    elif fault == "nested":
        state["preset"] = {"state": state.copy()}
    elif fault == "unknown":
        state["preset"] = "nonexistent"
    elif fault == "bands":
        state["bands"] = "peak 1000 200 1 on"
    elif fault == "bypass":
        state["bypass"] = "false"
    else:
        payload["value"]["expected"].pop("bypass")
    with pytest.raises(PortalRequestError) as err:
        portal_host_ops.settings_update(cfg, payload, save=saved.append, effects=fx)
    assert err.value.status == 400
    assert cfg == before and saved == [] and fx.calls == []


@pytest.mark.parametrize("changed", ["preset", "bands", "bypass"])
def test_stale_eq_snapshot_never_mutates_or_saves(changed):
    import parametric_eq as eq

    cfg, saved, fx = _cfg(), [], _Recorder()
    payload = _eq_request(cfg)
    cfg.update({"preset": {"eq_preset": "warm_vocal"},
                "bands": {"eq_bands": eq.bands_for("warm_vocal")},
                "bypass": {"eq_bypass": True}}[changed])
    before = dict(cfg)
    with pytest.raises(PortalRequestError) as err:
        portal_host_ops.settings_update(cfg, payload, save=saved.append, effects=fx)
    assert err.value.status == 409
    assert cfg == before and saved == [] and fx.calls == []


def test_failed_eq_snapshot_save_does_not_publish_partial_settings():
    cfg, fx = _cfg(), _Recorder()
    before = dict(cfg)

    def fail(_candidate):
        raise OSError("disk full")

    with pytest.raises(OSError):
        portal_host_ops.settings_update(cfg, _eq_request(cfg), save=fail, effects=fx)
    assert cfg == before and fx.calls == []


def test_ordinary_eq_band_update_still_selects_custom():
    import parametric_eq as eq

    cfg, saved = {"eq_preset": "speech"}, []
    result = portal_host_ops.settings_update(cfg, {"key": "eq_bands", "value": eq.bands_for("flat")},
                                             save=saved.append)
    assert result["eq_preset"] == "custom"
    assert len(saved) == 1
