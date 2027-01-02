"""Our own download programs on a source install: one checked copy, or none (#10788)."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import io
import lzma
import os
import socket
import sys
import threading
import time
from types import SimpleNamespace

import link_auto
import link_diagnostics
import link_provision
import link_tools
import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux programs")
REAL_ROW = link_tools._row  # before conftest.py takes our programs away
PROGRAM = b"\x7fELF our program" * 400


def row(content=PROGRAM, version="1.0"):
    packed = lzma.compress(content)
    return {"version": version, "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
            "packed_size": len(packed), "packed_sha256": hashlib.sha256(packed).hexdigest()}


@pytest.fixture
def computer(monkeypatch, tmp_path):
    """No program installed; ours are offered. Returns the changeable list and the answers by address."""
    listed = {"commit": "c" * 40, "programs": {"x86_64": {name: row() for name in link_tools.OWN}}}
    web = {"body": lzma.compress(PROGRAM), "asked": []}

    def opener(url, _timeout):
        web["asked"].append(url)
        if isinstance(web["body"], Exception):
            raise web["body"]
        return io.BytesIO(web["body"])

    monkeypatch.setattr(link_tools, "_row", REAL_ROW)
    monkeypatch.setattr(link_tools, "_list", lambda: listed)
    monkeypatch.setattr(link_tools.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(link_tools, "root", lambda: tmp_path / "data" / "link-tools")
    monkeypatch.setattr(link_tools, "ADMIN_DIRS", ())
    monkeypatch.setattr(link_provision, "_ADMIN_DIRS", ())
    monkeypatch.setattr(link_tools.shutil, "which", lambda _name: None)
    monkeypatch.setattr(link_tools, "_checked", {})
    monkeypatch.setattr(link_tools, "_not_fetched", set(), raising=False)
    monkeypatch.setattr(link_tools.frozen_runtime, "is_frozen", lambda: False)
    return listed, web, opener


def test_a_missing_program_is_fetched_once_checked_and_kept_unchangeable(computer):
    _, web, opener = computer
    assert link_tools.to_fetch() == list(link_tools.OWN) and link_tools.missing() == ["unshare", "nft", "ip"]
    path = link_tools.fetch("aria2c", opener=opener)
    assert web["asked"] == [f"https://raw.githubusercontent.com/gmanldn/smoothcast/{'c' * 40}/x86_64/aria2c.xz"]
    assert path.endswith("/aria2c") and open(path, "rb").read() == PROGRAM
    assert os.stat(path).st_mode & 0o777 == 0o500 and os.stat(os.path.dirname(path)).st_mode & 0o077 == 0
    assert link_tools.fetch("aria2c", opener=opener) == path == link_tools.find("aria2c") and len(web["asked"]) == 1
    assert link_tools.own_words("aria2c", "bwrap") == ["--own", f"aria2c={row()['sha256']}={path}"]


@pytest.mark.parametrize("body", [lzma.compress(PROGRAM)[:-9], lzma.compress(PROGRAM) + b"x", lzma.compress(b"other"),
                                  b"<html>", b"", OSError("offline")],
                         ids=["cut short", "longer", "another file", "a web page", "nothing", "offline"])
def test_anything_but_the_exact_file_leaves_nothing_behind(computer, body):
    _, web, opener = computer
    web["body"] = body
    with pytest.raises(link_tools.FetchError):
        link_tools.fetch("aria2c", opener=opener)
    assert link_tools.find("aria2c") is None
    assert [path for path in link_tools.root().rglob("*") if path.is_file()] == []


def test_a_packed_file_that_grows_past_its_size_is_refused(computer):
    listed, web, opener = computer
    bomb = lzma.compress(b"\0" * 5_000_000)
    listed["programs"]["x86_64"]["aria2c"].update(packed_size=len(bomb), packed_sha256=hashlib.sha256(bomb).hexdigest())
    web["body"] = bomb
    with pytest.raises(link_tools.FetchError, match="not the expected file"):
        link_tools.fetch("aria2c", opener=opener)


def test_a_copy_that_was_changed_or_can_be_changed_is_not_used_and_is_replaced(computer):
    _, _, opener = computer
    path = link_tools.fetch("aria2c", opener=opener)
    os.chmod(path, 0o720)
    assert link_tools.own("aria2c") is None
    os.chmod(path, 0o700)
    with open(path, "r+b") as handle:
        handle.write(b"evil")
    assert link_tools.own("aria2c") is None and link_tools.own_words("aria2c") == []
    assert open(link_tools.fetch("aria2c", opener=opener), "rb").read() == PROGRAM


def test_the_systems_program_comes_first(computer, monkeypatch):
    link_tools.fetch("aria2c", opener=computer[2])
    monkeypatch.setattr(link_tools.shutil, "which", lambda name: "/usr/bin/" + name)
    assert link_tools.find("aria2c") == "/usr/bin/aria2c"
    assert link_tools.own_words("aria2c") == [] and link_tools.to_fetch() == []


def test_packages_other_systems_and_other_processors_are_offered_nothing(computer, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(link_tools.frozen_runtime, "is_frozen", lambda: True)
        assert not link_tools.offered("aria2c")
    with monkeypatch.context() as patch:
        patch.setattr(link_tools.platform, "machine", lambda: "riscv64")
        assert not link_tools.offered("aria2c")
    monkeypatch.setattr(link_tools.sys, "platform", "darwin")
    assert not link_tools.offered("aria2c")
    with pytest.raises(link_tools.FetchError):
        link_tools.fetch("aria2c", opener=computer[2])


def test_old_versions_go_except_the_one_a_rollback_needs(computer):
    listed, web, opener = computer
    for number in range(4):
        content = PROGRAM + bytes([number])
        listed["programs"]["x86_64"]["aria2c"] = row(content, f"1.{number}")
        web["body"] = lzma.compress(content)
        path = link_tools.fetch("aria2c", opener=opener)
        os.utime(os.path.dirname(path), (time.time() - 100 + number,) * 2)
    link_tools.prune()
    assert sorted(folder.name.split("-")[1] for folder in link_tools.root().iterdir()) == ["1.2", "1.3"]


def test_too_little_disk_space_is_said_plainly(computer, monkeypatch):
    monkeypatch.setattr(link_tools.shutil, "disk_usage", lambda _path: type("Disk", (), {"free": 1000}))
    with pytest.raises(link_tools.FetchError, match="free disk space"):
        link_tools.fetch("aria2c", opener=computer[2])
    assert computer[1]["asked"] == []


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 0)() == 0, reason="root may write everywhere")
def test_a_folder_that_cannot_be_used_is_said_plainly_and_its_path_only_logged(computer, tmp_path, monkeypatch):
    _, web, opener = computer
    logged = []
    monkeypatch.setattr(link_tools.error_log, "log", lambda text, **_kw: logged.append(text))
    (tmp_path / "data").mkdir(mode=0o500)
    with pytest.raises(link_tools.FetchError) as caught:
        link_tools.fetch("aria2c", opener=opener)
    assert "data folder" in str(caught.value) and "permissions" in str(caught.value)
    assert str(tmp_path) not in str(caught.value) and str(link_tools.root()) in logged[0]
    assert "internet" not in str(caught.value) and web["asked"] == []
    (tmp_path / "data").chmod(0o700)
    assert link_tools.fetch("aria2c", opener=opener)


def test_a_disk_that_fills_up_while_saving_is_not_blamed_on_the_internet(computer, monkeypatch):
    def full(*_args):
        raise OSError(errno.ENOSPC, "No space left on device")
    with monkeypatch.context() as patch:
        patch.setattr(link_tools.store.os, "write", full)
        with pytest.raises(link_tools.FetchError, match="free disk space"):
            link_tools.fetch("aria2c", opener=computer[2])
    assert [path for path in link_tools.root().rglob("*") if path.is_file()] == []
    assert link_tools.fetch("aria2c", opener=computer[2])  # and it works once there is room


def test_a_second_smoothcast_at_the_same_moment_does_no_harm(computer, monkeypatch):
    """The other one fetches, starts and tidies up while our own download is still under way."""
    _, web, opener = computer
    seen = []

    def slow(url, timeout):
        with monkeypatch.context() as patch:
            patch.setattr(link_tools, "_fetching", contextlib.nullcontext())  # the lock of another process
            theirs = link_tools.fetch("aria2c", opener=opener)
            link_tools.prune()
        seen.append((theirs, open(theirs, "rb")))  # their program runs from here on
        return opener(url, timeout)
    path = link_tools.fetch("aria2c", opener=slow)
    theirs, running = seen[0]
    with running:
        assert theirs == path and running.read() == PROGRAM == open(path, "rb").read()
    assert link_tools.own("aria2c") == path and len(web["asked"]) == 2
    assert [file.name for file in link_tools.root().rglob("*") if file.is_file()] == ["aria2c"]


def test_an_update_at_the_same_moment_keeps_both_versions(computer):
    """The old build still runs while the new one fetches another version, and each of them tidies up."""
    listed, web, opener = computer
    versions = {"1.0": row(), "2.0": row(PROGRAM + b"2", "2.0")}
    for version, body in (("1.0", PROGRAM), ("2.0", PROGRAM + b"2"), ("1.0", PROGRAM)):
        listed["programs"]["x86_64"]["aria2c"], web["body"] = versions[version], lzma.compress(body)
        assert open(link_tools.fetch("aria2c", opener=opener), "rb").read() == body
        link_tools.prune()
    assert len(web["asked"]) == 2  # going back fetched nothing


def test_a_rebuild_of_the_same_version_replaces_the_installed_copy_by_itself(computer):
    """Only the SHA-256 changes, as when a library inside the program is updated (#10861)."""
    listed, web, opener = computer
    programs, builds = listed["programs"]["x86_64"], [PROGRAM + bytes([number]) for number in range(3)]
    paths = []
    for number, content in enumerate(builds):
        programs["slirp4netns"], web["body"] = row(content), lzma.compress(content)
        assert link_tools.own("slirp4netns") is None  # the older build is there, and is refused
        assert link_tools.own_words("slirp4netns") == [] and "slirp4netns" in link_tools.to_fetch()
        paths.append(link_tools.fetch("slirp4netns", opener=opener))
        os.utime(os.path.dirname(paths[-1]), (time.time() - 100 + number,) * 2)
        assert link_tools.own("slirp4netns") == paths[-1] and open(paths[-1], "rb").read() == content
        assert link_tools.own_words("slirp4netns")[1].endswith("=" + paths[-1])
        link_tools.prune()
    assert [os.path.exists(path) for path in paths] == [False, True, True]
    programs["slirp4netns"] = row(builds[1])  # an update is rolled back: that build's own list counts again
    assert link_tools.own("slirp4netns") == paths[1] and len(web["asked"]) == 3


def test_the_start_file_names_our_copies_and_follows_their_version(computer, monkeypatch, tmp_path):
    listed, web, opener = computer
    wrapper = tmp_path / "config" / "link-sandbox"
    monkeypatch.setattr(link_provision, "wrapper_path", lambda: wrapper)
    monkeypatch.setattr(link_provision.link_ubuntu_limit, "namespace_block", lambda: "")
    monkeypatch.setattr(link_provision.link_ubuntu_limit, "helper", lambda *, peer: None)
    monkeypatch.setattr(link_provision.os, "geteuid", lambda: os.getuid() or 1000)
    system = tmp_path / "system"
    system.write_bytes(b"tool")
    monkeypatch.setattr(link_tools.shutil, "which", lambda name: str(system) if name in ("unshare", "nft", "ip") else None)
    assert link_provision.unsupported_reason(peer=True) == ""  # SmoothCast can bring the rest
    with monkeypatch.context() as patch:  # ours would not start there either
        patch.setattr(link_provision.link_ubuntu_limit, "namespace_block", lambda: "downloads")
        assert "install bubblewrap" in link_provision.unsupported_reason()
    assert link_provision.install(peer=True)[0] is False and not wrapper.exists()
    for name in link_tools.OWN:
        link_tools.fetch(name, opener=opener)
    assert link_provision.install(peer=True) == (True, str(wrapper))
    text = wrapper.read_text()
    assert [text.count(f"{name}={row()['sha256']}=") for name in link_tools.OWN] == [1, 1, 1]
    assert link_provision.is_peer_launcher(str(wrapper)) and link_diagnostics.download_tools_notice() == ""
    os.unlink(link_tools.own("slirp4netns"))
    assert link_provision.default_launcher() == ""
    content = PROGRAM + b"2"
    listed["programs"]["x86_64"]["slirp4netns"] = row(content, "1.1")
    web["body"] = lzma.compress(content)
    link_tools.fetch("slirp4netns", opener=opener)
    assert link_provision.default_launcher() == ""  # a new version has to pass the attack test again
    assert link_provision.install() == (True, str(wrapper)) and wrapper.read_text() != text


@pytest.fixture
def site(monkeypatch):
    """A server on this computer in the place of the real one. Returns the changeable reply and the requests."""
    import catalogue_https
    listener, told = socket.create_server(("127.0.0.1", 0)), {"reply": b"", "asked": []}

    def serve():
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            with client:
                told["asked"].append(client.recv(4096).split(b"\r\n", 1)[0].decode())
                client.sendall(told["reply"])

    def connect(self):
        told["host"] = self.host
        self.sock = socket.create_connection(listener.getsockname(), timeout=5)
    monkeypatch.setattr(catalogue_https._PinnedHTTPS, "connect", connect)
    threading.Thread(target=serve, daemon=True).start()
    yield told, f"http://127.0.0.1:{listener.getsockname()[1]}/aria2c.xz"
    listener.close()


def answer(status, body=b"", *more):
    return b"\r\n".join([f"HTTP/1.1 {status}".encode(), *more, f"Content-Length: {len(body)}".encode(), b"", body])


def test_the_real_request_brings_the_program(computer, site):
    told, _ = site
    told["reply"] = answer("200 OK", computer[1]["body"])
    assert open(link_tools.fetch("aria2c"), "rb").read() == PROGRAM
    assert told["host"] == "raw.githubusercontent.com"
    assert told["asked"] == [f"GET /gmanldn/smoothcast/{'c' * 40}/x86_64/aria2c.xz HTTP/1.1"]


@pytest.mark.parametrize("status", ["301 Moved", "302 Found", "307 Temporary Redirect", "308 Permanent Redirect"])
def test_a_redirect_is_not_followed(computer, site, status):
    told, elsewhere = site
    told["reply"] = answer(status, computer[1]["body"], b"Location: " + elsewhere.encode())
    with pytest.raises(link_tools.FetchError, match="could not download aria2c"):
        link_tools.fetch("aria2c")
    assert len(told["asked"]) == 1 and link_tools.own("aria2c") is None


@pytest.mark.parametrize("reply", [answer("404 Not Found", b"none"), b"not HTTP at all\r\n\r\n", b""])
def test_any_other_answer_is_one_plain_message(computer, site, reply):
    site[0]["reply"] = reply
    with pytest.raises(link_tools.FetchError, match="could not download aria2c"):
        link_tools.fetch("aria2c")
    assert link_tools.own("aria2c") is None


def test_only_a_public_address_is_asked(computer, monkeypatch):
    import catalogue_https
    real, tried = catalogue_https.resolve_public, []

    def private(host, port):
        tried.append(host)
        return real(host, port, lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.9", port))])
    monkeypatch.setattr(catalogue_https, "resolve_public", private)
    monkeypatch.setattr(catalogue_https.socket, "socket", lambda *_a: pytest.fail("connected"))
    with pytest.raises(link_tools.FetchError, match="could not download aria2c"):
        link_tools.fetch("aria2c")
    assert tried == ["raw.githubusercontent.com"]


@pytest.fixture
def equipped(computer, monkeypatch, tmp_path):
    """A computer with every system program. Returns its start file and the system's program of a name."""
    _, _, opener = computer
    config = tmp_path / "config"
    folder = tmp_path / "usr-bin"
    folder.mkdir()
    for name in link_tools.PACKAGES:
        (folder / name).write_bytes(b"the system's " + name.encode())
        (folder / name).chmod(0o755)
    monkeypatch.setattr(link_tools.shutil, "which", lambda name: str(folder / name) if name in link_tools.PACKAGES else None)
    monkeypatch.setattr(link_tools, "_open", opener)
    monkeypatch.setattr(link_provision, "wrapper_path", lambda: config / "link-sandbox")
    monkeypatch.setattr(link_provision.link_ubuntu_limit, "namespace_block", lambda: "")
    monkeypatch.setattr(link_provision.link_ubuntu_limit, "helper", lambda *, peer: None)
    monkeypatch.setattr(link_provision.os, "geteuid", lambda: os.getuid() or 1000)
    monkeypatch.setattr(link_auto.paths, "config_dir", lambda: config)
    monkeypatch.setattr(link_auto, "_state", {"state": "", "message": ""})
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    return config / "link-sandbox", lambda name: str(folder / name)


def test_our_slirp4netns_comes_first_and_the_systems_other_programs_stay(computer, equipped):
    _, web, _ = computer
    wrapper, system = equipped
    link_tools.fetch_missing()
    assert [url.rsplit("/", 1)[1] for url in web["asked"]] == ["slirp4netns.xz"]
    ours = link_tools.own("slirp4netns")
    assert ours and link_tools.find("slirp4netns") == ours == link_provision._peer_tool("slirp4netns")
    for name in ("aria2c", "bwrap"):
        assert link_tools.find(name) == system(name) == link_provision._peer_tool(name)
    assert link_provision.install(peer=True) == (True, str(wrapper))
    assert wrapper.read_text().count("--own") == 1 and f"slirp4netns={row()['sha256']}={ours}" in wrapper.read_text()
    link_tools.fetch_missing()
    assert len(web["asked"]) == 1


def test_without_internet_the_systems_slirp4netns_is_used(computer, equipped):
    _, web, _ = computer
    wrapper, system = equipped
    web["body"] = OSError("offline")
    link_tools.fetch_missing()  # asked for ours, and is no failure
    assert len(web["asked"]) == 1 and link_tools.find("slirp4netns") == system("slirp4netns")
    assert link_tools.missing() == [] == link_tools.to_fetch()
    assert link_provision.install(peer=True) == (True, str(wrapper)) and "--own" not in wrapper.read_text()
    assert link_provision.is_peer_launcher(str(wrapper))


def test_a_worker_set_up_with_the_systems_slirp4netns_moves_to_ours_by_itself(computer, equipped, monkeypatch):
    _, web, opener = computer
    wrapper, _ = equipped
    now, room, tests = [1000.0], SimpleNamespace(provider=None, downloading=False), []

    def fresh():
        ready = link_provision.is_peer_launcher(str(wrapper))
        return SimpleNamespace(kinds=("magnet",), tools={"magnet": None}, search_curl="/usr/bin/curl",
                               probe="/usr/bin/ffprobe", capabilities=lambda: {"magnet": ready})

    def prepare(_provider):
        tests.append(link_provision.install(peer=True)[0])
        return tests[-1], ""
    monkeypatch.setattr(link_auto.time, "monotonic", lambda: now[0])
    assert link_provision.install(peer=True)[0]
    before, room.provider = wrapper.read_text(), fresh()
    keeper = link_auto.Keeper(lambda: room.provider, fresh, lambda: setattr(room, "provider", fresh()),
                              lambda: room.downloading, prepare)

    def unchanged():
        return wrapper.read_text() == before and not tests and fresh().capabilities()["magnet"]
    room.downloading = True
    keeper.step()
    assert unchanged() and web["asked"] == []  # a download that runs is left alone
    room.downloading, good = False, web["body"]
    web["body"] = OSError("offline")
    keeper.step()
    keeper.step()
    assert unchanged() and len(web["asked"]) == 1 and link_auto.status()["state"] == "ready"
    now[0], web["body"] = now[0] + 600, good

    def begins(url, timeout):
        room.downloading = True
        return opener(url, timeout)
    with monkeypatch.context() as patch:
        patch.setattr(link_tools, "_open", begins)
        keeper.step()
    assert unchanged() and link_tools.own("slirp4netns") is None  # the download that began goes first
    room.downloading = False
    keeper.step()
    assert tests == [True] and f"slirp4netns={row()['sha256']}=" in wrapper.read_text()
    assert room.provider.capabilities()["magnet"] and link_auto.status()["state"] == "ready"
    now[0] += 600
    keeper.step()
    assert tests == [True] and len(web["asked"]) == 3
