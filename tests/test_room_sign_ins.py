"""People stay signed in, and the House PIN stays, when SmoothCast restarts (#10860).

Two room servers, one after the other, over one saved file stand in for a restart;
``test_room_sign_ins_restart.py`` restarts the real service. Doubt must always end in
"sign in again", never in "let in".
"""
from __future__ import annotations

import json
import os
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import cache_privacy
import error_log
import portal
import portal_routing
import portal_sign_ins
import portal_superquiz_http
import store
from test_portal import PortalRig

OLD_BUILD = "2.8.0-000000000000"
SEARCHES = ("/api/search/youtube", "/api/search/magnets", "/api/search/magnets/stream")
MAY = {"/api/login", "/api/find/suggest", *SEARCHES}
HOUR = 3600


class Wall:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class House:
    """One room that can be stopped and started again over the same saved file."""

    def __init__(self, tmp_path, *, pin_required: bool = True) -> None:
        self.path = tmp_path / "room-sign-ins" / "sign-ins.json"
        self.policy = tmp_path / "room_policy.json"
        self.wall = Wall()
        self.pin_required = pin_required
        self.on_host = False
        self.rig = None
        self.start()

    def start(self, **how) -> None:
        rig = PortalRig()
        kept = portal_sign_ins.SignIns(self.path, pin_required=self.pin_required, new_pin=portal.new_pin,
                                       wall=self.wall, **how)
        rig.server.pin, rig.server.pin_required = kept.pin, self.pin_required
        rig.server.guest_policy_path = self.policy
        rig.server.is_host_client = lambda _client: self.on_host
        kept.attach(rig.server)
        self.rig = rig

    def restart(self, *, away: float = 20, **how) -> None:
        self.stop()
        self.wall.now += away
        self.start(**how)

    def stop(self) -> None:
        if self.rig is not None:
            self.rig.close()
            self.rig = None

    @property
    def server(self):
        return self.rig.server

    def saved(self) -> dict:
        return json.loads(self.path.read_text())

    def ask(self, method, path, body=None, *, cookie=None, csrf=None, build=None, schema=portal.CLIENT_SCHEMA,
            origin=None):
        status, raw, headers = self.rig.request(
            method, path, {} if body is None and method != "GET" else body, cookie=cookie, csrf=csrf,
            origin=origin or f"http://{self.rig.host}",
            extra_headers={"Sec-Fetch-Mode": "cors", "X-SmoothCast-Client-Schema": str(schema),
                           "X-SmoothCast-Client-Build": portal.page_build() if build is None else build})
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        return status, data, headers.get("Set-Cookie", "")

    def join(self, name="Ann", *, pin=None, cookie=None):
        status, data, set_cookie = self.ask("POST", "/api/login", {"pin": self.server.pin if pin is None else pin,
                                                                 "name": name}, cookie=cookie)
        return status, data, set_cookie.split(";", 1)[0]

    def session(self, cookie, **how):
        return self.ask("GET", "/api/session", cookie=cookie, **how)

    def names(self) -> list[str]:
        return [person.name for person in self.server.room.participants.values()]

    def joined(self) -> list[dict]:
        return [event["data"] for event in self.server.room.events if event["type"] == "joined"]

    def keys(self) -> list[str]:
        return [row["key"] for row in self.saved()["sign_ins"]]

    def polls(self, count: int = 2) -> None:
        """Wait until the server's regular poll passed *count* more times with no write under way."""
        kept, seen, done = self.server.sign_ins, [], threading.Event()
        ask = type(kept).save_soon

        def poll(server) -> None:
            ask(kept, server)
            if not kept._beating.is_set():
                seen.append(1)
            if len(seen) >= count:
                done.set()
        kept.save_soon = poll
        try:
            assert done.wait(20), "the server's poll"
        finally:
            del kept.save_soon

    def key(self, cookie: str) -> str:
        return self.server._session_key(cookie.partition("=")[2])


@pytest.fixture(params=[True, False], ids=["with-a-PIN", "without-a-PIN"])
def house(tmp_path, request):
    made = House(tmp_path, pin_required=request.param)
    yield made
    made.stop()


@pytest.fixture()
def pin_house(tmp_path):
    made = House(tmp_path)
    yield made
    made.stop()


def _signed_out(answer) -> bool:
    return answer[0] == 401 and not answer[1].get("csrf") and answer[2] == ""


# --- a restart -----------------------------------------------------------------------------


def test_after_a_restart_the_same_browser_is_back_without_the_pin(house):
    pin = house.server.pin
    _status, before, old = house.join()
    house.restart()
    if house.pin_required:
        assert house.server.pin == pin
    status, back, set_cookie = house.session(old)
    fresh = set_cookie.split(";", 1)[0]
    assert status == 200 and back["limited"] is False
    assert back["participant"]["name"] == "Ann" and house.names() == ["Ann"]
    assert fresh and fresh != old and back["csrf"] != before["csrf"]
    assert house.joined() == [{"name": "Ann", "reconnected": True}]
    # The new cookie works in full; the old one ended the moment it was exchanged.
    assert house.ask("POST", "/api/action", {"action": "play_pause"}, cookie=fresh, csrf=back["csrf"])[0] == 202
    assert house.ask("POST", "/api/action", {"action": "play_pause"}, cookie=old, csrf=back["csrf"])[0] == 403
    again = house.session(old)
    assert _signed_out(again) and again[1]["renewed"] is True and again[1]["revoked"] is False
    assert house.session(fresh)[1]["csrf"] == back["csrf"]


