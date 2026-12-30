"""SuperQuiz LAN limits: host-only source switch, per-device caps and bounded slow bodies."""
from __future__ import annotations

import socket

import pytest

import portal_superquiz_http as superquiz
import superquiz_bank
import superquiz_daily
import superquiz_presence
import superquiz_rooms
import test_superquiz

call, rig = test_superquiz.call, test_superquiz.rig   # shared portal fixture
QUESTION = {"question": "q", "answer": "a", "incorrect_answers": ["b"], "category": "c"}


def test_only_the_host_computer_may_switch_live_sources(rig, tmp_path, monkeypatch):
    bank = superquiz_bank.Bank(tmp_path)
    superquiz_bank.install(bank)
    assert call(rig, "POST", "/api/sources", {"online": False})[1]["can_switch"] is True
    monkeypatch.setattr(rig.server, "is_host_client", lambda _: False)
    status, body, _ = call(rig, "POST", "/api/sources", {"online": True})
    assert status == 403 and "computer running SmoothCast" in body["error"] and bank.online is False
    assert call(rig, "GET", "/api/sources")[1]["can_switch"] is False
    assert call(rig, "POST", "/api/questions", {"count": 1})[0] == 200   # guests still just play


def test_a_busy_device_is_refused_while_the_others_keep_playing(rig, monkeypatch):
    peer = ["192.168.1.66"]
    monkeypatch.setattr(superquiz, "_peer", lambda _handler: peer[0])
    monkeypatch.setitem(superquiz.RATES, "deck", (2, 0.0))
    assert [call(rig, "POST", "/api/questions", {"count": 1})[0] for _ in range(3)] == [200, 200, 429]
    for index in range(12):   # a family of devices, each with its own allowance
        peer[0] = f"192.168.1.{index}"
        assert call(rig, "POST", "/api/questions", {"count": 1})[0] == 200
        assert call(rig, "POST", "/api/rooms", {"count": 1})[0] == 201


def test_the_rate_allowance_refills_with_time():
    now = [0.0]
    limiter = superquiz.Limiter(clock=lambda: now[0])
    burst, rate = superquiz.RATES["room"]
    assert all(limiter.allow("room", "a") for _ in range(burst))
    assert not limiter.allow("room", "a") and limiter.allow("room", "b")
    now[0] += 1 / rate
    assert limiter.allow("room", "a")


def test_one_device_replaces_only_its_own_rooms_and_nearby_entries():
    rooms = superquiz_rooms.RoomStore()
    family = rooms.create([QUESTION], "Family", owner="family")["code"]
    flood = [rooms.create([QUESTION], "x", owner="flood")["code"] for _ in range(superquiz_rooms.MAX_ROOMS + 5)]
    open_codes = {room["code"] for room in rooms.list_open()}
    assert family in open_codes and len(open_codes & set(flood)) <= superquiz_rooms.MAX_ROOMS_PER_OWNER
    assert flood[-1] in open_codes

    nearby = superquiz_presence.PresenceStore()
    mine = nearby.heartbeat("", "Family", owner="family")["id"]
    for index in range(superquiz_presence.MAX_PRESENCE + 5):
        nearby.heartbeat("", f"x{index}", owner="flood")
    players = nearby.nearby()
    assert mine in {p["id"] for p in players}
    assert len(players) == 1 + superquiz_presence.MAX_PRESENCE_PER_OWNER
    assert all(set(p) == {"id", "name"} for p in players)


def test_one_device_cannot_push_every_other_score_off_the_daily_board():
    board = superquiz_daily.Board()
    board.submit("Family", 10, 1, owner="family")
    cap = superquiz_daily.MAX_NAMES_PER_OWNER
    for index in range(cap):
        board.submit(f"x{index}", superquiz_daily.MAX_SCORE, 10, owner="flood")
    with pytest.raises(ValueError):
        board.submit("one more", superquiz_daily.MAX_SCORE, 10, owner="flood")
    board.submit("x0", superquiz_daily.MAX_SCORE, 10, owner="flood")   # a known name may replay
    assert "Family" in {entry["name"] for entry in board.scores()}


def test_a_stalled_question_body_is_dropped_after_a_total_budget(rig, monkeypatch):
    monkeypatch.setattr(superquiz, "BODY_SECONDS", 0.3)
    host, port = rig.server.server_address[:2]
    with socket.create_connection((host, port), timeout=20) as client:
        client.sendall((f"POST /superquiz/api/questions HTTP/1.1\r\nHost: {rig.host}\r\n"
                        f"Origin: http://{rig.host}\r\nContent-Type: application/json\r\n"
                        "Content-Length: 100\r\n\r\n{").encode("ascii"))
        assert client.recv(64).startswith(b"HTTP/1.1 408")


@pytest.mark.parametrize("token", ["\u00e9", "\ud800", "wrong"])
def test_any_wrong_host_token_is_refused_and_never_a_server_error(rig, token):
    room = call(rig, "POST", "/api/rooms", {"count": 1})[1]
    path = f"/api/rooms/{room['code']}"
    for action in ("invite", "start", "remove", "reveal", "next", "replay", "close"):
        assert call(rig, "POST", f"{path}/{action}", {"host_token": token, "round": 1})[0] == 403, action
    if token != "\ud800":   # a header cannot carry it
        for read in ("", "/review"):
            assert call(rig, "GET", path + read, X_SuperQuiz_Host=token)[0] == 403, read
    assert call(rig, "POST", path + "/start", {"host_token": room["host_token"], "round": 1})[0] == 200
