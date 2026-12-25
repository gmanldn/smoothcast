"""SuperQuiz easter egg (#9442): page, offline questions, Wi-Fi rooms and portal boundaries."""
from __future__ import annotations

import json
import re

import pytest

import portal
import portal_superquiz_http as superquiz
import superquiz_questions as questions
from test_portal import PortalRig


@pytest.fixture()
def rig():
    superquiz.reset_for_tests()
    r = PortalRig()
    yield r
    r.server.shutdown()
    r.server.server_close()
    superquiz.reset_for_tests()


def call(rig, method, path, body=None, **headers):
    origin = None if method == "GET" else f"http://{rig.host}"
    status, raw, response_headers = rig.request(
        method, "/superquiz" + path, body, origin=origin,
        content_type=None if body is None else "application/json",
        extra_headers={name.replace("_", "-"): value for name, value in headers.items()} or None)
    kind = response_headers.get("Content-Type", "")
    return status, (json.loads(raw) if kind.startswith("application/json") and raw else raw), response_headers


def test_page_is_served_without_a_session_in_smoothcast_colours(rig):
    status, body, headers = call(rig, "GET", "/")
    page = body.decode("utf-8")
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert "<title>SuperQuiz · SmoothCast</title>" in page and 'id="sc-home" class="icon-btn" href="/"' in page
    assert "--accent:#32CFDB" in page and "--bg-1:#141A21" in page          # SmoothCast palette
    assert "#8fe1ff" not in page and "Trebuchet" not in page               # the original's palette is gone
    assert "$version" not in page and "$category_options" not in page and "$$" not in page
    assert page.count('<option value="History">History</option>') == 2   # solo and room topic lists
    assert "Set-Cookie" not in headers and "no-store" in headers["Cache-Control"]


def test_page_loads_nothing_from_another_origin():
    page = superquiz.page_html()
    assert not re.search(r"""<(?:script|link|img|iframe|audio|video|source)\b[^>]*\b(?:src|href)=["']https?://""", page)
    assert "@import" not in page and "url(http" not in page


def test_bare_path_redirects_to_the_page(rig):
    status, _, headers = rig.request("GET", "/superquiz")
    assert status == 308 and headers["Location"] == "/superquiz/"


def test_settings_pane_carries_the_quiet_link():
    page = portal._HTML_RAW
    start = page.index('<section id="advancedPanel"')
    link = page.index('<a id="superQuizLink" href="/superquiz/" target="_blank" rel="noopener"')
    assert link > start and page[link:link + 400].count("SuperQuiz?...</a>") == 1


def test_catalogue_is_offline_complete_and_well_formed():
    catalogue = questions._load_local_question_catalog()
    assert len(catalogue) == 385 and len(questions._quiz_category_names()) == 11
    for item in catalogue:
        assert item["question"].strip() and item["answer"].strip() and item["category"].strip()
        assert item["difficulty"] in {"easy", "medium", "hard"} and len(item["incorrect_answers"]) >= 1
        assert item["answer"] not in item["incorrect_answers"]


def test_solo_questions_respect_count_topic_difficulty_and_exclusions(rig):
    status, body, headers = call(rig, "POST", "/api/questions", {"count": 10, "category": "History", "difficulty": "hard"})
    assert status == 200 and body["count"] == len(body["questions"]) == 10 and body["reused_count"] == 0
    assert {q["category"] for q in body["questions"]} == {"History"} and {q["difficulty"] for q in body["questions"]} == {"hard"}
    assert len({q["question"] for q in body["questions"]}) == 10
    assert "superquiz_last_opening=" in headers["Set-Cookie"] and "Path=/superquiz/" in headers["Set-Cookie"]
    seen = [[q["question"], q["answer"], q["category"]] for q in body["questions"]]
    again = call(rig, "POST", "/api/questions", {"count": 10, "difficulty": "hard", "exclude_questions": seen})[1]
    assert again["count"] == 10 and again["reused_count"] == 0
    assert not {q["question"] for q in again["questions"]} & {q["question"] for q in body["questions"]}


