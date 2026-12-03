"""Guest capability presets and persistence (#2886)."""
import api_spec
import pytest

import room_policy


def test_default_is_least_privilege_without_host_controls():
    caps = room_policy.capabilities_for()
    assert caps == room_policy.PRESETS["least_privilege"]
    assert {"media:read", "room:read", "link:search", "room:write", "uploads:create"} == caps
    assert not caps & {"room:host", "uploads:manage", "link:acquire", "mesh:read"}


def test_no_preset_grants_room_host():
    for name in room_policy.PRESETS:
        assert "room:host" not in room_policy.capabilities_for(name)


def test_table_covers_every_route_capability():
    used = {c for c in api_spec.ROUTE_CAPABILITIES.values() if c}
    assert used <= set(room_policy.CAPABILITIES)


def test_open_preset_matches_legacy_guest_set():
    legacy = {c for c in api_spec.ROUTE_CAPABILITIES.values() if c and c != "room:host"}
    assert room_policy.capabilities_for("open") == legacy


@pytest.mark.parametrize("bad", ["admin", "", None, 3, ["open"]])
def test_unknown_preset_rejected(bad):
    with pytest.raises(room_policy.PolicyError):
        room_policy.capabilities_for(bad)
    with pytest.raises(room_policy.PolicyError):
        room_policy.validate({"preset": bad})


@pytest.mark.parametrize("bad", [None, [], "open", 5])
def test_non_dict_rejected(bad):
    with pytest.raises(room_policy.PolicyError):
        room_policy.validate(bad)


def test_unknown_capability_rejected():
    with pytest.raises(room_policy.PolicyError):
        room_policy.allows("open", "root:shell")
    assert room_policy.allows("open", "uploads:create")
    assert not room_policy.allows("view_only", "uploads:create")


def test_missing_file_reads_default(tmp_path):
    assert room_policy.load(tmp_path / room_policy.FILE_NAME) == "least_privilege"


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
    assert room_policy.load(path) == "least_privilege"