def test_the_slower_of_two_tabs_is_told_to_ask_again(house):
    """Both tabs read the session with the old cookie at once; only one of them gets the new cookie."""
    _status, _data, old = house.join()
    house.restart()
    kept = house.server.sign_ins
    exchange = kept.exchange

    def after_the_other_tab(server, token, client):
        assert exchange(server, token, client)
        return exchange(server, token, client)
    kept.exchange = after_the_other_tab
    answer = house.session(old)
    assert _signed_out(answer) and answer[1]["renewed"] is True and answer[1]["revoked"] is False
    assert answer[1]["stream_epoch"] == house.server.room_events.epoch
    assert house.names() == ["Ann"]


def test_a_page_that_never_got_the_new_cookie_is_soon_told_to_sign_in(house):
    _status, _data, old = house.join()
    house.restart()
    kept, clock = house.server.sign_ins, [1000.0]
    kept._monotonic = lambda: clock[0]
    assert house.session(old)[0] == 200
    clock[0] += portal_sign_ins.RENEWED_SECONDS - 1
    assert house.session(old)[1]["renewed"] is True
    clock[0] += 1
    answer = house.session(old)
    assert _signed_out(answer) and answer[1]["renewed"] is False


def test_the_old_cookie_stays_dead_after_another_restart(house):
    _status, _data, old = house.join()
    house.restart()
    fresh = house.session(old)[2].split(";", 1)[0]
    house.restart()
    assert _signed_out(house.session(old))
    assert house.session(fresh)[0] == 200


def test_the_old_csrf_token_is_refused_after_a_restart(house):
    _status, before, old = house.join()
    house.restart()
    fresh = house.session(old)[2].split(";", 1)[0]
    assert house.ask("POST", "/api/action", {"action": "play_pause"}, cookie=fresh, csrf=before["csrf"])[0] == 403


def test_a_restart_does_not_make_a_sign_in_last_longer(house):
    _status, _data, cookie = house.join()
    for _ in range(3):
        house.restart(away=600)
        status, _data, set_cookie = house.session(cookie)
        assert status == 200
        cookie, _, rest = set_cookie.partition(";")
    assert f"Max-Age={8 * HOUR - 1800}" in rest or f"Max-Age={8 * HOUR - 1799}" in rest
    assert house.saved()["sign_ins"][0]["entered"] == house.wall.now - 1800


def test_a_new_name_is_kept(house):
    _status, data, cookie = house.join()
    assert house.ask("POST", "/api/profile", {"name": "Anna"}, cookie=cookie, csrf=data["csrf"])[0] == 200
    assert house.server.sign_ins.save(house.server)     # as an orderly stop does
    house.restart()
    assert house.session(cookie)[1]["participant"]["name"] == "Anna"


def test_two_people_with_the_same_long_name_stay_in(house):
    long, pin = "N" * 40, house.server.pin
    _status, _data, first = house.join(long)
    _status, ann, second = house.join()
    status, renamed, _cookie = house.ask("POST", "/api/profile", {"name": long}, cookie=second, csrf=ann["csrf"])
    assert status == 200 and renamed["participant"]["name"] == f"{long} (2)"
    assert house.server.sign_ins.save(house.server)
    house.restart()
    assert house.session(second)[1]["participant"]["name"] == f"{long} (2)"
    assert house.session(first)[1]["participant"]["name"] == long
    assert house.server.pin == pin or not house.pin_required


@pytest.mark.parametrize("name", ["", " ", "\n", "A\x00B\u202eC", "\ud800", "x" * 300, "\U0001f600" * 300])
def test_every_saved_name_can_be_read_again(pin_house, name):
    pin_house.join()
    next(iter(pin_house.server.room.participants.values())).name = name
    kept = pin_house.server.sign_ins
    assert kept.save(pin_house.server)
    _data, sign_ins, _removed = portal_sign_ins._parse(pin_house.path.read_bytes())
    assert len(sign_ins) == 1


def test_the_largest_file_can_be_read_again(pin_house):
    kept, now = pin_house.server.sign_ins, pin_house.wall.now
    for number in range(portal_sign_ins.MAX_SIGN_INS):
        kept.waiting[f"{number:064x}"] = portal_sign_ins.SignIn("\U0001f600" * 60, False, now + 0.123456)
    pin_house.wall.now += 1
    kept.removed = {f"{number:064x}": now + 3600.123456 for number in range(1000, 1000 + portal_sign_ins.MAX_REMOVED)}
    assert kept.save(pin_house.server)
    pin_house.restart()
    assert len(pin_house.server.sign_ins.waiting) == portal_sign_ins.MAX_SIGN_INS


def test_a_new_name_is_written_once_and_a_little_later(house, monkeypatch):
    _status, data, cookie = house.join()
    kept, written = house.server.sign_ins, []
    clock = [kept._beat_at]
    kept._monotonic = lambda: clock[0]
    write = cache_privacy.write_private_json_atomic
    monkeypatch.setattr(cache_privacy, "write_private_json_atomic",
                        lambda path, document: (write(path, document), written.append(document)))

    def rename(name):
        assert house.ask("POST", "/api/profile", {"name": name}, cookie=cookie, csrf=data["csrf"])[0] == 200
    for name in ("Ann", "Anna", "Annie", "Annika"):
        rename(name)
    clock[0] += 2
    house.polls()
    assert written == [] and house.saved()["sign_ins"][0]["name"] == "Ann"
    clock[0] += 8
    house.polls()
    assert [document["sign_ins"][0]["name"] for document in written] == ["Annika"]
    rename("Annika")                # the same name again: nothing to write
    clock[0] += 10
    house.polls()
    assert len(written) == 1