def test_challenge_is_the_curated_medium_and_hard_deck(rig):
    body = call(rig, "POST", "/api/questions", {"count": 30, "difficulty": "challenge"})[1]
    assert body["count"] == 30 and {q["difficulty"] for q in body["questions"]} <= {"medium", "hard"}


def test_a_narrow_topic_recycles_seen_questions_only_after_unseen_ones_run_out(rig):
    everything = call(rig, "POST", "/api/questions", {"count": 100, "category": "Food"})[1]["questions"]
    seen = [[q["question"], q["answer"], q["category"]] for q in everything[:-2]]
    body = call(rig, "POST", "/api/questions", {"count": 6, "category": "Food", "exclude_questions": seen})[1]
    assert body["count"] == 6 and body["unseen_count"] == 2 and body["reused_count"] == 4 and body["question_memory_reset"]
    assert len({q["question"] for q in body["questions"]}) == 6


@pytest.mark.parametrize("payload, message", [
    ({"count": 0}, "count must be a positive integer"),
    ({"count": True}, "count must be a positive integer"),
    ({"count": 5, "difficulty": "impossible"}, "difficulty must be challenge, mixed, easy, medium or hard"),
])
def test_bad_question_requests_are_refused_in_plain_words(rig, payload, message):
    status, body, _ = call(rig, "POST", "/api/questions", payload)
    assert status == 400 and body == {"error": message}


def test_count_is_capped(rig):
    assert call(rig, "POST", "/api/questions", {"count": 10_000})[1]["count"] <= questions.MAX_QUESTION_COUNT


def test_mutations_need_a_same_origin_json_request(rig):
    path = "/superquiz/api/rooms"
    assert rig.request("POST", path, {"count": 3})[0] == 403                                       # no Origin
    assert rig.request("POST", path, {"count": 3}, origin="http://evil.example")[0] == 403         # hostile page
    status, raw, _ = rig.request("POST", path, '{"count": 3}', origin=f"http://{rig.host}", content_type="text/plain")
    assert status == 415 and json.loads(raw) == {"error": "Requests must be JSON"}                 # form-style post
    assert rig.request("GET", "/superquiz/", host="evil.example")[0] == 400                        # DNS rebinding
    assert superquiz.room_store().list_open() == []


def test_oversized_and_malformed_bodies_are_refused_without_a_traceback(rig):
    status, body, _ = call(rig, "POST", "/api/rooms", {"host_name": "x" * (superquiz.MAX_BODY + 1)})
    assert status == 413 and "Traceback" not in json.dumps(body)
    status, raw, _ = rig.request("POST", "/superquiz/api/rooms", "[1, 2]", origin=f"http://{rig.host}",
                                 content_type="application/json")
    assert status == 400 and "error" in json.loads(raw)


def test_unknown_paths_and_rooms_are_plain_404s(rig):
    assert call(rig, "GET", "/api/nope")[0] == 404
    assert call(rig, "GET", "/api/rooms/ZZZZZZ")[0] == 404
    assert call(rig, "POST", "/api/rooms/ZZZZZZ/dance", {})[0] == 404
    assert call(rig, "GET", "/../api/status")[0] in (400, 401, 403, 404)


