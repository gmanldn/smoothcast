"""#10779: the Prowlarr on this computer is found, connected and followed without typing.

Every Prowlarr here is synthetic and every ``config.xml`` is in a temporary folder.
"""
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import threading

import pytest

import catalogue_maintenance
import file_owner
import indexers as ix
import prowlarr_local as pl
import torznab
from test_indexers import names_port, provider, registry, rig, status  # noqa: F401 - fixtures
from test_prowlarr import KEY, SITE_SECRET, app, connect, site  # noqa: F401 - app is a fixture

OTHER_KEY = "0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c"
LOGIN = b"<html><head><title>Login - Prowlarr</title></head></html>"


def write(folder: Path, port, key=KEY, base="", *, head="", extra="", bind="*"):
    """A config.xml as Prowlarr writes it: one flat ``Config`` with an element for each setting."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.xml").write_text(
        f"{head}<Config>\n  <BindAddress>{bind}</BindAddress>\n  <Port>{port}</Port>\n  <SslPort>6969</SslPort>\n"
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


@pytest.mark.parametrize("base,path", [("//example.org/x", "/example.org/x"), ("prowlarr", "/prowlarr")])
def test_the_file_can_only_ever_name_this_computer(tmp_path, base, path):
    write(tmp_path, 9696, base=base, bind="203.0.113.9")
    assert pl.read_config(tmp_path).address == torznab.parse_address("http://localhost:9696" + path)


def test_a_link_in_its_place_is_refused(tmp_path):
    write(tmp_path / "real", 9696)
    try:
        (tmp_path / "config.xml").symlink_to(tmp_path / "real" / "config.xml")
    except OSError:
        pytest.skip("this account may not make symbolic links")
    with pytest.raises(pl.Unreadable):
        pl.read_config(tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX pipes")
def test_a_pipe_in_its_place_is_refused(tmp_path):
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
    assert gone["state"] == "removed" and "does not use the Prowlarr on this computer" in gone["text"]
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


@pytest.mark.parametrize("damage", [b"{", b"[]", b"\xff", b'{"schema": 1, "id": "", "automatic": false, "removed": 0}'])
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


# ---------------------------------------------------------------- the same one under another name

def rename(ident, address):
    """As if it had been typed under this computer's name on the network, which a test cannot rely on."""
    ix.Registry().edit(lambda now: [ix.replace(one, address=torznab.parse_address(address)) if one.id == ident else one for one in now])


def test_same_key_is_the_same_prowlarr_under_another_name_and_is_not_added_twice(app, home):   # noqa: F811
    done = connect(app.url)
    rename(done["id"], "http://192.168.1.20:9696")
    write(home, app.server_port)
    asked = len(app.seen)
    pl.tick()
    [entry] = ix.Registry().read()
    assert entry.address.text == "http://192.168.1.20:9696" and len(app.seen) == asked   # no key was sent to find out


@pytest.mark.parametrize("action,after", [({"action": "remove"}, []), ({"action": "switch", "on": False}, [False])])
def test_sending_away_the_same_prowlarr_under_another_name_holds(app, home, monkeypatch, action, after):   # noqa: F811
    done = connect(app.url)
    rename(done["id"], "http://192.168.1.20:9696")
    write(home, app.server_port)
    pl.change({**action, "id": done["id"]})
    pl.tick()
    monkeypatch.setattr("test_prowlarr.KEY", OTHER_KEY)
    write(home, app.server_port, OTHER_KEY)   # nor does a new key in the file bring it back
    for _ in range(2):
        pl.tick()
        find()
    assert [one.on for one in ix.Registry().read()] == after


# ---------------------------------------------------------------- a decision made during a look

@pytest.fixture
def held(app):   # noqa: F811
    """Prowlarr's reply waits until the test lets it go."""
    asked, let_go = threading.Event(), threading.Event()

    def reply(handler):
        asked.set()
        assert let_go.wait(10)
        raw = json.dumps(app.sites).encode()
        handler.send_response(200)
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    def during(act):
        app.answers["/api/v1/indexer"] = reply
        looking = threading.Thread(target=pl.look)
        looking.start()
        assert asked.wait(10)
        acting = threading.Thread(target=act)
        acting.start()
        acting.join(2)
        waited = acting.is_alive()
        let_go.set()
        looking.join(20)
        acting.join(20)
        del app.answers["/api/v1/indexer"]
        assert not waited, "the host had to wait for a slow Prowlarr"
    yield during
    let_go.set()