def test_joining_by_hand_uses_the_saved_sign_in_too(house):
    _status, _data, old = house.join()
    house.restart()
    status, _data, fresh = house.join(cookie=old)
    assert status == 200 and fresh != old and house.names() == ["Ann"]
    assert _signed_out(house.session(old))


# --- the file ------------------------------------------------------------------------------


def test_the_file_is_private_and_holds_no_cookie_and_no_csrf_token(house):
    _status, data, cookie = house.join()
    text = house.path.read_text()
    token = cookie.partition("=")[2]
    assert token and token not in text and data["csrf"] not in text
    saved = json.loads(text)
    assert set(saved) == {"format", "pin", "running", "sign_ins", "removed"}
    assert saved["pin"] == (house.server.pin if house.pin_required else None)
    assert saved["sign_ins"] == [{"key": house.key(cookie), "name": "Ann", "host": False, "entered": house.wall.now}]
    if os.name != "nt":
        assert stat.S_IMODE(house.path.stat().st_mode) == 0o600
        assert stat.S_IMODE(house.path.parent.stat().st_mode) == 0o700


def test_at_most_128_sign_ins_are_kept(pin_house):
    server = pin_house.server
    for number in range(140):
        server.sign_ins.waiting[f"{number:064x}"] = portal_sign_ins.SignIn(f"G{number}", False, pin_house.wall.now)
    assert server.sign_ins.save(server)
    assert len(pin_house.saved()["sign_ins"]) == 128
    pin_house.restart()
    assert len(pin_house.server.sign_ins.waiting) == 128


def _change(house, **fields) -> None:
    house.path.write_text(json.dumps({**house.saved(), **fields}))


def _row(house, **fields) -> dict:
    return {**house.saved()["sign_ins"][0], **fields}


BROKEN = {
    "empty": lambda h: h.path.write_bytes(b""),
    "half a file": lambda h: h.path.write_bytes(h.path.read_bytes()[:-20]),
    "not text": lambda h: h.path.write_bytes(b"\xff\xfe\x00"),
    "deeply nested": lambda h: h.path.write_text("[" * 60000),
    "a list": lambda h: h.path.write_text("[]"),
    "too large": lambda h: h.path.write_bytes(h.path.read_bytes() + b" " * portal_sign_ins.MAX_BYTES),
    "another format": lambda h: _change(h, format=2),
    "an extra field": lambda h: _change(h, more=1),
    "a short PIN": lambda h: _change(h, pin="1"),
    "a numeric PIN": lambda h: _change(h, pin=123456),
    "a broken time": lambda h: _change(h, running="now"),
    "an endless time": lambda h: _change(h, running=float("inf")),
    "a time of 400 digits": lambda h: _change(h, running=int("9" * 400)),
    "the same person twice": lambda h: _change(h, sign_ins=[_row(h), _row(h)]),
    "too many": lambda h: _change(h, sign_ins=[_row(h, key=f"{n:064x}") for n in range(129)]),
    "a list of people that is none": lambda h: _change(h, sign_ins={}),
    "a broken removal": lambda h: _change(h, removed=[{"key": "ab", "until": h.wall.now + 60}]),
    "removed and signed in": lambda h: _change(h, removed=[{"key": _row(h)["key"], "until": h.wall.now + 60}]),
}


@pytest.mark.parametrize("broken", BROKEN)
def test_a_broken_file_signs_everyone_out_and_makes_a_new_pin(pin_house, broken):
    pin = pin_house.server.pin
    _status, _data, cookie = pin_house.join()
    pin_house.stop()
    BROKEN[broken](pin_house)
    pin_house.start()
    assert not pin_house.server.sign_ins.waiting
    assert _signed_out(pin_house.session(cookie))
    assert pin_house.server.pin != pin
    assert pin_house.saved()["pin"] == pin_house.server.pin and pin_house.saved()["sign_ins"] == []
    assert pin_house.join()[0] == 200


ROWS = {
    "a broken key": {"key": "ab"},
    "a numeric key": {"key": 7},
    "a broken host mark": {"host": "yes"},
    "no name": {"name": ""},
    "a name that is no text": {"name": 7},
    "a name that is too long": {"name": "x" * 400},
    "a name that cannot be shown": {"name": "A\x00"},
    "a broken time": {"entered": "now"},
    "an endless time": {"entered": float("inf")},
    "a time of 400 digits": {"entered": int("9" * 400)},
    "an extra field": {"role": "host"},
    "no row at all": None,
}


@pytest.mark.parametrize("broken", ROWS)
def test_one_unreadable_row_drops_only_that_row(pin_house, broken):
    pin = pin_house.server.pin
    _status, _data, ann = pin_house.join()
    _status, _data, bob = pin_house.join("Bob")
    pin_house.stop()
    first, second = pin_house.saved()["sign_ins"]
    _change(pin_house, sign_ins=[None if ROWS[broken] is None else {**first, **ROWS[broken]}, second])
    pin_house.start()
    assert pin_house.server.pin == pin
    assert _signed_out(pin_house.session(ann))
    assert pin_house.session(bob)[1]["participant"]["name"] == "Bob" and pin_house.names() == ["Bob"]


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX file owners")
def test_a_file_of_another_user_is_not_trusted(pin_house, monkeypatch):
    pin = pin_house.server.pin
    pin_house.join()
    pin_house.stop()
    me = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: me + 1)
    with pytest.raises(portal_sign_ins.Unusable):
        portal_sign_ins._read(pin_house.path)
    kept = portal_sign_ins.SignIns(pin_house.path, pin_required=True, new_pin=lambda: "another", wall=pin_house.wall)
    assert not kept.waiting and kept.pin == "another" != pin


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions and links")
@pytest.mark.parametrize("how", ["readable by others", "a link", "a folder"])
def test_a_file_that_is_not_private_is_not_trusted(pin_house, how, tmp_path):
    _status, _data, cookie = pin_house.join()
    pin_house.stop()
    if how == "readable by others":
        pin_house.path.chmod(0o644)
    else:
        elsewhere = tmp_path / "elsewhere.json"
        pin_house.path.rename(elsewhere)
        pin_house.path.mkdir() if how == "a folder" else pin_house.path.symlink_to(elsewhere)
    pin_house.start()
    assert _signed_out(pin_house.session(cookie))
    if how == "a folder":
        pin_house.path.rmdir()


