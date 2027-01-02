"""Magnet downloads set themselves up, repair themselves and never loop (#10788)."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import link_auto
import link_setup
import link_tools
import portal_host_maintenance as hm
import pytest


class Provider:
    def __init__(self, computer):
        self.computer, self.kinds = computer, ("youtube", "magnet")
        self.tools, self.search_curl, self.probe = {"magnet": None}, "/usr/bin/curl", "/usr/bin/ffprobe"
        self.launcher = ""
        self.ready = computer.ready

    def capabilities(self):
        return {"magnet": self.ready}


class Computer:
    """What the room, the disk, the network and the attack test would answer."""

    def __init__(self):
        self.ready = self.passes = self.online = self.occupied = False
        self.absent, self.fetched, self.calls, self.now, self.files = ["aria2c"], [], [], 1000.0, "one"
        self.missing = []
        self.room = Provider(self)
        self.keeper = link_auto.Keeper(lambda: self.room, lambda: Provider(self), self.refresh,
                                       lambda: self.occupied, self.prepare)

    def refresh(self):
        self.calls.append("refresh")
        self.room = Provider(self)

    def prepare(self, _provider):
        self.calls.append("prepare")
        self.ready = self.passes
        return self.passes, "the home network was reachable"

    def fetch(self, names=(), cancelled=None):
        for name in list(self.absent):
            self.fetched.append(name)
            if not self.online:
                raise link_tools.FetchError("SmoothCast could not download aria2c. Check the internet connection.")
            self.absent.remove(name)

    def step(self):
        wait = self.keeper.step()
        self.now += wait
        return wait


@pytest.fixture
def computer(monkeypatch, tmp_path):
    made = Computer()
    monkeypatch.setattr(link_auto, "_state", {"state": "", "message": ""})
    monkeypatch.setattr(link_auto.sys, "platform", "linux")
    monkeypatch.setattr(link_auto.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(link_auto.link_ubuntu_limit, "namespace_block", lambda: "")
    monkeypatch.setattr(link_auto.paths, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(link_auto, "_files", lambda _provider: (made.files,))
    monkeypatch.setattr(link_auto.time, "monotonic", lambda: made.now)
    monkeypatch.setattr(link_tools, "fetch_missing", made.fetch)
    monkeypatch.setattr(link_tools, "missing", lambda: made.missing)
    monkeypatch.setattr(link_tools, "prune", lambda: made.calls.append("prune"))
    monkeypatch.setattr(link_tools, "to_prefer", lambda: [], raising=False)
    return made


def test_an_update_alone_turns_downloads_on(computer):
    computer.online = computer.passes = True
    assert computer.step() == link_auto.LOOK_AGAIN
    assert computer.fetched == ["aria2c"] and computer.calls == ["prepare", "refresh"]
    assert computer.room.ready and link_auto.status()["state"] == "ready"
    computer.step()
    assert computer.calls == ["prepare", "refresh", "prune"]  # a working worker is left alone


def test_without_internet_the_gaps_grow_and_the_room_is_not_touched(computer):
    attempts = []
    for _ in range(400):
        before = len(computer.fetched)
        now = computer.now
        computer.step()
        if len(computer.fetched) > before:
            attempts.append(now)
    gaps = [int(b - a) for a, b in zip(attempts, attempts[1:])]
    assert gaps[:5] == [60, 300, 1800, 7200, 21600] and set(gaps[4:]) == {21600}
    assert computer.calls == []
    state = link_auto.status()
    assert state["state"] == "failed" and "tries again by itself" in state["message"] and "internet" in state["message"]
    computer.online = computer.passes = True
    for _ in range(40):
        computer.step()
    assert computer.room.ready


def test_a_failed_safety_check_keeps_downloads_off_and_says_why(computer):
    computer.online = True
    computer.step()
    state = link_auto.status()
    assert not computer.room.ready and state["state"] == "failed"
    assert state["message"] == ("Magnet downloads are off: the safety check did not pass "
                                "(the home network was reachable). Search and casting still work.")
    for _ in range(20):
        computer.step()
    assert computer.calls.count("prepare") <= 5
    checks = computer.calls.count("prepare")
    computer.files, computer.passes = "two", True  # a program or the policy changed: no long wait
    computer.step()
    assert computer.calls.count("prepare") == checks + 1 and computer.room.ready


def test_a_worker_that_goes_missing_is_repaired(computer):
    computer.online = computer.passes = True
    computer.step()
    computer.ready, computer.absent = False, ["slirp4netns"]
    computer.step()
    assert computer.fetched == ["aria2c", "slirp4netns"] and computer.ready and computer.room.ready


def test_a_running_download_is_never_disturbed(computer):
    computer.online = computer.passes = computer.occupied = True
    assert computer.step() == link_auto.BUSY
    assert computer.calls == [] and computer.fetched == []


def test_missing_nft_or_ip_is_named_and_downloads_stay_off(computer):
    computer.online = computer.passes = True
    computer.missing = ["nft", "ip"]
    computer.step()
    state = link_auto.status()
    assert state["state"] == "failed" and computer.calls == [] and computer.fetched == []
    assert "has no nft or ip" in state["message"] and "nftables, iproute2" in state["message"]
    computer.missing = []
    computer.step()
    assert computer.room.ready


@pytest.mark.parametrize("reason", ["magnets off", "web only", "own launcher", "Ubuntu", "root", "not Linux"])
def test_every_existing_choice_and_limit_is_kept(computer, monkeypatch, reason):
    computer.online = computer.passes = True
    if reason == "magnets off":
        computer.room.kinds = ("youtube",)
    elif reason == "web only":
        link_auto.choose_http(True)
    elif reason == "own launcher":
        monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", "/opt/own")
    elif reason == "Ubuntu":
        monkeypatch.setattr(link_auto.link_ubuntu_limit, "namespace_block", lambda: "downloads")
    elif reason == "root":
        monkeypatch.setattr(link_auto.os, "geteuid", lambda: 0)
    else:
        monkeypatch.setattr(link_auto.sys, "platform", "win32")
    computer.step()
    assert computer.calls == [] and computer.fetched == [] and not computer.room.ready
    assert link_auto.status() == {"state": "", "message": link_auto.HTTP_CHOSEN if reason == "web only" else ""}
    if reason == "web only":
        link_auto.choose_http(False)
        computer.step()
        assert computer.room.ready


@pytest.fixture
def start(computer, monkeypatch):
    """prepare_room with a launcher that installs and a check that answers ``computer.passes``."""
    monkeypatch.setattr(link_tools, "to_fetch", lambda: computer.absent)
    installed = []
    monkeypatch.setattr(link_setup.link_provision, "install",
                        lambda *, peer=None: installed.append(peer) or (True, "/launcher"))
    monkeypatch.setattr(link_setup.link_provision, "default_launcher", lambda: "/launcher")
    monkeypatch.setattr(link_setup, "_qualify_builtin",
                        lambda _provider, _launcher, *, require_peer=False: (computer.passes or not require_peer, "why"))
    return lambda: (link_setup.prepare_room(Provider(computer))[0], installed)


def test_a_start_with_every_program_uses_the_peer_launcher_without_a_press(computer, start):
    computer.absent, computer.passes = [], True
    assert start() == (True, [True])


def test_a_start_keeps_search_and_youtube_when_downloads_cannot_work_yet(computer, start):
    assert start() == (True, [False])
    computer.absent = []
    assert start() == (True, [False, True, False])
    assert link_auto.status()["state"] == "failed"


def test_a_start_waits_for_our_slirp4netns_unless_a_worker_runs_with_the_systems(computer, start, monkeypatch):
    computer.absent, computer.passes = [], True
    monkeypatch.setattr(link_tools, "awaited", lambda: True, raising=False)
    monkeypatch.setattr(link_setup.link_provision, "is_peer_launcher", lambda _launcher: False)
    assert start() == (True, [False])  # search and YouTube work meanwhile
    monkeypatch.setattr(link_setup.link_provision, "is_peer_launcher", lambda _launcher: True)
    assert start() == (True, [False, True])


def test_no_message_shows_where_the_host_keeps_files(computer, monkeypatch):
    """Whatever the launcher, the attack test or the system answers, the account's name stays out of Settings."""
    home, data = "/home/some.body", "/home/some.body/.local/share/cast-control"
    logged = []
    monkeypatch.setattr(link_auto.error_log, "log", lambda text, **_kw: logged.append(text))
    answers = [f"could not write launcher: [Errno 13] Permission denied: '{data}/link sandbox'",
               f"launcher failed to start: [Errno 2] No such file or directory: \"{data}/x\"",
               f"launcher did not run the probe (exit 1); {home}/.config/link-sandbox: not found",
               f"probe ({data}/link-tools/aria2c) failed"]
    computer.online = True
    shown = []
    for number, answer in enumerate(answers):
        computer.files = str(number)  # something changed, so it tries again at once
        monkeypatch.setattr(computer.keeper, "_prepare", lambda _provider, answer=answer: (False, answer))
        computer.step()
        shown.append(link_auto.status()["message"])
    monkeypatch.setattr(hm, "_link", {"state": "idle", "message": ""})
    monkeypatch.setattr(link_setup, "start_setup", lambda done, **_kw: done(False, answers[0]))
    monkeypatch.setattr(link_setup.link_provision, "unsupported_reason", lambda **_kw: "")
    assert hm.start_link_setup(peer=True)["ok"]
    shown.append(hm._link["message"])
    for state in ("preparing", "ready", "failed"):
        link_auto.say(state, f"{state}: {data}")
        shown.append(link_auto.status()["message"])
    assert all(shown) and not [text for text in shown if "some.body" in text or "/home" in text or "cast-control" in text]
    assert "Permission denied" in shown[0] and any(data in text for text in logged)
    assert link_auto.without_paths("Settings and/or https://example.test/a 1/2") == "Settings and/or https://example.test/a 1/2"


