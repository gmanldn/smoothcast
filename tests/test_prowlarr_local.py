"""#10779: the Prowlarr on this computer is found, connected and followed without typing.

Every Prowlarr here is synthetic and every ``config.xml`` is in a temporary folder.
"""
import json
import logging
import os
from pathlib import Path
import threading

import pytest

import catalogue_maintenance
import indexers as ix
import prowlarr_local as pl
import torznab
from test_indexers import names_port, provider, registry, rig, status  # noqa: F401 - fixtures
from test_prowlarr import KEY, SITE_SECRET, app, connect, site  # noqa: F401 - app is a fixture

OTHER_KEY = "0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c"
LOGIN = b"<html><head><title>Login - Prowlarr</title></head></html>"


def write(folder: Path, port, key=KEY, base="", *, head="", extra=""):
    """A config.xml as Prowlarr writes it: one flat ``Config`` with an element for each setting."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.xml").write_text(
        f"{head}<Config>\n  <BindAddress>*</BindAddress>\n  <Port>{port}</Port>\n  <SslPort>6969</SslPort>\n"
        f"  <EnableSsl>False</EnableSsl>\n  <ApiKey>{key}</ApiKey>\n  <UrlBase>{base}</UrlBase>\n{extra}</Config>", "utf-8")


@pytest.fixture
def home(tmp_path, registry, monkeypatch):   # noqa: F811
    """One temporary data folder, nothing at the usual address, and no look made yet."""
    folder = tmp_path / "data" / "Prowlarr"
    monkeypatch.setattr(pl, "places", lambda: [folder])
    monkeypatch.setattr(pl, "usual", lambda: None)
    monkeypatch.setattr(pl, "_last", pl.State())
    return folder


def find():
    assert pl.change({"action": "find"}) is None
    return pl.snapshot()["local"]


def serve_login(fake):
    def reply(handler):
        handler.send_response(200)
        handler.send_header("Content-Length", str(len(LOGIN)))
        handler.end_headers()
        handler.wfile.write(LOGIN)
    fake.answers["/login"] = reply


def open_login(fake, monkeypatch):
    """The fake checks the key before anything else; a real sign-in page is open to everyone."""
    plain = fake.RequestHandlerClass.do_GET

    def do_get(handler):
        if handler.path == fake.base + "/login":
            fake.seen.append((handler.path, {}, handler.headers.get("X-Api-Key")))
            return fake.answers["/login"](handler)
        return plain(handler)
    monkeypatch.setattr(fake.RequestHandlerClass, "do_GET", do_get)
    serve_login(fake)
    monkeypatch.setattr(pl, "usual", lambda: pl._here(fake.server_port))


# ---------------------------------------------------------------- where it is

def test_the_folders_are_the_ones_prowlarr_documents():
    at = Path("/home/someone")
    assert pl._folders("linux", {}, at) == [at / ".config/Prowlarr", Path("/var/lib/prowlarr")]
    assert pl._folders("linux", {"XDG_CONFIG_HOME": "/cfg"}, at)[0] == Path("/cfg/Prowlarr")
    assert pl._folders("linux", {"XDG_CONFIG_HOME": "cfg"}, at)[0] == at / ".config/Prowlarr"
    assert pl._folders("darwin", {}, at) == [at / "Library/Application Support/Prowlarr", at / ".config/Prowlarr"]
    assert pl._folders("win32", {"ProgramData": "D:/Data"}, at) == [Path("D:/Data/Prowlarr")]
    assert str(pl._folders("win32", {}, at)[0]).startswith("C:\\ProgramData")


def test_a_test_never_looks_at_this_computer(registry, monkeypatch):   # noqa: F811
    monkeypatch.setattr(pl, "_last", pl.State())
    monkeypatch.setattr(pl, "read_config", lambda _folder: pytest.fail("read a folder"))
    monkeypatch.setattr(torznab, "_connect", lambda *_a, **_k: pytest.fail("made a connection"))
    assert pl.places() == [] and pl.usual() is None
    assert pl.look().word == "missing"


@pytest.mark.parametrize("head", ["", '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n', "\ufeff"])
def test_port_path_and_key_are_read_and_nothing_else_is_used(tmp_path, head):
    write(tmp_path, 9800, base="prowlarr/", head=head, extra="  <PostgresPassword>other-secret</PostgresPassword>\n")
    found = pl.read_config(tmp_path)
    assert (found.address.text, found.key) == ("http://localhost:9800/prowlarr", KEY)
    assert KEY not in repr(found) and "other-secret" not in repr(vars(found))


def test_a_missing_file_is_not_a_fault(tmp_path):
    assert pl.read_config(tmp_path) is None and pl.read_config(tmp_path / "none") is None


@pytest.mark.parametrize("text", [
    "", "<Config>", "<Other/>", "<Config><Port>x</Port></Config>", "<Config><Port>0</Port></Config>", "<Config><Port>70000</Port></Config>",
    "<Config><Port>9696</Port><UrlBase>/../x</UrlBase></Config>", "<Config><Port>9696</Port><UrlBase>@example.org/</UrlBase><ApiKey>a b</ApiKey></Config>",
    '<!DOCTYPE Config [<!ENTITY a "b">]><Config><ApiKey>&a;</ApiKey></Config>', "<Config><Port>9696</Port></Config>" + " " * pl.MAX_CONFIG,
])
def test_a_file_that_is_not_right_is_refused_without_quoting_it(tmp_path, text):
    (tmp_path / "config.xml").write_text(text, "utf-8")
    with pytest.raises(pl.Unreadable) as refused:
        pl.read_config(tmp_path)
    assert str(refused.value) == ""


def test_the_file_can_only_ever_name_this_computer(tmp_path):
    write(tmp_path, 9696, base="//example.org/x", extra="<BindAddress>203.0.113.9</BindAddress>")
    try:
        assert pl.read_config(tmp_path).address.host == "localhost"
    except pl.Unreadable:
        pass


@pytest.mark.skipif(os.name == "nt", reason="POSIX links and pipes")
def test_a_link_or_a_pipe_in_its_place_is_refused(tmp_path):
    write(tmp_path / "real", 9696)
    (tmp_path / "config.xml").symlink_to(tmp_path / "real" / "config.xml")
    with pytest.raises(pl.Unreadable):
        pl.read_config(tmp_path)
    (tmp_path / "config.xml").unlink()
    os.mkfifo(tmp_path / "config.xml")
    with pytest.raises(pl.Unreadable):   # and it does not wait for a writer
        pl.read_config(tmp_path)


# ---------------------------------------------------------------- connecting by itself

def test_one_that_is_found_is_connected_without_typing(app, home):   # noqa: F811
    app.sites = [site(n) for n in range(1, 7)]
    write(home, app.server_port)
    local = find()
    assert (local["state"], local["text"]) == ("connected", "Prowlarr found on this computer and connected. 6 torrent sites.")
    assert local["tone"] == "good" and local["step"] == ""
    [entry] = ix.Registry().read()
    assert entry.address.text == f"http://localhost:{app.server_port}" and entry.key == KEY and local["id"] == entry.id
    find()
    assert len(ix.Registry().read()) == 1


def test_a_path_in_front_of_prowlarr_is_used(app, home):   # noqa: F811
    app.base = "/prowlarr"
    write(home, app.server_port, base="/prowlarr")
    assert find()["state"] == "connected"


def test_a_left_behind_folder_does_not_hide_the_one_that_answers(app, home, tmp_path, monkeypatch):   # noqa: F811
    old = tmp_path / "old"
    write(old, 9, OTHER_KEY)
    write(home, app.server_port)
    monkeypatch.setattr(pl, "places", lambda: [old, home])
    assert find()["state"] == "connected" and len(ix.Registry().read()) == 1


def test_one_connected_by_hand_is_the_same_one_whatever_name_it_has(app, home):   # noqa: F811
    connect(app.url, name="Mine")   # 127.0.0.1, where the file means localhost
    write(home, app.server_port)
    assert find()["state"] == "connected"
    [entry] = ix.Registry().read()
    assert entry.name == "Mine" and entry.address.host == "127.0.0.1"


def test_two_looks_at_once_connect_it_once(app, home):   # noqa: F811
    write(home, app.server_port)
    both = [threading.Thread(target=pl.look) for _ in range(2)]
    for one in both:
        one.start()
    for one in both:
        one.join(20)
    assert len(ix.Registry().read()) == 1


def test_a_changed_key_and_a_changed_port_are_followed_and_choices_kept(app, home, monkeypatch):   # noqa: F811
    write(home, app.server_port)
    ident = find()["id"]
    pl.change({"action": "sites", "id": ident, "sites": [2]})
    monkeypatch.setattr("test_prowlarr.KEY", OTHER_KEY)   # Prowlarr was given a new key
    write(home, app.server_port, OTHER_KEY)
    pl.tick()
    [entry] = ix.Registry().read()
    assert entry.key == OTHER_KEY and entry.id == ident and [one.on for one in entry.sites] == [False, True]
    ix.Registry().edit(lambda now: [ix.replace(now[0], address=pl._here(9))])   # as if it was at another port before
    pl.tick()
    assert ix.Registry().read()[0].address.port == app.server_port


def test_a_change_that_does_not_answer_keeps_what_worked(app, home):   # noqa: F811
    write(home, app.server_port)
    find()
    write(home, app.server_port, OTHER_KEY)
    assert find()["state"] == "connected" and ix.Registry().read()[0].key == KEY


def test_the_slow_check_asks_nothing_while_all_is_well(app, home):   # noqa: F811
    write(home, app.server_port)
    find()
    asked = len(app.seen)
    pl.tick()
    assert len(app.seen) == asked


# ---------------------------------------------------------------- the host's decision is kept

def test_removing_it_sticks_until_the_host_presses_connect(app, home):   # noqa: F811
    write(home, app.server_port)
    pl.change({"action": "remove", "id": find()["id"]})
    gone = pl.snapshot()["local"]
    assert gone["state"] == "removed" and "you removed it here" in gone["text"]
    asked = len(app.seen)
    write(home, app.server_port, OTHER_KEY)   # not even when its key changes
    pl.tick()
    assert find()["state"] == "removed" and ix.Registry().read() == [] and len(app.seen) == asked
    write(home, app.server_port)
    assert pl.change({"action": "connect"}) is None
    assert pl.snapshot()["local"]["state"] == "connected"


def test_removing_one_that_was_typed_sticks_too(app, home):   # noqa: F811
    done = connect(app.url)
    write(home, app.server_port)
    pl.change({"action": "remove", "id": done["id"]})
    assert find()["state"] == "removed" and ix.Registry().read() == []


def test_removing_one_on_another_computer_does_not_stop_this_one(app, home):   # noqa: F811
    connect(app.url)
    ix.Registry().edit(lambda now: [ix.replace(now[0], address=torznab.parse_address("http://192.168.1.20:9696"))])
    pl.change({"action": "remove", "id": ix.Registry().read()[0].id})
    write(home, app.server_port)
    assert find()["state"] == "connected"


def test_turned_off_it_is_left_alone_until_it_is_turned_on(app, home):   # noqa: F811
    write(home, app.server_port)
    pl.change({"action": "switch", "id": find()["id"], "on": False})
    asked = len(app.seen)
    pl.tick()
    off = find()
    assert (off["state"], off["text"]) == ("off", "Prowlarr on this computer is turned off here.")
    assert len(app.seen) == asked and not ix.Registry().read()[0].on
    pl.change({"action": "connect"})
    assert pl.snapshot()["local"]["state"] == "connected" and ix.Registry().read()[0].on


def test_it_is_not_removed_if_that_cannot_be_remembered(app, home, monkeypatch):   # noqa: F811
    write(home, app.server_port)
    ident = find()["id"]

    def full(*_):
        raise OSError("disk full")
    monkeypatch.setattr(pl, "write_private_json_atomic", full)
    with pytest.raises(OSError, match="nothing was changed"):
        pl.change({"action": "remove", "id": ident})
    assert len(ix.Registry().read()) == 1


@pytest.mark.parametrize("damage", [b"{", b"[]", b"\xff", b'{"schema": 1, "id": "", "removed": 0}'])
def test_a_choice_that_cannot_be_read_never_connects(app, home, damage):   # noqa: F811
    write(home, app.server_port)
    path = pl.Choice().path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(damage)
    pl.tick()
    assert find()["state"] == "removed" and ix.Registry().read() == [] and app.seen == []


# ---------------------------------------------------------------- one state, one next step

def test_nothing_there_offers_the_official_page_for_this_system(home, monkeypatch):
    for platform, name, part in (("linux", "Linux", "linux"), ("win32", "Windows", "windows"), ("darwin", "macOS", "macos")):
        monkeypatch.setattr(pl.sys, "platform", platform)
        local = find()
        assert local["state"] == "missing" and local["system"] == name
        assert local["get"] == f"https://prowlarr.com/#downloads-v3-{part}"
    assert "then press Check again" in local["step"]


@pytest.mark.parametrize("sites,words", [
    ([], "no torrent sites yet"), ([site(1, protocol="usenet")], "only Usenet sites"),
    ([site(1, enable=False)], "switched off there"), ([site(1, supportsSearch=False)], "no site for films"),
])
def test_one_without_torrent_sites_says_where_to_add_one_and_then_connects(app, home, sites, words):   # noqa: F811
    app.sites = sites
    write(home, app.server_port)
    local = find()
    assert local["state"] == "sites" and words in local["text"] and "open Indexers" in local["step"]
    assert local["open"] == f"http://localhost:{app.server_port}" and ix.Registry().read() == []
    app.sites = [site(1)]
    pl.tick()
    assert pl.snapshot()["local"]["text"].endswith("1 torrent site.")


def test_one_that_is_not_running_says_to_start_it(home):
    write(home, 9)
    local = find()
    assert local["state"] == "stopped" and "Start Prowlarr" in local["step"]


@pytest.mark.parametrize("base", ["", "/prowlarr"])
def test_one_whose_file_cannot_be_read_needs_only_the_key(app, home, monkeypatch, base):   # noqa: F811
    app.base = base
    open_login(app, monkeypatch)
    home.mkdir(parents=True)
    (home / "config.xml").write_text("<Config")
    local = find()
    assert local["state"] == "key" and "copy the API Key" in local["step"]
    assert all(key is None for _path, _query, key in app.seen)          # recognised without sending a key
    refused = pl.change({"action": "connect", "key": OTHER_KEY})
    assert not refused["ok"] and "did not accept" in refused["message"] and OTHER_KEY not in json.dumps(refused)
    assert pl.change({"action": "connect", "key": KEY}) is None
    assert pl.snapshot()["local"]["state"] == "connected"
    assert ix.Registry().read()[0].address.text == f"http://localhost:{app.server_port}{base}"


def test_a_saved_key_that_stops_working_asks_for_the_new_one_there(app, home, monkeypatch):   # noqa: F811
    """With no file to follow, the page must still have a box for the key."""
    connect(app.url)
    monkeypatch.setattr("test_prowlarr.KEY", OTHER_KEY)
    local = find()
    assert local["state"] == "key" and "no longer accepts the saved key" in local["text"] and local["tone"] == "todo"
    refused = pl.change({"action": "connect", "key": KEY})
    assert not refused["ok"] and "did not accept" in refused["message"]
    assert pl.change({"action": "connect", "key": OTHER_KEY}) is None
    assert pl.snapshot()["local"]["state"] == "connected" and [one.key for one in ix.Registry().read()] == [OTHER_KEY]


@pytest.mark.parametrize("answer", [status(404), status(200), status(307, Location="http://example.org/login"),
                                    status(307, Location="//example.org/login")])
def test_something_else_at_the_usual_address_is_not_prowlarr(app, home, monkeypatch, answer):   # noqa: F811
    open_login(app, monkeypatch)
    app.answers["/login"] = answer
    assert find()["state"] == "missing"


def test_a_key_is_only_taken_when_one_was_asked_for(app, home):   # noqa: F811
    with pytest.raises(ValueError, match="Press Check again first"):
        pl.change({"action": "connect", "key": KEY})
    with pytest.raises(ValueError, match="looks like an address"):
        pl.change({"action": "connect", "key": "http://localhost:9696"})
    for extra in ({"address": app.url}, {"id": "x"}):   # the page never chooses where a key goes
        with pytest.raises(ValueError):
            pl.change({"action": "connect", "key": KEY, **extra})
    assert app.seen == []


# ---------------------------------------------------------------- who sees what

def test_no_key_address_or_site_reaches_a_guest_a_log_or_an_export(app, home, rig, tmp_path, caplog, capsys):   # noqa: F811
    from test_portal import PIN, decode
    import diagnose_bundle
    caplog.set_level(logging.DEBUG)
    write(home, app.server_port)
    find()
    token, csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    for action in ("find", "connect"):
        assert rig.request("POST", "/api/settings/magnets", {"indexer": {"action": action}}, cookie=f"sc_portal_session={token}",
                           csrf=csrf, origin=f"http://{rig.host}")[0] == 403
    told = [json.dumps(decode(rig.request("GET", route, cookie=f"sc_portal_session={token}")[1]))
            for route in ("/api/find/links", "/api/status")]
    host, _, _ = rig.server.login("127.0.0.1", PIN, "Host")
    told += [diagnose_bundle.write_bundle(tmp_path, tmp_path / "out" / "diag.json").read_text(),
             json.dumps(decode(rig.request("GET", "/api/export", cookie=f"sc_portal_session={host}")[1])),
             pl.Choice().path.read_text()]
    printed = capsys.readouterr()
    told += [caplog.text, printed.out, printed.err]
    for text in told:
        assert not any(secret in text for secret in (KEY, SITE_SECRET, "Site 1", f"localhost:{app.server_port}"))
    assert not any(names_port(text, app.server_port) for text in told[:2])
    assert KEY not in repr(pl._last) + json.dumps(pl.snapshot())        # the host's own page is never given the key


# ---------------------------------------------------------------- the slow interval

def test_the_room_looks_every_fifteen_minutes(monkeypatch):
    looked, said = [], []

    class Scope:
        cancelled, waits = False, 0

        def wait(self, seconds):
            self.waits += 1
            self.cancelled = self.waits == 7
            return self.cancelled

    class Room:
        kinds = ("magnet",)

    def tick():
        looked.append(scope.waits * catalogue_maintenance.POLL_SECONDS)
        raise RuntimeError(KEY)
    scope, room = Scope(), Room()
    monkeypatch.setattr(pl, "tick", tick)
    catalogue_maintenance.run(scope, lambda: room, said.append)
    assert looked == [0, 900, 1800]
    assert said == ["Looking for Prowlarr failed: RuntimeError"] * 3