def test_a_missing_file_means_sign_in_again(house):
    _status, _data, cookie = house.join()
    house.stop()
    house.path.unlink()
    house.start()
    assert _signed_out(house.session(cookie))


@pytest.mark.parametrize("away, back", [(15 * 60, True), (15 * 60 + 1, False), (-61, False)])
def test_a_long_pause_or_a_clock_set_back_signs_everyone_out_and_keeps_the_pin(pin_house, away, back):
    pin = pin_house.server.pin
    _status, _data, cookie = pin_house.join()
    pin_house.server.sign_ins.save(pin_house.server)
    pin_house.restart(away=away)
    assert (pin_house.session(cookie)[0] == 200) is back
    assert pin_house.server.pin == pin


def test_a_sign_in_ends_eight_hours_after_joining(house):
    _status, _data, cookie = house.join()
    house.wall.now += 8 * HOUR - 30
    house.server.sign_ins.save(house.server)
    house.restart(away=40)
    assert _signed_out(house.session(cookie))


def test_a_sign_in_dated_in_the_future_is_dropped(house):
    _status, _data, cookie = house.join()
    house.stop()
    _change(house, sign_ins=[_row(house, entered=house.wall.now + 30)])
    house.start()
    assert _signed_out(house.session(cookie))


def test_the_room_says_every_five_minutes_that_it_is_running(pin_house):
    kept = pin_house.server.sign_ins
    clock = [kept._beat_at + 299]
    kept._monotonic = lambda: clock[0]
    started = pin_house.saved()["running"]
    pin_house.wall.now += 300
    pin_house.polls()
    assert pin_house.saved()["running"] == started
    clock[0] += 2
    pin_house.polls()
    assert pin_house.saved()["running"] == started + 300


# --- what ends a sign-in -------------------------------------------------------------------


def test_a_removed_guest_stays_out_after_a_restart(house):
    _status, ann, cookie = house.join()
    _status, _bob, other = house.join("Bob")
    assert house.server.revoke_participant(ann["participant"]["id"]) == 1
    assert house.key(cookie) not in [row["key"] for row in house.saved()["sign_ins"]]
    house.restart()
    answer = house.session(cookie)
    assert _signed_out(answer) and answer[1]["revoked"] is True
    assert house.session(other)[0] == 200


def test_a_guest_removed_while_still_limited_stays_out(house):
    _status, _data, cookie = house.join()
    house.restart()
    limited = house.session(cookie, build=OLD_BUILD)[1]
    assert house.server.revoke_participant(limited["participant"]["id"]) == 1
    assert _signed_out(house.session(cookie))
    house.restart()
    assert _signed_out(house.session(cookie))


def test_signing_everyone_out_also_ends_those_who_have_not_come_back_yet(house):
    _status, _data, here = house.join()
    _status, _data, away = house.join("Bob")
    house.restart()
    house.session(here)
    old = house.server.pin
    new = house.server.revoke_all()
    assert new != old
    assert house.saved()["sign_ins"] == [] and house.saved()["pin"] == (new if house.pin_required else None)
    assert _signed_out(house.session(away)) and _signed_out(house.session(here))
    house.restart()
    assert _signed_out(house.session(away)) and _signed_out(house.session(here))
    if house.pin_required:
        assert house.server.pin == new and house.join(pin=old)[0] == 401


def test_a_removal_is_written_at_once_and_no_later_write_brings_it_back(house):
    _status, ann, cookie = house.join()
    _status, _bob, other = house.join("Bob")
    kept = house.server.sign_ins
    clock = [kept._beat_at]
    kept._monotonic = lambda: clock[0]
    assert house.ask("POST", "/api/profile", {"name": "Anna"}, cookie=cookie, csrf=ann["csrf"])[0] == 200
    assert house.server.revoke_participant(ann["participant"]["id"]) == 1
    assert house.keys() == [house.key(other)]
    clock[0] += 60
    house.polls()
    assert house.keys() == [house.key(other)]


class Gate:
    """The sign-in lock. It tells when *watched* arrives, and holds that thread until ``go``."""

    def __init__(self, lock) -> None:
        self.lock, self.watched, self.refuse = lock, None, False
        self.arrived, self.go = threading.Event(), threading.Event()

    def __enter__(self):
        if threading.current_thread() is self.watched:
            self.arrived.set()
            if not self.go.wait(20) or self.refuse:
                raise RuntimeError("the test stops this thread, or both would wait for each other")
        return self.lock.__enter__()

    def __exit__(self, *how):
        return self.lock.__exit__(*how)