@pytest.mark.parametrize("new_key", [KEY, OTHER_KEY])
def test_remove_during_a_look_holds(app, home, held, monkeypatch, new_key):   # noqa: F811
    write(home, app.server_port)
    ident = find()["id"]
    monkeypatch.setattr("test_prowlarr.KEY", new_key)
    write(home, app.server_port, new_key)   # a plain look, and one that is about to save a new key
    held(lambda: pl.change({"action": "remove", "id": ident}))
    assert pl.snapshot()["local"]["state"] == "removed"
    pl.tick()
    assert find()["state"] == "removed" and ix.Registry().read() == []


def test_turn_off_during_a_look_holds(app, home, held, monkeypatch):   # noqa: F811
    write(home, app.server_port)
    ident = find()["id"]
    monkeypatch.setattr("test_prowlarr.KEY", OTHER_KEY)
    write(home, app.server_port, OTHER_KEY)
    held(lambda: pl.change({"action": "switch", "id": ident, "on": False}))
    pl.tick()
    assert find()["state"] == "off"
    [entry] = ix.Registry().read()
    assert not entry.on and entry.key == KEY   # left alone: the look that was under way saved nothing


def test_do_not_use_it_during_the_first_look_holds(app, home, held):   # noqa: F811
    write(home, app.server_port)
    held(lambda: pl.change({"action": "ignore"}))
    pl.tick()
    assert find()["state"] == "removed" and ix.Registry().read() == []


def test_do_not_use_it_on_a_page_that_is_behind_takes_the_new_connection_away(app, home):   # noqa: F811
    """The page still says "not answering" while the quick check has just connected it."""
    write(home, 9)
    assert find()["state"] == "stopped"
    write(home, app.server_port)
    pl.tick(False)
    assert len(ix.Registry().read()) == 1
    pl.change({"action": "ignore"})
    assert ix.Registry().read() == []
    pl.tick()
    assert find()["state"] == "removed" and ix.Registry().read() == []


@pytest.mark.parametrize("pressed", [False, True])
def test_do_not_use_it_never_takes_away_one_the_host_typed(app, home, monkeypatch, pressed):   # noqa: F811
    done = pl.change({"action": "save", "kind": "prowlarr", "address": app.url, "key": KEY})
    write(home, app.server_port)
    if pressed:   # Connect on a changed address does not make it ours
        open_login(app, monkeypatch)
        rename(done["id"], "http://localhost:9")
        assert find()["state"] == "moved"
        pl.change({"action": "connect"})
        assert ix.Registry().read()[0].address.port == app.server_port
    find()
    pl.change({"action": "ignore"})
    assert [one.id for one in ix.Registry().read()] == [done["id"]]


def test_a_decision_just_before_a_typed_key_is_tried_holds(app, home, monkeypatch):   # noqa: F811
    open_login(app, monkeypatch)
    assert find()["state"] == "key"
    plain = pl._lock

    class Gate:   # the host sends it away after Connect was noted and before the key is tried
        def __enter__(self):
            plain.acquire()
            pl.change({"action": "ignore"})

        def __exit__(self, *_):
            plain.release()
    monkeypatch.setattr(pl, "_lock", Gate())
    pl.change({"action": "connect", "key": KEY})
    monkeypatch.setattr(pl, "_lock", plain)
    assert ix.Registry().read() == [] and pl.snapshot()["local"]["state"] == "removed"


# ---------------------------------------------------------------- the host's own address is theirs

def test_an_address_the_host_changed_is_not_written_back(app, home, monkeypatch):   # noqa: F811
    write(home, app.server_port)
    ident = find()["id"]
    typed = f"http://127.0.0.1:{app.server_port}"
    assert pl.change({"action": "save", "kind": "prowlarr", "id": ident, "name": "Mine", "address": typed, "key": KEY})["ok"]
    plain = ix._check   # the file says something else now, where a Prowlarr answers too
    monkeypatch.setattr(ix, "_check", lambda kind, _address, key: plain(kind, torznab.parse_address(app.url), key))
    write(home, 9)
    for _ in range(2):
        pl.tick()
        find()
    [entry] = ix.Registry().read()
    assert (entry.name, entry.address.text, entry.key) == ("Mine", typed, KEY)


