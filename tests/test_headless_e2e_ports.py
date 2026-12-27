"""The headless harness must give each daemon a port nothing else can take first (#8893)."""
import random
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import headless_e2e as e2e


def test_ports_stay_below_every_ephemeral_range():
    # Run 51417658796: a bind(0) port (39755) was taken before the daemon bound it,
    # the portal moved to another port and the harness waited on the old one.
    assert all(e2e.PORT_RANGE[0] <= e2e.free_port() < e2e.PORT_RANGE[1] <= 32768
               for _ in range(20))


def test_a_port_is_never_handed_out_twice(monkeypatch):
    monkeypatch.setattr(e2e, "_handed_out", set())
    monkeypatch.setattr(socket.socket, "bind", lambda self, *_: None)  # no real port is touched
    monkeypatch.setattr(random.SystemRandom, "randrange", lambda self, *_: next(picks))
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    first = e2e._port_slice().start
    picks = iter([first, first, first + 1])

    assert [e2e.free_port(), e2e.free_port()] == [first, first + 1]


def test_xdist_workers_draw_from_disjoint_slices(monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKER_COUNT", "8")
    slices = []
    for worker in range(8):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", f"gw{worker}")
        slices.append(e2e._port_slice())

    ports = [port for part in slices for port in part]
    assert len(ports) == len(set(ports)) > 0
    assert e2e.PORT_RANGE[0] <= min(ports) and max(ports) < e2e.PORT_RANGE[1]


def test_a_replacement_worker_stays_in_range_with_its_own_slice(monkeypatch):
    # xdist numbers the replacement for a crashed worker past the count: gw4 of 4.
    monkeypatch.setenv("PYTEST_XDIST_WORKER_COUNT", "4")

    def slice_of(worker):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", f"gw{worker}")
        return e2e._port_slice()

    original = {port for worker in range(4) for port in slice_of(worker)}
    for worker in (4, 1000):
        part = slice_of(worker)
        assert e2e.PORT_RANGE[0] <= part.start < part.stop <= e2e.PORT_RANGE[1]
    assert original.isdisjoint(slice_of(4))