def _take_turns(house, first, second, *, server_free: bool) -> list:
    """*second* arrives at the sign-in lock while *first* holds it; return what both returned."""
    kept, server = house.server.sign_ins, house.server
    gate, real, out = Gate(kept.lock), kept._wall, {}
    paused, resume = threading.Event(), threading.Event()

    def wall():
        if threading.current_thread() is one and not paused.is_set():
            paused.set()
            resume.wait(20)
        return real()
    one = threading.Thread(target=lambda: out.update(first=first()), daemon=True)
    two = threading.Thread(target=lambda: out.update(second=second()), daemon=True)
    kept.lock, kept._wall, gate.watched = gate, wall, two
    one.start()
    assert paused.wait(20)
    two.start()
    arrived = gate.arrived.wait(20)
    # Whoever waits for the sign-in lock must not hold the server's own lock meanwhile.
    free = not server_free or server._lock.acquire(timeout=5)
    if server_free and free:
        server._lock.release()
    gate.refuse = not free
    gate.go.set()
    resume.set()
    one.join(20)
    two.join(20)
    assert arrived and free and not one.is_alive() and not two.is_alive()
    kept.lock, kept._wall = gate.lock, real
    return [out["first"], out["second"]]


@pytest.mark.parametrize("ending", ["remove", "everyone"])
@pytest.mark.parametrize("step", ["wake", "exchange"])
def test_an_ending_waits_for_a_return_that_is_under_way(house, step, ending):
    _status, _data, ann = house.join()
    _status, _data, bob = house.join("Bob")
    house.restart()
    server, kept, token = house.server, house.server.sign_ins, ann.partition("=")[2]
    gone = house.session(bob if step == "wake" else ann, build=OLD_BUILD)[1]["participant"]["id"]
    fresh, _ended = _take_turns(
        house, lambda: getattr(kept, step)(server, token, "127.0.0.1"),
        (lambda: server.revoke_participant(gone)) if ending == "remove" else server.revoke_all, server_free=True)
    now = f"{ann.partition('=')[0]}={fresh}" if step == "exchange" else ann
    left = [] if ending == "everyone" else [house.key(ann if step == "wake" else bob)]
    assert (step == "exchange") == bool(fresh)
    assert house.keys() == left
    for _again in range(2):
        for cookie in {ann, now, bob}:
            assert (house.session(cookie, build=OLD_BUILD)[0] == 200) is (house.key(cookie) in left)
        house.restart()


def test_a_return_waits_for_signing_everyone_out(house):
    _status, _data, cookie = house.join()
    house.restart()
    server, kept, token = house.server, house.server.sign_ins, cookie.partition("=")[2]
    _take_turns(house, server.revoke_all, lambda: kept.wake(server, token, "127.0.0.1"), server_free=False)
    assert _signed_out(house.session(cookie)) and house.keys() == [] and house.names() == []


def test_a_removal_during_a_delayed_write_is_written_after_it(house):
    _status, ann, cookie = house.join()
    kept, server = house.server.sign_ins, house.server
    _take_turns(house, lambda: kept.save(server), lambda: server.revoke_participant(ann["participant"]["id"]),
                server_free=True)
    assert house.keys() == [] and _signed_out(house.session(cookie))


@pytest.mark.parametrize("first", [True, False])
def test_switching_the_pin_on_or_off_signs_everyone_out(tmp_path, first):
    house = House(tmp_path, pin_required=first)
    try:
        _status, _data, cookie = house.join()
        house.stop()
        house.pin_required = not first
        house.start()
        assert _signed_out(house.session(cookie))
        assert (house.saved()["pin"] is None) is first
    finally:
        house.stop()


def test_a_pin_chosen_at_the_start_is_a_change_of_pin(pin_house):
    _status, _data, cookie = pin_house.join()
    pin_house.restart(chosen_pin=pin_house.server.pin)
    status, _data, set_cookie = pin_house.session(cookie)
    assert status == 200
    other = "111111" if pin_house.server.pin != "111111" else "222222"
    pin_house.restart(chosen_pin=other)
    assert pin_house.server.pin == other
    assert _signed_out(pin_house.session(set_cookie.split(";", 1)[0]))


# --- a disk that fails ---------------------------------------------------------------------


