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


@pytest.mark.parametrize("fails", ["setup", "start", "login"])
def test_the_app_is_stopped_before_the_seeders_network_goes(monkeypatch, tmp_path, fails):
    """Otherwise a failed run could look for the seeder's address on the real network."""
    import headless_e2e
    order, root = [], tmp_path / "profile"
    (root / "config" / "cast-control").mkdir(parents=True)
    (root / "config" / "cast-control" / "config.json").write_text("{}", encoding="utf-8")

    class Swarm:
        digest = "a" * 40

        def __init__(self, *_):
            pass

        def __enter__(self):
            order.append("network up")
            return self

        def __exit__(self, *_):
            order.append("network gone")

        def sent(self):
            return 0

    class Sandbox:
        portal_port = 1

        def __init__(self):
            self.root = root

        def service_env(self, _port):
            return {}

        def close(self):
            order.append("profile closed")

    def login(_room):
        raise AssertionError("login returned 500")
    monkeypatch.setattr(swarm, "Swarm", Swarm)
    monkeypatch.setattr(swarm, "make_film", lambda path: path.write_bytes(b"film") and path)
    monkeypatch.setattr(headless_e2e, "Sandbox", Sandbox)
    monkeypatch.setattr(headless_e2e, "free_port", lambda: 1)
    monkeypatch.setattr(headless_e2e, "wait_for_socket", lambda *_: fails != "start")
    monkeypatch.setattr(headless_e2e, "stop_process", lambda _process: order.append("app stopped"))
    monkeypatch.setattr(headless_e2e.PortalClient, "login", login)
    monkeypatch.setattr(swarm.subprocess, "run", lambda args, **_: swarm.subprocess.CompletedProcess(
        args, 0, '{"isolation_verified": %s}' % ("false" if fails == "setup" else "true"), ""))
    monkeypatch.setattr(swarm.subprocess, "Popen", lambda *_, **__: order.append("app up") or object())
    with pytest.raises((swarm.LifecycleError, AssertionError)):
        swarm.acquire("/app", tmp_path)
    app = [] if fails == "setup" else ["app up", "app stopped"]
    assert order == ["network up", *app, "profile closed", "network gone"]
    assert not (tmp_path / "swarm").exists()


def test_the_seeders_address_leads_nowhere_once_the_link_is_gone(monkeypatch, tmp_path):
    film, calls = tmp_path / "film.mkv", []
    film.write_bytes(b"x")
    monkeypatch.setattr(swarm.subprocess, "run", lambda args, **_: calls.append(args) or swarm.subprocess.CompletedProcess(
        args, int("netns" in args and "add" in args), "", "refused"))
    with pytest.raises(swarm.LifecycleError, match="refused"), swarm.Swarm(tmp_path, film):
        pass
    assert list(calls[0]) == ["sudo", *f"ip route replace unreachable {swarm.SEEDER}/32 metric 4000".split()]
    assert not any("route" in args and "del" in args for args in calls)


def test_the_seeder_must_confirm_its_speed_and_its_end(monkeypatch, tmp_path):
    film, asked = tmp_path / "film.mkv", []
    film.write_bytes(b"x")
    seeder, state = swarm.Swarm(tmp_path, film), {"rate": "0", "answers": 2}

    def rpc(method, *params):
        asked.append(method)
        if method == "aria2.getGlobalOption":
            return {"max-overall-upload-limit": state["rate"]}
        if method == "aria2.getVersion":
            state["answers"] -= 1
            if not state["answers"]:
                raise swarm.LifecycleError("connection refused")
        return "OK"
    monkeypatch.setattr(seeder, "rpc", rpc)
    monkeypatch.setattr(swarm.time, "sleep", lambda _seconds: None)
    seeder.limit("0")
    with pytest.raises(swarm.LifecycleError, match="kept its speed"):
        seeder.limit("8192")
    seeder.seeder_leaves()
    assert asked[-3:] == ["aria2.forceShutdown", "aria2.getVersion", "aria2.getVersion"]
    state["answers"] = -1
    clock = iter(range(0, 100, 10))
    monkeypatch.setattr(swarm.time, "monotonic", lambda: next(clock))
    with pytest.raises(swarm.LifecycleError, match="did not leave"):
        seeder.seeder_leaves()
