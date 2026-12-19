"""Hardware-free Apple/AirPlay boundary simulation (#5121, slice 1).

Fixture profiles stand in for Apple TV, iPhone, iPad and macOS peers. They run
through the real production discovery and manual-target code only. Results are
simulated contract behaviour, not evidence of AirPlay support or of physical
Apple compatibility: no AirPlay adapter exists, so none is implied.
"""
from types import SimpleNamespace

import pytest

import cast_contract
import headless_discovery as hd
import headless_owner

# Simulated advertisements: (model, address as an Apple peer would present it)
APPLE_PROFILES = {
    "apple_tv": SimpleNamespace(name="Living Room", model="AppleTV14,1", host="192.168.1.50", port=7000,
                                service="_airplay._tcp"),
    "iphone": SimpleNamespace(name="Phone", model="iPhone15,2", host="192.168.1.51", port=49152,
                              service="_airplay._tcp"),
    "ipad": SimpleNamespace(name="Pad", model="iPad13,1", host="192.168.1.52", port=49153,
                            service="_companion-link._tcp"),
    "mac": SimpleNamespace(name="Studio Mac", model="Mac14,2", host="192.168.1.53", port=7000,
                           service="_airplay._tcp"),
}
TV = cast_contract.Device("Kitchen", "192.168.1.20", 8009, "Chromecast", "Google", "u-1")


class FakePort:
    def __init__(self, address):
        self.name = address


def _directory(source):
    ports, saved = [], []

    def factory(address):
        ports.append(address)
        return FakePort(address)

    def run(work, done, failed, domain=""):
        try:
            result = work()
        except Exception as exc:  # noqa: BLE001
            failed(str(exc))
            return
        done(result)

    d = hd.ReceiverDirectory(headless_owner.HeadlessOwner(), {"device": "", "device_uuid": ""},
                             lambda cfg: saved.append(dict(cfg)), scan_source=source,
                             port_factory=factory, run=run)
    return d, ports, saved


@pytest.mark.parametrize("profile", sorted(APPLE_PROFILES))
def test_apple_advertisement_is_never_a_cast_or_dlna_row_and_causes_no_receiver_action(profile):
    d, ports, saved = _directory(lambda: ([TV], []))
    d.refresh()
    before = d.rows()
    # An AirPlay-style record leaking into either protocol list is a failed scan.
    for lists in (([APPLE_PROFILES[profile]], []), ([TV], [APPLE_PROFILES[profile]])):
        d._source = lambda lists=lists: lists
        d.refresh()
        assert not d.scan_busy
        assert d.rows() == before
    assert ports == [] and saved == []


@pytest.mark.parametrize("profile", sorted(APPLE_PROFILES))
@pytest.mark.parametrize("address", [
    "airplay://{host}", "{host}:7000", "{model}.local", "[fe80::1]", "169.254.10.4", "8.8.8.8",
    "224.0.0.251", "",
])
def test_manual_target_refuses_non_cast_apple_forms(profile, address):
    p = APPLE_PROFILES[profile]
    with pytest.raises(ValueError):
        cast_contract.validate_manual_target(address.format(host=p.host, model=p.model))


def test_private_lan_ipv4_of_an_apple_peer_is_only_validated_not_probed(monkeypatch):
    import socket

    def boom(*a, **k):
        raise AssertionError("validation must not touch the network")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    for p in APPLE_PROFILES.values():
        assert cast_contract.validate_manual_target(p.host) == p.host
