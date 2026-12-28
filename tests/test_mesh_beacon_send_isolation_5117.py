"""One failing beacon send must not starve the other fan-out sends or leak shutdown (#5117)."""
from __future__ import annotations

from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_beacon as mb
import mesh_sim as ms
from mesh_ports import Datagram

A, B, C = "a" * 32, "b" * 32, "c" * 32


class FlakyTransport:
    """Records sends; raises for configured unicast targets / multicast."""

    address = "192.168.1.1"

    def __init__(self, bad=(), bad_multicast=False):
        self.bad, self.bad_multicast = set(bad), bad_multicast
        self.unicast, self.multicast, self.closed = [], 0, False

    def set_datagram_handler(self, handler):
        self.handler = handler

    def set_request_handler(self, handler): ...

    def send_multicast(self, payload):
        self.multicast += 1
        if self.bad_multicast:
            raise RuntimeError("multicast boom")

    def send_unicast(self, address, payload):
        if address in self.bad:
            raise RuntimeError("unicast boom")
        self.unicast.append(address)

    def request(self, address, payload, callback, timeout=3.0): ...

    def close(self):
        self.closed = True


def make(transport, seeds=()):
    clock = ms.SimClock()
    events = []
    beacon = mb.Beacon(clock=clock, transport=transport, rng=random.Random(1),
                       local=mb.LocalState(A, B, 1_700_000_000, 8801),
                       on_event=events.append, config=mb.BeaconConfig(seeds=seeds))
    return beacon, clock


def hear(beacon, clock, node, src):
    beacon._on_datagram(Datagram(src, mb.encode(mb.Message(
        "heartbeat", node * 32, node * 32, 1, 1, 1_700_000_000, 8801, "0123456789abcdef")),
        False))


def test_heartbeat_reaches_remaining_unicast_peers_after_one_send_fails():
    transport = FlakyTransport(bad={"192.168.1.2"})
    beacon, clock = make(transport)
    beacon.start()
    hear(beacon, clock, "c", "192.168.1.2")
    hear(beacon, clock, "d", "192.168.1.3")
    clock.advance(mb.UNICAST_AFTER_S + 0.5)   # both now need unicast beats
    transport.unicast.clear()
    before = beacon.stats.send_errors
    beacon._send_heartbeat()
    assert "192.168.1.3" in transport.unicast
    assert beacon.stats.send_errors - before == 1


def test_seed_contact_continues_past_a_failing_seed():
    transport = FlakyTransport(bad={"192.168.1.9"})
    beacon, _ = make(transport, seeds=("192.168.1.9", "192.168.1.10"))
    beacon._contact_seeds(force=True)
    assert transport.unicast == ["192.168.1.10"]


def test_close_releases_transport_and_timers_when_goodbye_send_fails():
    transport = FlakyTransport(bad_multicast=True)
    beacon, clock = make(transport)
    beacon.start()
    beacon.close()
    assert transport.closed
    assert not beacon._timers