def test_a_stopped_one_typed_at_another_address_here_is_not_called_moved(app, home):   # noqa: F811
    done = connect(app.url)
    rename(done["id"], "http://127.0.0.1:9/other")
    write(home, 9)
    local = find()
    assert (local["state"], local["step"]) == ("stopped", "Start Prowlarr. Then press Check again.")


def test_a_typed_address_that_stops_working_is_only_changed_on_a_press(app, home, monkeypatch):   # noqa: F811
    open_login(app, monkeypatch)
    done = pl.change({"action": "save", "kind": "prowlarr", "address": app.url, "key": KEY})
    rename(done["id"], "http://localhost:9")
    write(home, app.server_port)
    local = find()
    assert local["state"] == "moved" and ix.Registry().read()[0].address.port == 9
    pl.change({"action": "connect"})
    assert pl.snapshot()["local"]["state"] == "connected" and ix.Registry().read()[0].address.port == app.server_port


def test_one_pointed_at_another_computer_does_not_bring_this_one_back(app, home, monkeypatch):   # noqa: F811
    write(home, app.server_port)
    ident = find()["id"]
    monkeypatch.setattr(ix, "_check", lambda *_: {"sites": [(1, "There", {"app": "Prowlarr", "modes": {"search": ["q"]},
                                                                         "categories": [2000], "limit": 100})], "usenet": 0})
    pl.change({"action": "save", "kind": "prowlarr", "id": ident, "name": "", "address": "http://192.168.1.30:9696", "key": OTHER_KEY})
    pl.tick()
    assert [one.address.text for one in ix.Registry().read()] == ["http://192.168.1.30:9696"]
    assert pl.snapshot()["local"]["state"] == "removed"


def test_of_two_installs_the_one_at_the_same_address_is_followed(app, home, tmp_path, monkeypatch):   # noqa: F811
    import test_prowlarr
    write(home, app.server_port)
    find()
    second = tmp_path / "second"
    monkeypatch.setattr(pl, "places", lambda: [second, home])
    monkeypatch.setattr(test_prowlarr, "KEY", OTHER_KEY)
    write(home, app.server_port, OTHER_KEY)
    asked = []
    plain = ix._check
    monkeypatch.setattr(ix, "_check", lambda kind, address, key: asked.append((address.port, key)) or plain(kind, address, key))
    write(second, 9, KEY)
    pl.tick()
    assert asked == [(app.server_port, OTHER_KEY)] and ix.Registry().read()[0].key == OTHER_KEY


# ---------------------------------------------------------------- words that fit this computer

def test_a_connected_one_that_stops_says_to_start_it(app, home, monkeypatch):   # noqa: F811
    write(home, app.server_port)
    find()
    monkeypatch.setattr(ix, "_check", lambda *_: (_ for _ in ()).throw(torznab.Fault("connect")))
    local = find()
    assert local["state"] == "stopped" and "not answering" in local["text"] and local["step"].startswith("Start Prowlarr")
    assert local["on"] and local["id"]   # Turn off and Remove stay


@pytest.mark.parametrize("connected", [False, True])
@pytest.mark.parametrize("fault", ["slow", "busy", "missing", "format", "moved", "broken", "address", "refused", "status", "name"])
def test_no_fault_here_gives_the_advice_for_a_typed_address(app, home, monkeypatch, fault, connected):   # noqa: F811
    write(home, app.server_port)
    if connected:
        find()
    monkeypatch.setattr(ix, "_check", lambda *_: (_ for _ in ()).throw(torznab.Fault(fault)))
    local = find()
    said = local["text"] + local["step"]
    assert local["state"] in ("trouble", "stopped") and local["step"]
    assert not any(word in said for word in ("address", "copy", "http", "Nothing was saved"))


def test_while_it_is_stopped_the_next_look_is_sooner(app, home):   # noqa: F811
    write(home, 9)
    assert find()["state"] == "stopped"
    write(home, app.server_port)
    pl.tick(False)
    assert pl.snapshot()["local"]["state"] == "connected"
    asked = len(app.seen)
    write(home, app.server_port, OTHER_KEY)
    pl.tick(False)   # once it runs, the quick beat does nothing
    assert len(app.seen) == asked


@pytest.mark.parametrize("bind,elsewhere", [("192.168.1.20", True), ("fd00::5", True), ("*", False), ("0.0.0.0", False), ("::", False),
                                            ("[::]", False), ("", False), ("127.0.0.1", False), ("localhost", False), ("::1", False)])
