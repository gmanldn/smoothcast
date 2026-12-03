"""Cross-machine integration lease and resource back-off (#2313). Local git only, no network."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def clones(tmp_path, monkeypatch):
    """Two machines (clones) that share one bare origin."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    machines = []
    for name in ("a", "b"):
        work = tmp_path / name
        _git(tmp_path, "clone", "-q", str(origin), str(work))
        machines.append(work)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    return machines


def test_only_one_machine_holds_the_lease_until_it_expires(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000, ttl=120)
    monkeypatch.chdir(b)
    assert not q.lease_acquire("host-b:2", now=1050, ttl=120)       # still held by a
    assert q.lease_acquire("host-b:2", now=1200, ttl=120)           # a went silent: expired
    monkeypatch.chdir(a)
    assert not q.lease_acquire("host-a:1", now=1210, ttl=120)       # b now holds it


def test_holder_renews_and_release_hands_over_immediately(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000, ttl=120)
    assert q.lease_acquire("host-a:1", now=1060, ttl=120)           # renewal by the holder
    q.lease_release("host-a:1", now=1061)
    monkeypatch.chdir(b)
    assert q.lease_acquire("host-b:2", now=1062, ttl=120)           # no waiting for expiry


def test_release_by_a_non_holder_changes_nothing(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000, ttl=120)
    monkeypatch.chdir(b)
    q.lease_release("host-b:2", now=1001)
    assert not q.lease_acquire("host-b:2", now=1002, ttl=120)


def test_a_racing_machine_loses_the_compare_and_swap(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000, ttl=120)
    monkeypatch.chdir(b)
    stale_sha, stale = q.lease_read()
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1050, ttl=120)           # moves the ref on
    monkeypatch.chdir(b)
    monkeypatch.setattr(q, "lease_read", lambda: (stale_sha, {"holder": "x", "expires": 0}))
    assert not q.lease_acquire("host-b:2", now=1060, ttl=120)       # lease-fenced push refused


def test_pressure_skips_on_low_memory_high_load_or_disk(tmp_path):
    ok_mem = tmp_path / "ok"
    ok_mem.write_text("MemAvailable:    4096000 kB\n")
    low_mem = tmp_path / "low"
    low_mem.write_text("MemAvailable:     100000 kB\n")
    calm, busy = (lambda: (0.1, 0, 0)), (lambda: (50.0, 0, 0))
    big, small = (lambda p: type("U", (), {"free": 10 * 1024**3})), (lambda p: type("U", (), {"free": 10 * 1024**2}))
    assert q.pressure(str(ok_mem), calm, big) == ""
    assert "memory" in q.pressure(str(low_mem), calm, big)
    assert "CPU" in q.pressure(str(ok_mem), busy, big)
    assert "disk" in q.pressure(str(ok_mem), calm, small)
    assert q.pressure(str(tmp_path / "missing"), calm, big) == ""  # no probe, no false alarm