def test_a_full_wifi_round_from_lobby_to_review(rig):
    status, room, _ = call(rig, "POST", "/api/rooms", {"count": 2, "host_name": "Ada", "formats": ["multiple_choice"]})
    assert status == 201 and re.fullmatch(r"[A-HJ-NP-Z2-9]{6}", room["code"])
    code, host = room["code"], room["host_token"]
    assert [r["code"] for r in call(rig, "GET", "/api/rooms")[1]["rooms"]] == [code]
    status, joined, _ = call(rig, "POST", f"/api/rooms/{code}/join", {"name": "Grace"})
    assert status == 201
    player = joined["player_id"]
    lobby = call(rig, "GET", f"/api/rooms/{code}", X_SuperQuiz_Player=player)[1]
    assert sorted(p["name"] for p in lobby["players"]) == ["Ada", "Grace"]
    assert call(rig, "POST", f"/api/rooms/{code}/start", {"host_token": "wrong"})[0] == 403
    assert call(rig, "POST", f"/api/rooms/{code}/ready", {"player_id": player, "ready": True},
                X_SuperQuiz_Player=player)[0] == 200
    started = call(rig, "POST", f"/api/rooms/{code}/start", {"host_token": host})
    assert started[0] == 200, started[1]
    live = call(rig, "GET", f"/api/rooms/{code}", X_SuperQuiz_Player=player)[1]
    assert live["state"] == "playing" and live["question_count"] == 2 and "answer" not in live["question"]
    # a player cannot answer for somebody else: the id in the body must match the session header
    assert call(rig, "POST", f"/api/rooms/{code}/answer", {"player_id": player, "answer": "x"})[0] == 403
    option = live["question"]["options"][0]
    assert call(rig, "POST", f"/api/rooms/{code}/answer",
                {"player_id": player, "answer": option, "question_index": live["question_index"], "round": live["round"]},
                X_SuperQuiz_Player=player)[0] == 200
    assert call(rig, "POST", f"/api/rooms/{code}/close", {"host_token": host})[0] == 200
    assert call(rig, "GET", f"/api/rooms/{code}", X_SuperQuiz_Player=player)[0] in (403, 404)


def test_presence_lists_nearby_players_and_delivers_an_invitation(rig):
    first = call(rig, "POST", "/api/presence", {"name": "Ada"})[1]
    second = call(rig, "POST", "/api/presence", {"name": "Grace"})[1]
    nearby = call(rig, "GET", "/api/presence")[1]["players"]
    assert sorted(p["name"] for p in nearby) == ["Ada", "Grace"] and first["secret"] != second["secret"]
    assert first["secret"] not in json.dumps(nearby) and second["secret"] not in json.dumps(nearby)
    assert call(rig, "POST", "/api/presence/leave", {}, X_SuperQuiz_Presence=first["secret"])[1] == {"left": True}
    assert [p["name"] for p in call(rig, "GET", "/api/presence")[1]["players"]] == ["Grace"]


def test_network_details_never_trust_the_host_header_and_lan_discovery_is_off(rig):
    details = call(rig, "GET", "/api/network")[1]
    assert details["join_path"] == "/superquiz/" and details["port"] == rig.port
    assert details["join_url"] == "" or details["join_url"].endswith(f":{rig.port}/superquiz/?room=")
    assert call(rig, "GET", "/api/lan")[1] == {"enabled": False, "servers": []}
    lan = superquiz.network_details("192.168.1.20", 8080)
    assert lan["join_url"] == "http://192.168.1.20:8080/superquiz/?room=" and lan["lan_address_available"]
    assert superquiz.network_details("127.0.0.1", 8080)["lan_enabled"] is False


def test_the_feature_makes_no_outbound_request_and_writes_nothing():
    import pathlib
    for name in ("portal_superquiz_http", "superquiz_questions", "superquiz_rooms", "superquiz_presence"):
        source = pathlib.Path(__import__(name).__file__).read_text(encoding="utf-8")
        for banned in (r"urllib\.request", r"urlopen", r"http\.client", r"\bimport requests\b", r"(?<![\w.])open\(",
                       r"write_text", r"write_bytes", r"threading\.Thread"):
            assert not re.search(banned, source), (name, banned)


def test_the_room_and_session_are_untouched_by_the_quiz(rig):
    call(rig, "POST", "/api/rooms", {"count": 1})
    call(rig, "POST", "/api/questions", {"count": 1})
    assert rig.calls == []                                   # nothing reached the room's dispatch
    assert rig.request("GET", "/api/status")[0] in (401, 403)  # and the quiz grants no session