def test_one_bound_to_a_network_address_says_how_to_connect_it(home, bind, elsewhere):
    write(home, 9, bind=bind)
    local = find()
    assert local["state"] == ("address" if elsewhere else "stopped")
    assert ("Prowlarr is on another computer" in local["step"]) is elsewhere and ("Start Prowlarr" in local["step"]) is not elsewhere
    assert "192.168.1.20" not in json.dumps(local)


@pytest.mark.parametrize("saved", [False, True])
def test_its_key_is_not_sent_to_whatever_else_answers_here(app, home, monkeypatch, saved):   # noqa: F811
    if saved:
        write(home, app.server_port)
        find()
    write(home, app.server_port, OTHER_KEY, bind="192.168.1.20")
    pl.tick()
    pl.change({"action": "connect"})
    assert all(key != OTHER_KEY for _path, _query, key in app.seen)
    assert pl.snapshot()["local"]["state"] == ("connected" if saved else "address")


@pytest.mark.parametrize("folder", ["leftover", "usenet"])
def test_a_notice_can_be_sent_away_for_good(app, home, folder):   # noqa: F811
    app.sites = [site(1, protocol="usenet")]
    write(home, 9 if folder == "leftover" else app.server_port)
    assert find()["state"] in ("stopped", "sites")
    assert pl.change({"action": "ignore"}) is None
    pl.tick()
    assert find()["state"] == "removed"


def painted(local, others=1):
    """The line as the page's own script paints it: its text and which controls show."""
    import indexers_view
    import js_slice
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    source = """const parts={},$=id=>parts[id]??={hidden:null,textContent:"",dataset:{},removeAttribute(){}};let indexerRemoving="";
""" + js_slice.functions(indexers_view.SCRIPT, "paintProwlarrHere") + f"""
paintProwlarrHere({json.dumps({"local": local, "indexers": [{}] * others, "in_use": 3})});
console.log(JSON.stringify({{text:$("indexerState").textContent,shown:Object.keys(parts).filter(id=>parts[id].hidden===false)}}))"""
    ran = subprocess.run(["node", "-"], input=source, text=True, capture_output=True, timeout=10)
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


def test_connect_stays_on_the_page_beside_other_connections(app, home):   # noqa: F811
    write(home, app.server_port)
    pl.change({"action": "remove", "id": find()["id"]})
    assert painted(pl.snapshot()["local"])["shown"] == ["prowlarrConnect"]


@pytest.mark.parametrize("state", ["key", "sites", "address", "found", "stopped", "trouble"])
def test_every_notice_with_nothing_connected_can_be_sent_away(state):
    assert "prowlarrIgnore" in painted({"state": state, "text": "x", "step": "y", "id": ""})["shown"]
    assert "prowlarrIgnore" not in painted({"state": state, "text": "x", "step": "y", "id": "1", "on": True})["shown"]


def test_this_computer_is_asked_on_its_ipv4_address_first():
    """Windows takes two seconds to refuse ::1, which is half of one look."""
    rows = [(0, 0, 0, "", (at, 9696)) for at in ("::1", "127.0.0.1")]
    assert torznab._addresses(torznab.parse_address("http://localhost:9696"), lambda *_, **__: rows) == ["127.0.0.1", "::1"]


# ---------------------------------------------------------------- whose file it is

def test_a_file_from_an_unexpected_owner_waits_for_a_press(app, home, monkeypatch):   # noqa: F811
    monkeypatch.setattr(file_owner, "expected", lambda *_: False)
    open_login(app, monkeypatch)
    write(home, app.server_port)
    pl.tick()
    local = find()
    assert (local["state"], local["text"]) == ("found", "Prowlarr found on this computer.") and ix.Registry().read() == []
    assert all(key is None for _path, _query, key in app.seen)
    assert painted(local, 0)["shown"] == ["prowlarrIgnore", "prowlarrConnect"]
    pl.change({"action": "connect"})
    assert pl.snapshot()["local"]["state"] == "connected"
    monkeypatch.setattr("test_prowlarr.KEY", OTHER_KEY)
    write(home, app.server_port, OTHER_KEY)       # nor is a change in such a file followed without one
    pl.tick()
    assert find()["state"] == "moved" and ix.Registry().read()[0].key == KEY
    pl.change({"action": "connect"})
    assert ix.Registry().read()[0].key == OTHER_KEY


