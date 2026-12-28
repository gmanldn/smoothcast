"""The room names the bound TV, not its address, wherever a name is known (#8949)."""
import cast_contract
import headless_owner
import headless_portal as hp

TV = cast_contract.Device("Google TV", "192.168.0.31", 8009, "Google TV", "Google", "u-1")
ADDRESS = "192.168.0.31:8009"


class Port:
    def __init__(self, name):
        self.name = name

    def load(self, media):
        return True

    def pause(self): return True
    def resume(self): return True
    def stop(self): return True
    def seek(self, position): return True
    def set_volume(self, level): return True
    def close(self): pass

    def view(self):
        return {"host": "192.168.0.31", "state": "IDLE", "has_info": True, "active": False}


def room(cfg, devices=()):
    host = hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg=cfg, save=lambda c: None,
                                 port_factory=Port, scan_source=lambda: (list(devices), []))
    host.owner.switch_idle(Port(ADDRESS), lambda previous: None)
    return host


def test_a_discovered_tv_is_named_in_status_and_in_the_cast_confirmation(monkeypatch):
    host = room({"device": "Google TV", "device_uuid": "u-1"}, [TV])
    monkeypatch.setattr(host.receivers, "_cast", [TV])
    assert host.status()["receiver"] == "Google TV"
    assert host._portal_upload_target()["receiver"] == "Google TV"
    assert host.owner.snapshot()["receiver"] == ADDRESS


def test_the_saved_name_covers_the_gap_before_the_first_scan():
    host = room({"device": "Google TV", "device_uuid": "u-1"})
    assert host.status()["receiver"] == "Google TV"


def test_an_unnamed_manual_target_falls_back_to_its_address():
    host = room({"device": "192.168.0.31", "device_uuid": ""})
    assert host.status()["receiver"] == ADDRESS


def test_the_cast_confirmation_identity_does_not_change_when_discovery_names_the_tv(monkeypatch):
    host = room({"device": "192.168.0.31", "device_uuid": ""})
    before = host._portal_upload_target()
    monkeypatch.setattr(host.receivers, "_cast", [TV])
    after = host._portal_upload_target()
    assert (before["receiver"], after["receiver"]) == (ADDRESS, "Google TV")
    assert before["target_id"] == after["target_id"]


def test_only_the_bound_address_is_renamed(monkeypatch):
    host = room({"device": "", "device_uuid": ""}, [TV])
    monkeypatch.setattr(host.receivers, "_cast", [TV])
    assert host.receivers.relabel({"receiver": ADDRESS, "app": "x"}) == {"receiver": "Google TV", "app": "x"}
    assert host.receivers.relabel({"receiver": "Kitchen"}) == {"receiver": "Kitchen"}
    assert host.receivers.relabel(None) is None


def test_a_name_saved_without_a_uuid_matches_the_header_pill():
    status = room({"device": "Bedroom TV", "device_uuid": ""}).status()
    assert status["receiver"] == status["receiver_default"]["name"] == "Bedroom TV"
