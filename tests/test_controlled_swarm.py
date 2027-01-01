"""The torrent and tracker of the hosted swarm check are what the app accepts (#10498)."""
import ipaddress
from pathlib import Path
import sys

import pytest

import link_acquisition
import tracker_book

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts" / part) for part in ("ci", "")]
import controlled_swarm as swarm
import link_sandbox_peer


def test_the_app_accepts_the_torrent_and_the_shipped_filter_decides_both_peers():
    data = b"film" * 50000
    raw, digest = swarm.torrent("film.mkv", data)
    picked = link_acquisition.inspect_torrent(raw, digest)
    assert picked.size == len(data) and str(picked.relative) == "film.mkv"
    url = f"http://{swarm.SEEDER}:{swarm.TRACKER_PORT}/announce"
    assert tracker_book.canonical(url) == url
    denied = [ipaddress.IPv4Network(net) for net in link_sandbox_peer.DENIED]
    assert not any(ipaddress.IPv4Address(swarm.SEEDER) in net for net in denied)
    assert any(ipaddress.IPv4Address(swarm.FAR) in net for net in denied)
    assert swarm.announce_reply().startswith(b"d8:intervali60e5:peers12:") and swarm.announce_reply().endswith(b"e")


def test_a_failed_start_removes_the_namespace(monkeypatch, tmp_path):
    film, calls = tmp_path / "film.mkv", []
    film.write_bytes(b"x" * 100)
    monkeypatch.setattr(swarm.subprocess, "run", lambda args, **_: calls.append(args) or swarm.subprocess.CompletedProcess(
        args, int("route" in args), "", "refused"))
    with pytest.raises(swarm.LifecycleError, match="refused"), swarm.Swarm(tmp_path, film):
        pass
    assert ["sudo", "ip", "netns", "del", swarm.NETNS] == calls[-1]