@pytest.mark.skipif(os.name == "nt", reason="POSIX owners and modes")
def test_posix_owner_and_mode(tmp_path, monkeypatch):
    write(tmp_path / "p", 9696)
    (tmp_path / "p").chmod(0o775)
    (tmp_path / "p" / "config.xml").chmod(0o664)   # a group may write: Prowlarr's documented set-up shares one
    assert pl.read_config(tmp_path / "p").trusted
    for part, mode in ((tmp_path / "p", 0o777), (tmp_path / "p" / "config.xml", 0o666)):
        before = part.stat().st_mode & 0o777
        part.chmod(mode)
        assert not pl.read_config(tmp_path / "p").trusted
        part.chmod(before)
    monkeypatch.setattr(file_owner, "_posix_owners", lambda service: {os.getuid() + 1} if service == "prowlarr" else set())
    assert not pl.read_config(tmp_path / "p").trusted


@pytest.mark.skipif(os.name != "nt", reason="Windows owners")
def test_windows_owner_of_the_file_and_of_the_folder(tmp_path):
    folder = tmp_path / "p"
    write(folder, 9696)
    assert pl.read_config(folder).trusted   # this user, or Administrators for an elevated one

    def give(part, sid):
        done = subprocess.run(["icacls", str(part), "/setowner", "*" + sid], capture_output=True, text=True, timeout=30)
        if done.returncode:
            pytest.skip("this Windows account may not change who owns a file: " + done.stdout[-200:])
    for part in (folder / "config.xml", folder):
        give(part, "S-1-5-32-546")          # Guests
        assert not pl.read_config(folder).trusted
        give(part, "S-1-5-18")              # SYSTEM
        assert pl.read_config(folder).trusted
        give(part, "S-1-5-32-544")          # Administrators
        assert pl.read_config(folder).trusted


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_a_windows_junction_in_place_of_the_folder_is_refused(tmp_path):
    write(tmp_path / "real", 9696)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "p"), str(tmp_path / "real")], check=True, capture_output=True, timeout=30)
    with pytest.raises(pl.Unreadable):
        pl.read_config(tmp_path / "p")


# ---------------------------------------------------------------- who sees what

def test_no_key_address_or_site_reaches_a_guest_a_log_or_an_export(app, home, rig, tmp_path, caplog, capsys):   # noqa: F811
    from test_portal import PIN, decode
    import diagnose_bundle
    caplog.set_level(logging.DEBUG)
    write(home, app.server_port)
    find()
    token, csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    for action in ("find", "connect", "ignore"):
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

    def tick(due):
        if due:
            looked.append(scope.waits * catalogue_maintenance.POLL_SECONDS)
        raise RuntimeError(KEY)
    scope, room = Scope(), Room()
    monkeypatch.setattr(pl, "tick", tick)
    catalogue_maintenance.run(scope, lambda: room, said.append)
    assert looked == [0, 900, 1800]
    assert said == ["Looking for Prowlarr failed: RuntimeError"] * 7


def test_posix_owner_lookup_refuses_windows_before_posix_import(monkeypatch):
    import builtins
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "pwd":
            pytest.fail("Windows must not import the POSIX account database")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(file_owner.sys, "platform", "win32")
    monkeypatch.setattr(builtins, "__import__", guarded_import)
    with pytest.raises(OSError, match="POSIX owner lookup unavailable"):
        file_owner._posix_owners("prowlarr")


def test_windows_owner_check_uses_only_windows_identity(monkeypatch, tmp_path):
    monkeypatch.setattr(file_owner.sys, "platform", "win32")
    monkeypatch.setattr(file_owner, "_posix_owners", lambda *_: pytest.fail("POSIX account lookup"))
    monkeypatch.setattr(file_owner, "_windows_user", lambda: "S-1-5-21-123")
    monkeypatch.setattr(file_owner, "_windows_owner", lambda _: "S-1-5-21-123")
    monkeypatch.setattr(file_owner, "_windows_folder_owner", lambda _: file_owner._SYSTEM)
    assert file_owner.expected(0, tmp_path, "prowlarr")
    monkeypatch.setattr(file_owner, "_windows_folder_owner", lambda _: "S-1-5-21-456")
    assert not file_owner.expected(0, tmp_path, "prowlarr")
