"""Guest capability presets and persistence (#2886)."""
import inspect
import re

import api_spec
import pytest

import portal
import room_policy
import settings_catalog


def test_default_equals_todays_guest_set():
    legacy = {c for c in api_spec.ROUTE_CAPABILITIES.values() if c and c != "room:host"}
    assert room_policy.DEFAULT_PRESET == "house_guest"
    assert room_policy.capabilities_for() == legacy
    assert "room:host" not in legacy


def test_no_preset_grants_room_host():
    for name in room_policy.PRESETS:
        assert "room:host" not in room_policy.capabilities_for(name)


def test_table_covers_every_route_capability():
    used = {c for c in api_spec.ROUTE_CAPABILITIES.values() if c}
    assert used <= set(room_policy.CAPABILITIES)


@pytest.mark.parametrize("bad", ["admin", "", None, 3, ["open"]])
def test_unknown_preset_rejected(bad):
    with pytest.raises(room_policy.PolicyError):
        room_policy.capabilities_for(bad)
    with pytest.raises(room_policy.PolicyError):
        room_policy.validate({"preset": bad})


@pytest.mark.parametrize("bad", [None, [], "house_guest", 5])
def test_non_dict_rejected(bad):
    with pytest.raises(room_policy.PolicyError):
        room_policy.validate(bad)


def test_unknown_capability_rejected():
    with pytest.raises(room_policy.PolicyError):
        room_policy.allows("house_guest", "root:shell")
    assert room_policy.allows("house_guest", "uploads:create")
    assert not room_policy.allows("view_only", "uploads:create")


def test_missing_file_reads_default(tmp_path):
    assert room_policy.load(tmp_path / room_policy.FILE_NAME) == "house_guest"


def test_round_trip_persists(tmp_path):
    path = tmp_path / room_policy.FILE_NAME
    assert room_policy.save(path, "view_only")
    assert room_policy.load(path) == "view_only"


def test_invalid_save_writes_nothing(tmp_path):
    path = tmp_path / room_policy.FILE_NAME
    with pytest.raises(room_policy.PolicyError):
        room_policy.save(path, "bogus")
    assert not path.exists()


def test_tampered_file_falls_back_to_default(tmp_path):
    path = tmp_path / room_policy.FILE_NAME
    path.write_text('{"_schema": 1, "preset": "root"}')
    assert room_policy.load(path) == "house_guest"


def _server(tmp_path):
    import portal
    srv = portal._PortalHTTPServer.__new__(portal._PortalHTTPServer)
    srv.capability_policy_path = tmp_path / room_policy.FILE_NAME
    return srv


def test_server_default_guest_set_unchanged(tmp_path):
    legacy = {c for c in api_spec.ROUTE_CAPABILITIES.values() if c and c != "room:host"}
    assert _server(tmp_path).participant_capabilities("g") == legacy


def test_server_host_unrestricted_and_guest_never_host(tmp_path):
    srv = _server(tmp_path)
    room_policy.save(srv.capability_policy_path, "view_only")
    everything = {c for c in api_spec.ROUTE_CAPABILITIES.values() if c}
    assert srv.participant_capabilities("h", host=True) == everything
    assert "room:host" not in srv.participant_capabilities("g")


def test_server_view_only_opt_in_restricts(tmp_path):
    srv = _server(tmp_path)
    room_policy.save(srv.capability_policy_path, "view_only")
    assert srv.participant_capabilities("g") == {"media:read", "room:read", "link:search"}


def test_server_invalid_policy_file_is_default(tmp_path):
    srv = _server(tmp_path)
    srv.capability_policy_path.write_text("not json")
    assert "room:write" in srv.participant_capabilities("g")


def assert_only_audio_settings_are_open_to_guests():
    assert settings_catalog.AUDIO_KEYS and "autonext" not in settings_catalog.AUDIO_KEYS
    assert all(settings_catalog.HOST_CONTROLS[key]["group"] == "Audio" for key in settings_catalog.AUDIO_KEYS)
    source = inspect.getsource(portal._Handler)
    assert re.search(r"name in settings_catalog\.AUDIO_KEYS\s+or self\.server\.session_is_host", source)


def test_default_guest_workflows_are_direct_and_admin_is_host_only():
    guest = room_policy.capabilities_for()
    for route in ("/api/action", "/api/uploads", "/api/uploads/target",
                  "/api/uploads/announce", "/api/uploads/probe",
                  "/api/uploads/{id}/complete", "/api/link-jobs", "/api/receivers"):
        assert api_spec.ROUTE_CAPABILITIES[(route, "post")] in guest
    for method in ("put", "delete"):
        assert api_spec.ROUTE_CAPABILITIES[("/api/uploads/{id}", method)] in guest
    # #9361: a guest may write the audio controls, so the route asks for room:write and the
    # handler holds every other settings key to the host.
    assert api_spec.ROUTE_CAPABILITIES[("/api/settings", "post")] == "room:write"
    assert_only_audio_settings_are_open_to_guests()
    for route in ("/api/room/rename", "/api/room/access", "/api/import"):
        assert api_spec.ROUTE_CAPABILITIES[(route, "post")] == "room:host"
        assert api_spec.ROUTE_CAPABILITIES[(route, "post")] not in guest
    assert "room:write" in guest and "room:host" not in guest