def _no_writing(monkeypatch):
    def refuse(_path, _data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(cache_privacy, "write_private_json_atomic", refuse)


def _host(house):
    house.on_host = True
    _status, data, cookie = house.join("Host")
    house.on_host = False
    return lambda body: house.ask("POST", "/api/room/access", body, cookie=cookie, csrf=data["csrf"])


@pytest.mark.parametrize("ending", ["remove", "sign_out_all"])
def test_when_an_ending_cannot_be_written_the_whole_file_goes(house, monkeypatch, ending):
    access = _host(house)
    _status, ann, cookie = house.join()
    _no_writing(monkeypatch)
    body = {"op": ending, "participant_id": ann["participant"]["id"], "confirmed": True}
    status, answer, _cookie = access(body)
    assert status == 200 and "unsaved" not in answer
    assert not house.path.exists()
    monkeypatch.undo()
    house.restart()
    assert _signed_out(house.session(cookie))


@pytest.mark.parametrize("ending", ["remove", "sign_out_all"])
def test_the_host_is_told_when_the_file_cannot_even_be_deleted(house, monkeypatch, ending):
    access = _host(house)
    _status, ann, cookie = house.join()
    with monkeypatch.context() as broken:
        _no_writing(broken)
        broken.setattr(portal_sign_ins.SignIns, "_delete", lambda _self: False)
        status, answer, _cookie = access({"op": ending, "participant_id": ann["participant"]["id"], "confirmed": True})
        assert status == 200 and "after a restart" in answer["unsaved"]
        assert _signed_out(house.session(cookie))
    # It is tried again by itself, and then the ending holds over a restart too.
    kept = house.server.sign_ins
    beat = kept._beat_at
    kept._monotonic = lambda: beat + portal_sign_ins.RETRY_SECONDS + 1
    house.polls()
    assert not kept.unsaved
    house.restart()
    assert _signed_out(house.session(cookie))


def test_the_folder_is_synced_after_the_file_is_replaced_and_after_it_is_deleted(house, monkeypatch):
    _status, ann, cookie = house.join()
    _status, bob, other = house.join("Bob")
    seen = []
    monkeypatch.setattr(store, "_fsync_dir", lambda folder: seen.append(
        (Path(folder), house.keys() if house.path.exists() else None)))
    assert house.server.revoke_participant(ann["participant"]["id"]) == 1
    assert seen[-1:] == [(house.path.parent, [house.key(other)])]
    _no_writing(monkeypatch)
    assert house.server.revoke_participant(bob["participant"]["id"]) == 1
    assert seen[-1] == (house.path.parent, None)


def test_joining_works_when_nothing_can_be_saved(house, monkeypatch):
    _no_writing(monkeypatch)
    status, _data, cookie = house.join()
    assert status == 200 and house.session(cookie)[0] == 200


# --- what a limited session may do ---------------------------------------------------------


def _writes() -> list[portal_routing.Route]:
    return [route for route in portal_routing.ROUTES if route.method != "GET"]


def _path(route) -> str:
    return route.path + ("0123456789abcdef" if route.prefix else "")


def _older_page(house):
    """The sign-in of a page that an update left open."""
    _status, _data, cookie = house.join()
    house.restart()
    status, data, set_cookie = house.session(cookie, build=OLD_BUILD)
    assert status == 200 and data["limited"] is True and set_cookie == ""
    return cookie, data["csrf"]


def _refused(answer) -> bool:
    return answer[0] == 409 and answer[1].get("code") == "client_reload_required"


def test_a_saved_cookie_opens_nothing_before_the_session_is_read(house):
    _status, _data, cookie = house.join()
    house.restart()
    for route in portal_routing.ROUTES:
        if route.auth and route.path != "/api/session":
            status, data, _cookie = house.ask(route.method, _path(route), cookie=cookie, csrf="x")
            assert status in (400, 401, 403, 404), (route.method, route.path, status, data)
    assert house.names() == [] and house.rig.calls == []


@pytest.mark.parametrize("build", ["older", "current"])
def test_a_limited_session_can_change_nothing(house, build):
    """Every changing route in the table, so that a route added later is refused unless it is listed."""
    cookie, csrf = _older_page(house)
    named = OLD_BUILD if build == "older" else portal.page_build()
    accepted = {route.path for route in _writes() if route.path != "/api/login"
                and not _refused(house.ask(route.method, _path(route), cookie=cookie, csrf=csrf, build=named))}
    assert accepted == MAY - {"/api/login"}
    assert len(_writes()) > 40 and house.rig.calls == []


def test_the_short_list_names_only_routes_that_exist():
    assert portal_sign_ins.LIMITED_ROUTES == MAY
    assert MAY <= {route.path for route in _writes()}


def test_an_ordinary_session_is_not_limited(house):
    """The one new check, asked directly for every changing route."""
    limited, _csrf = _older_page(house)
    _status, _data, ordinary = house.join("Bob")

    def stopped(cookie: str | None) -> set[str]:
        out = set()
        for route in _writes():
            handler = portal._Handler.__new__(portal._Handler)
            handler.server, handler.headers, handler.path = house.server, {"Cookie": cookie or ""}, route.path
            handler._reload_required = handler._discard_denied_body = lambda: False
            handler._secure = lambda: False
            if handler._limited_refused():
                out.add(route.path)
        return out

    assert stopped(ordinary) == set() and stopped(None) == set()
    assert stopped(limited) == {route.path for route in _writes()} - MAY


QUIZ = "/superquiz"
QUIZ_ACTIONS = ("answer", "close", "invite", "join", "leave", "next", "react", "ready", "remove", "replay", "reveal",
                "start")
QUIZ_ROUTES = [QUIZ + path for path in (
    "/api/questions", "/api/rooms", "/api/presence", "/api/presence/leave", "/api/sources", "/api/daily",
    *(f"/api/rooms/ABCD/{action}" for action in QUIZ_ACTIONS))]


@pytest.fixture()
def quiz():
    portal_superquiz_http.reset_for_tests()
    yield
    portal_superquiz_http.reset_for_tests()


def test_the_quiz_routes_answer_a_limited_session_as_they_answer_anyone(pin_house, quiz):
    """The quiz needs no room session, so a limited one neither stops it nor helps it."""
    cookie, csrf = _older_page(pin_house)
    for path in QUIZ_ROUTES:
        nobody = pin_house.ask("POST", path, {}, build=OLD_BUILD)
        limited = pin_house.ask("POST", path, {}, cookie=cookie, csrf=csrf, build=OLD_BUILD)
        assert not _refused(limited) and limited[0] == nobody[0], (path, limited)
        assert limited[1].get("error") == nobody[1].get("error") != "Not found"
        assert "session" not in limited[2]
    assert pin_house.server.session_is_limited(cookie.partition("=")[2]) and pin_house.rig.calls == []


def test_a_quiz_route_that_is_not_listed_answers_nobody(pin_house, quiz, monkeypatch):
    """So the list is complete: a route added to the quiz works for no one until it is listed."""
    reached = []
    monkeypatch.setattr(portal_superquiz_http, "_post", lambda handler, rest: (
        reached.append(rest), portal_superquiz_http._fail(handler, "reached", 400)))
    for path in (*QUIZ_ROUTES, QUIZ + "/api/other", QUIZ + "/api/rooms/ABCD/other"):
        status, answer, _cookie = pin_house.ask("POST", path, {})
        assert (status, answer["error"]) == ((400, "reached") if path in QUIZ_ROUTES else (404, "Not found"))
    assert [QUIZ + rest for rest in reached] == QUIZ_ROUTES


def test_no_quiz_route_asks_for_the_room_session(pin_house, quiz, monkeypatch):
    cookie, csrf = _older_page(pin_house)
    route, asked, served, finished = portal_superquiz_http.route, [], [], threading.Semaphore(0)

    def watched(handler, method, path):
        read = handler._cookie_token
        served.append(path)
        handler._cookie_token = lambda: (asked.append(path), read())[1]
        try:
            return route(handler, method, path)
        finally:
            del handler._cookie_token
            finished.release()      # the answer reaches the browser before this
    monkeypatch.setattr(portal_superquiz_http, "route", watched)
    for path in QUIZ_ROUTES:
        pin_house.ask("POST", path, {}, cookie=cookie, csrf=csrf, build=OLD_BUILD)
        assert finished.acquire(timeout=20)
    assert served == QUIZ_ROUTES and asked == []


@pytest.mark.parametrize("method, path", [
    *(("POST", path) for path in (
        QUIZ, QUIZ + "/", QUIZ + "/api/action", QUIZ + "/../api/action", QUIZ + "/%2e%2e/api/action",
        QUIZ + "/api/rooms/../../../api/action", QUIZ + "//api/rooms", "//api/action", QUIZ + "/api/rooms/",
        QUIZ + "/api/rooms/ABCD", QUIZ + "/api/rooms/ABCD/other", QUIZ + "/api/rooms/ABCD/start/",
        QUIZ + "/api/rooms/AB%2fCD/start", QUIZ + "%2fapi/rooms", QUIZ + "/api/rooms;x", "/SuperQuiz/api/rooms",
        "/api/action?" + QUIZ + "/api/rooms", "/api/action#" + QUIZ + "/api/rooms", QUIZ + "/api/rooms%00")),
    *((method, path) for method in ("PUT", "DELETE") for path in (QUIZ_ROUTES[0], QUIZ_ROUTES[-1]))])
def test_no_other_path_passes_as_a_quiz_route(pin_house, method, path):
    cookie, csrf = _older_page(pin_house)
    assert _refused(pin_house.ask(method, path, {}, cookie=cookie, csrf=csrf, build=OLD_BUILD))
    assert pin_house.rig.calls == []


def test_two_slashes_at_the_start_reach_the_quiz_route_or_nothing(pin_house, quiz):
    """Python's own server reads two slashes at the start as one, before SmoothCast sees the path."""
    cookie, csrf = _older_page(pin_house)
    answer = pin_house.ask("POST", "//superquiz/api/rooms", {}, cookie=cookie, csrf=csrf, build=OLD_BUILD)
    assert _refused(answer) or (answer[0] == 201 and "host_token" in answer[1])
    assert pin_house.rig.calls == [] and "session" not in answer[2]


@pytest.mark.parametrize("path", SEARCHES)
def test_an_older_page_may_search_and_the_ordinary_checks_still_apply(house, path):
    cookie, csrf = _older_page(house)
    body = {"q": "Sintel"}
    assert not _refused(house.ask("POST", path, body, cookie=cookie, csrf=csrf, build=OLD_BUILD))
    assert _refused(house.ask("POST", path, body, cookie=cookie, csrf=csrf, build=OLD_BUILD, schema=99))
    assert _refused(house.ask("POST", path, body, cookie=cookie, csrf=csrf, build=""))
    assert house.ask("POST", path, body, cookie=cookie, csrf="wrong", build=OLD_BUILD)[0] == 403
    assert house.ask("POST", path, body, cookie=cookie, csrf=csrf, build=OLD_BUILD,
                     origin="http://elsewhere.example")[0] == 403
    _status, bob, ordinary = house.join("Bob")
    assert _refused(house.ask("POST", path, body, cookie=ordinary, csrf=bob["csrf"], build=OLD_BUILD))


@pytest.mark.parametrize("how", [{"build": OLD_BUILD}, {"build": ""}, {"schema": 99}, {"schema": ""}])
def test_only_a_page_of_this_build_gets_a_full_session(house, how):
    _status, _data, cookie = house.join()
    house.restart()
    status, data, set_cookie = house.session(cookie, **how)
    assert status == 200 and data["limited"] is True and set_cookie == ""
    status, data, set_cookie = house.session(cookie)
    assert status == 200 and data["limited"] is False and set_cookie
    assert house.names() == ["Ann"] and len(house.joined()) == 1


def test_an_older_page_cannot_join_its_way_to_a_full_session(house):
    cookie, _csrf = _older_page(house)
    answer = house.ask("POST", "/api/login", {"pin": house.server.pin, "name": "Ann"}, cookie=cookie, build=OLD_BUILD)
    assert _refused(answer) and answer[2] == ""
    assert house.server.session_is_limited(cookie.partition("=")[2])


def test_a_full_session_gets_a_new_token_too(house):
    _status, _data, cookie = house.join()
    house.restart()
    limited = house.session(cookie, build=OLD_BUILD)[1]["csrf"]
    _status, full, set_cookie = house.session(cookie)
    fresh = set_cookie.split(";", 1)[0]
    assert limited and full["csrf"] != limited
    for token, answer in ((limited, 403), (full["csrf"], 202)):
        assert house.ask("POST", "/api/action", {"action": "play_pause"}, cookie=fresh, csrf=token)[0] == answer


def test_uploads_move_to_the_new_cookie_and_the_old_streams_close(house):
    _status, _data, cookie = house.join()
    house.restart()
    moved, closed = [], []
    house.server.uploads = SimpleNamespace(sweep_stale_soon=lambda: None,
                                           rebind_recovered_owner=lambda old, new: moved.append((old, new)))
    house.server.mesh_feed = SimpleNamespace(close_keys=lambda keys: closed.extend(keys))
    try:
        fresh = house.session(cookie)[2].split(";", 1)[0]
    finally:
        house.server.uploads = house.server.mesh_feed = None
    assert fresh and moved == [(cookie.partition("=")[2], fresh.partition("=")[2])]
    assert closed == [house.key(cookie)]


def test_a_full_house_keeps_a_sign_in_waiting(house, monkeypatch):
    _status, _data, cookie = house.join()
    house.restart()
    house.join("Bob")
    monkeypatch.setattr(portal, "MAX_SESSIONS", 1)
    assert _signed_out(house.session(cookie))
    assert house.names() == ["Bob"] and house.key(cookie) in house.server.sign_ins.waiting
    monkeypatch.undo()
    assert house.session(cookie)[0] == 200


# --- who someone is ------------------------------------------------------------------------


def test_the_host_comes_back_as_host_only_on_the_host_computer(house):
    house.on_host = True
    _status, _data, cookie = house.join("Host")
    house.restart()
    older = house.session(cookie, build=OLD_BUILD)[1]
    assert older["limited"] is True and older["room"]["can_rename"] is False, "no host rights while limited"
    status, data, set_cookie = house.session(cookie)
    fresh = set_cookie.split(";", 1)[0]
    assert status == 200 and data["room"]["can_rename"] is True
    house.restart()
    house.on_host = False
    assert _signed_out(house.session(fresh))
    assert house.saved()["sign_ins"] == [] and house.names() == []
    house.on_host = True
    assert _signed_out(house.session(fresh)), "the first try from elsewhere ended it"


def test_a_limited_host_session_ends_when_another_computer_asks_for_it_in_full(house):
    house.on_host = True
    _status, _data, cookie = house.join("Host")
    house.restart()
    house.session(cookie, build=OLD_BUILD)
    house.on_host = False
    assert _signed_out(house.session(cookie))
    assert house.saved()["sign_ins"] == [] and house.names() == []


def test_a_saved_host_does_not_even_come_back_limited_on_another_computer(house):
    house.on_host = True
    _status, _data, cookie = house.join("Host")
    house.restart()
    house.on_host = False
    assert _signed_out(house.session(cookie, build=OLD_BUILD))
    assert house.saved()["sign_ins"] == [] and house.names() == [] and not house.server.sign_ins.waiting


def test_a_guest_never_comes_back_as_host(house):
    _status, _data, cookie = house.join()
    house.restart()
    house.on_host = True
    status, data, _cookie = house.session(cookie)
    assert status == 200 and data["room"]["can_rename"] is False


def test_a_wrong_pin_on_the_host_computer_does_not_cost_a_guest_the_sign_in(pin_house):
    _status, _data, cookie = pin_house.join()
    pin_house.restart()
    pin_house.on_host = True
    wrong = "111111" if pin_house.server.pin != "111111" else "222222"
    assert pin_house.join(pin=wrong, cookie=cookie)[0] == 401
    assert pin_house.session(cookie)[0] == 200


def test_a_locked_room_stays_closed_and_opens_again(house):
    _status, _data, cookie = house.join()
    house.policy.write_text(json.dumps({"default_role": "viewer", "locked": True}))
    house.restart()
    assert _signed_out(house.session(cookie))
    house.policy.write_text(json.dumps({"default_role": "viewer", "locked": False}))
    assert house.session(cookie)[0] == 200


# --- nothing leaks -------------------------------------------------------------------------


def test_no_cookie_token_or_pin_in_the_log_or_an_answer(pin_house, monkeypatch, tmp_path):
    written: list[str] = []
    for name in ("log", "log_throttled"):
        monkeypatch.setattr(error_log, name, lambda *args, **how: written.append(f"{args} {how} {sys.exc_info()}"))
    _status, data, cookie = pin_house.join()
    secrets = [cookie.partition("=")[2], data["csrf"], pin_house.server.pin, pin_house.key(cookie)]
    with monkeypatch.context() as broken:
        _no_writing(broken)
        pin_house.server.sign_ins.save(pin_house.server)
        pin_house.server.revoke_participant(data["participant"]["id"])
    _status, data, cookie = pin_house.join()
    secrets += [cookie.partition("=")[2], data["csrf"], pin_house.key(cookie)]
    answers = [pin_house.session(cookie, build=OLD_BUILD)[1].get("error", "")]
    pin_house.stop()
    pin_house.path.write_bytes(pin_house.path.read_bytes()[:-9])
    pin_house.start()
    answers.append(json.dumps(pin_house.session(cookie)[1]))
    assert any("cannot be used" in line for line in written) and any("could not be saved" in line for line in written)
    text = "\n".join(written + answers)
    assert [secret for secret in secrets if secret in text] == []
