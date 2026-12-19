"""CI 2: real remote CAS transfer, with no product publication."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test",
                           "-c", "user.email=test@example.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def hosts(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    a, b, c = (tmp_path / n for n in ("a", "b", "c"))
    git(tmp_path, "clone", "-q", str(origin), str(a))
    git(a, "checkout", "-qb", "develop")
    git(a, "commit", "--allow-empty", "-qm", "base")
    git(a, "push", "-q", "origin", "develop")
    base = git(a, "rev-parse", "HEAD")
    for host in (b, c):
        git(tmp_path, "clone", "-q", "-b", "develop", str(origin), str(host))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000)
    return origin, a, b, c, base


def test_transfer_reserves_lease_for_exact_recipient(hosts, monkeypatch):
    origin, a, b, c, base = hosts
    transferred = q.lease_transfer("host-a:1", "release-b:2", base, now=1005)
    assert q.lease_read() == (transferred, {"holder": "release-b:2", "expires": 1120})
    assert not q.lease_acquire("host-a:1", now=1006)
    monkeypatch.chdir(c)
    assert not q.lease_acquire("host-c:3", now=1007)
    monkeypatch.chdir(b)
    assert q.lease_acquire("release-b:2", now=1008)
    assert q.remote_base() == base
    q.lease_release("release-b:2", now=1009)
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1010)
    assert git(origin, "rev-parse", "develop") == base


@pytest.mark.parametrize("holder,recipient,now,reason", [
    ("host-c:3", "release-b:2", 1005, "current holder"),
    ("host-a:1", "release-b:2", 1040, "sufficient"),
    ("host-a:1", "release-b:2", 1121, "current holder"),
    ("host-a:1", "host-a:1", 1005, "identities"),
    ("host-a:1", "", 1005, "identities"),
    ("host-a:1", "bad\nname", 1005, "identities"),
])
def test_invalid_transfer_never_changes_lease(hosts, holder, recipient, now, reason):
    _, _, _, _, base = hosts
    before = q.lease_read()
    with pytest.raises(q.Refused, match=reason):
        q.lease_transfer(holder, recipient, base, now=now)
    assert q.lease_read() == before


def test_transfer_refuses_moved_develop(hosts):
    _, a, _, _, base = hosts
    before = q.lease_read()
    git(a, "commit", "--allow-empty", "-qm", "newer work")
    git(a, "push", "-q", "origin", "develop")
    with pytest.raises(q.StaleBase):
        q.lease_transfer("host-a:1", "release-b:2", base, now=1005)
    assert q.lease_read() == before


def test_stale_cas_cannot_overwrite_new_holder(hosts, monkeypatch):
    _, a, b, _, base = hosts
    stale = q.lease_read()
    monkeypatch.chdir(b)
    assert q.lease_acquire("host-b:2", now=1121)
    monkeypatch.chdir(a)
    monkeypatch.setattr(q, "lease_read", lambda: stale)
    with pytest.raises(q.MutationUncertain, match="unconfirmed"):
        q.lease_transfer("host-a:1", "release-b:2", base, now=1005)


def test_lost_ack_does_not_retry_or_restore_lease(hosts, monkeypatch):
    _, _, _, _, base = hosts
    actual = q.git
    pushes = []

    def transport(*args, **kwargs):
        result = actual(*args, **kwargs)
        if args[0] == "push":
            pushes.append(args)
            raise q.Refused("lost acknowledgement")
        return result

    monkeypatch.setattr(q, "git", transport)
    with pytest.raises(q.MutationUncertain):
        q.lease_transfer("host-a:1", "release-b:2", base, now=1005)
    assert len(pushes) == 1
    assert q.lease_read()[1]["holder"] == "release-b:2"


def test_moved_base_after_cas_never_returns_success(hosts, monkeypatch):
    _, a, _, _, base = hosts
    real = q.git

    def transport(*args, **kwargs):
        result = real(*args, **kwargs)
        if args[0] == "push":
            git(a, "commit", "--allow-empty", "-qm", "external mutation")
            git(a, "push", "-q", "origin", "develop")
        return result

    monkeypatch.setattr(q, "git", transport)
    with pytest.raises(q.MutationUncertain, match="develop moved"):
        q.lease_transfer("host-a:1", "release-b:2", base, now=1005)
    assert q.lease_read()[1]["holder"] == "release-b:2"


@pytest.mark.parametrize("message", [
    "not json",
    '{"holder":"host-a:1","expires":"0"}',
    '{"holder":"host-a:1","expires":false}',
    '{"holder":"host-a:1","expires":1120,"expires":0}',
])
def test_malformed_remote_lease_is_preserved(hosts, monkeypatch, message):
    origin, a, b, c, base = hosts
    old, _ = q.lease_read()
    malformed = git(a, "commit-tree", q.EMPTY_TREE, "-m", message)
    git(a, "push", "-q", f"--force-with-lease={q.LEASE_REF}:{old}",
        "origin", f"{malformed}:{q.LEASE_REF}")
    monkeypatch.chdir(b)
    assert q.lease_read() == (malformed, None)
    assert not q.lease_acquire("host-b:2", now=1121)
    q.lease_release("host-a:1", now=1121)
    with pytest.raises(q.LeaseLost):
        q.lease_transfer("host-a:1", "promotion:request", base, now=1121)
    monkeypatch.chdir(c)
    assert not q.lease_acquire("host-c:3", now=1122)
    assert git(origin, "rev-parse", q.LEASE_REF) == malformed
    assert git(origin, "rev-parse", "develop") == base
