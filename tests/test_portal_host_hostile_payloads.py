"""Hostile host payloads: a rejected request neither raises nor changes state (#2094).

A table-driven guard over the portal host handlers. It is deliberately wide: it
asserts only that nothing but PortalRequestError escapes and that a rejected
request leaves the config untouched, never an exact message. Add new handlers or
payload fields to the tables so they are fuzzed too.
"""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

import portal_host_folders as hf
import portal_host_ops as ops
import portal_host_playback as hp
import portal_host_receivers as hr
import settings_catalog
from portal_errors import PortalRequestError

HOSTILE = [None, True, False, 0, -1, 10**400, -(10**400), float("nan"), float("inf"), "", "x" * 5000,
           "\x00", "\ud800", [], [[]] * 50, {}, {"a": {}}, ["x"]]


def _window(home):
    server = SimpleNamespace(session_key_is_host=lambda key: True, session_key_has_capability=lambda key, cap: True)
    return SimpleNamespace(
        cfg={"library_folders": []}, _portal=SimpleNamespace(server=server), queue=[],
        _enqueue=lambda items: None, _set_speed=lambda value: None, _sleep_timer=lambda minutes: None,
        _bookmark_current=lambda: ("/f.mkv", 5.0), seek_to=lambda position: None,
        open_recent=lambda index: None, scan_devices=lambda: None, devices=[],
        _scan_done=lambda devices: None, _poll_device=lambda: None, menu_button=None)


@pytest.fixture
def host(tmp_path, monkeypatch):
    import config_persistence
    base = tmp_path / "home"
    (base / "films").mkdir(parents=True)
    monkeypatch.setattr(hf.paths, "home", lambda: base)
    monkeypatch.setattr(hf, "_MOUNT_ROOTS", ())
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    return _window(base)


def _assert_safe(call, cfg):  # call takes no arguments; callers bind loop variables as defaults
    before = copy.deepcopy(cfg)
    try:
        call()
    except PortalRequestError:
        assert cfg == before, "a rejected request changed the config"


FOLDER_OPS = ("library_add", "library_update", "library_remove", "subtitle_add", "subtitle_remove",
              "subtitle_file", "storage_set", "screenshot_set")
FOLDER_FIELDS = ("path", "label", "kind", "shared", "id")
PLAYBACK_OPS = ("speed_set", "sleep_set", "bookmark_add", "bookmark_open", "playlist_load",
                "playlist_save", "recent_open")
PLAYBACK_FIELDS = ("speed", "minutes", "items", "folder", "name", "index", "position", "digest", "path",
                   "skipped")


@pytest.mark.parametrize("value", HOSTILE, ids=repr)
@pytest.mark.parametrize("op", FOLDER_OPS)
def test_folder_handlers_survive_hostile_fields(host, op, value):
    for field in FOLDER_FIELDS:
        payload = {"_portal_auth_key": "k", "op": op, field: value}
        _assert_safe(lambda payload=payload: hf.apply(host, dict(payload)), host.cfg)


@pytest.mark.parametrize("value", HOSTILE, ids=repr)
@pytest.mark.parametrize("op", PLAYBACK_OPS)
def test_playback_handlers_survive_hostile_fields(host, op, value):
    for field in PLAYBACK_FIELDS:
        payload = {"_portal_auth_key": "k", "op": op, "digest": "a" * 64, "path": "/f.mkv",
                   "name": "n", "position": 1.0, field: value}
        _assert_safe(lambda payload=payload: hp.apply(host, dict(payload)), host.cfg)


@pytest.mark.parametrize("value", HOSTILE, ids=repr)
def test_receiver_ops_and_host_settings_survive_hostile_fields(host, value):
    for op in ("add", "scan", "list", "select"):
        payload = {"_portal_auth_key": "k", "op": op, "address": value, "id": value}
        _assert_safe(lambda payload=payload: hr.apply(host, dict(payload)), host.cfg)
    for key in settings_catalog.HOST_CONTROLS:
        _assert_safe(lambda key=key: ops.settings_update(host.cfg, {"key": key, "value": value}, save=lambda c: None),
                     host.cfg)
        # Reading back whatever a stored config holds must not raise either.
        settings_catalog.host_setting_values({key: value})
    _assert_safe(lambda: ops.room_rename(host.cfg, {"name": value}, save=lambda c: None), host.cfg)
    _assert_safe(lambda: ops.music_autogain(host.cfg, {"value": value}, save=lambda c: None), host.cfg)


@pytest.mark.parametrize("module", [hf, hp], ids=["folders", "playback"])
@pytest.mark.parametrize("op", [None, True, False, 0, 1.5, [], {}, ["state"], {"op": "state"}])
@pytest.mark.parametrize("allowed", [False, True])
def test_owner_rejects_non_text_operation_without_mutation(host, module, op, allowed):
    host._portal.server.session_key_is_host = lambda key: allowed
    before = copy.deepcopy(host.cfg)
    with pytest.raises(PortalRequestError) as error:
        module.apply(host, {"_portal_auth_key": "k", "op": op})
    assert error.value.status == (400 if allowed else 403)
    assert host.cfg == before and host.queue == []