@pytest.mark.parametrize("peer", [True, None])
def test_check_again_on_a_slow_connection_does_not_hold_up_search_and_youtube(monkeypatch, peer):
    free = []

    def slow(_names):
        room = threading.Thread(target=lambda: free.append(link_setup._LOCK.acquire(timeout=5) and not link_setup._LOCK.release()))
        room.start()
        room.join(10)
        raise link_tools.FetchError("still no connection")
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(link_setup.link_ubuntu_limit, "namespace_block", lambda: "")
    monkeypatch.setattr(link_tools, "fetch_missing", slow)
    assert link_setup.setup_and_qualify(peer=peer) == (False, "still no connection") and free == [True]


def test_settings_show_what_smoothcast_does_by_itself(monkeypatch):
    import link_provision
    import link_ubuntu_limit
    monkeypatch.setattr(link_ubuntu_limit, "namespace_block", lambda: "")
    monkeypatch.setattr(link_provision, "unsupported_reason", lambda: "")
    monkeypatch.setattr(hm, "_link", {"state": "ok", "message": "An earlier press."})
    monkeypatch.setattr(link_auto, "_state", {"state": "failed", "message": "Magnet downloads are off: why."})
    assert hm.link_setup_status()["message"] == "Magnet downloads are off: why."
    monkeypatch.setattr(link_auto, "_state", {"state": "ready", "message": ""})
    assert hm.link_setup_status()["message"] == "An earlier press."
    button = hm.__file__ and open(hm.__file__, encoding="utf-8").read()
    assert 'id="hostPeerSetup" type="button" class="secondary">Check again</button>' in button


def test_room_maintenance_gets_the_provider_it_needs():
    assert link_auto.start(SimpleNamespace(provider=None), None, None) is None  # tests never start real setup
