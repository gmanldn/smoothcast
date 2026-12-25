"""The headless harness must give each daemon a port nothing else can take first (#8893)."""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import headless_e2e as e2e  # noqa: E402


def test_ports_stay_below_every_ephemeral_range():
    # Run 51417658796: a bind(0) port (39755) was taken before the daemon bound it,
    # the portal moved to another port and the harness waited on the old one.
    assert all(e2e.PORT_RANGE[0] <= e2e.free_port() < e2e.PORT_RANGE[1] <= 32768
               for _ in range(20))


def test_a_port_is_never_handed_out_twice(monkeypatch):
    monkeypatch.setattr(e2e, "_handed_out", set())
    picks = iter([21000, 21000, 21001])
    monkeypatch.setattr(random.SystemRandom, "randrange", lambda self, *_: next(picks))
    monkeypatch.delenv("PYTEST_XDIST_WORKER_COUNT", raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)

    assert [e2e.free_port(), e2e.free_port()] == [21000, 21001]


def test_xdist_workers_draw_from_disjoint_slices(monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKER_COUNT", "8")
    slices = []
    for worker in range(8):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", f"gw{worker}")
        slices.append(e2e._port_slice())

    ports = [port for part in slices for port in part]
    assert len(ports) == len(set(ports)) > 0
    assert e2e.PORT_RANGE[0] <= min(ports) and max(ports) < e2e.PORT_RANGE[1]
