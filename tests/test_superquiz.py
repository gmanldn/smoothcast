"""SuperQuiz easter egg (#9442, #9458): page, live and packaged questions, rooms and portal boundaries."""
from __future__ import annotations

import datetime
import json
import re
from collections import Counter

import pytest

import portal
import portal_superquiz_http as superquiz
import superquiz_bank
import superquiz_daily
import superquiz_fetch
import superquiz_providers as providers
import superquiz_questions as questions
import superquiz_rooms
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
    assert "<title>SuperQuiz · SmoothCast</title>" in page and 'class="icon-btn" id="sc-home" href="/"' in page
    assert "--accent:#32CFDB" in page and "--bg:#141A21" in page and "--card:#202830" in page   # SmoothCast palette
    assert "__VERSION__" not in page and f'const VERSION = "{questions.VERSION}"' in page
    assert "innerHTML" not in page and "document.write" not in page     # source text is never parsed as markup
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
    # Decks may only grow: a floor catches a dropped deck without failing every time one is added (#10438).
    assert len(catalogue) >= 4353 and len(questions._quiz_category_names()) >= 44
    prompts = Counter(questions._prompt_key(item["question"]) for item in catalogue)
    assert [prompt for prompt, times in prompts.items() if times > 1] == []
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


def test_a_narrow_topic_never_recycles_seen_questions(rig):
    # The whole pool, not one deck: Food outgrew the 100-question request cap (#10438).
    everything = [q for q in questions._load_local_question_catalog() if questions._category_matches("Food", q["category"])]
    seen = [[q["question"], q["answer"], q["category"]] for q in everything[:-2]]
    body = call(rig, "POST", "/api/questions", {"count": 6, "category": "Food", "exclude_questions": seen})[1]
    assert body["count"] == body["unseen_count"] == 2 and body["reused_count"] == 0
    assert not body["question_memory_reset"]
    assert {q["question"] for q in body["questions"]} == {q["question"] for q in everything[-2:]}
    spent = call(rig, "POST", "/api/questions", {"count": 6, "category": "Food", "exclude_questions":
                 [[q["question"], q["answer"], q["category"]] for q in everything]})[1]
    assert spent["questions"] == [] and spent["reused_count"] == 0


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


def test_a_guest_who_leaves_the_lobby_frees_the_seat_and_nobody_else_can_do_it_for_them(rig):
    room = call(rig, "POST", "/api/rooms", {"count": 2, "host_name": "Ada"})[1]
    path, host = f"/api/rooms/{room['code']}", room["host_player_id"]

    def join():
        return call(rig, "POST", path + "/join", {"name": "Grace"})[1]["player_id"]

    def leave(player, **header):
        return call(rig, "POST", path + "/leave", {"player_id": player}, **header)[0]

    grace = join()
    # Only the session header says who leaves, never the body. The host closes the room instead.
    assert leave(grace) == 403 and leave(grace, X_SuperQuiz_Player=host) == 409
    names = [p["name"] for p in call(rig, "GET", path, X_SuperQuiz_Player=host)[1]["players"]]
    assert sorted(names) == ["Ada", "Grace"]
    assert leave(grace, X_SuperQuiz_Player=grace) == 200
    lobby = call(rig, "GET", path, X_SuperQuiz_Player=host)[1]
    assert [p["name"] for p in lobby["players"]] == ["Ada"]
    assert call(rig, "GET", path, X_SuperQuiz_Player=grace)[0] == 403
    again = join()   # the freed name and seat can be taken again
    assert call(rig, "POST", path + "/start", {"host_token": room["host_token"]})[0] == 200
    assert leave(again, X_SuperQuiz_Player=again) == 409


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
    """The request path itself: routing, decks, rooms and presence never fetch or write (#9458 keeps that)."""
    import pathlib
    for name in ("portal_superquiz_http", "superquiz_questions", "superquiz_rooms", "superquiz_presence"):
        source = pathlib.Path(__import__(name).__file__).read_text(encoding="utf-8")
        for banned in (r"urllib\.request", r"urlopen", r"http\.client", r"\bimport requests\b", r"(?<![\w.])open\(",
                       r"write_text", r"write_bytes", r"threading\.Thread"):
            assert not re.search(banned, source), (name, banned)


def test_only_the_fetch_module_can_reach_the_internet_and_nothing_starts_a_raw_thread():
    import pathlib
    names = ("portal_superquiz_http", "superquiz_questions", "superquiz_rooms", "superquiz_presence", "superquiz_bank",
             "superquiz_providers", "superquiz_daily", "superquiz_fetch")
    for name in names:
        source = pathlib.Path(__import__(name).__file__).read_text(encoding="utf-8")
        assert "threading.Thread" not in source and not re.search(r"\bimport requests\b", source), name
        if name != "superquiz_fetch":
            for banned in (r"urllib\.request", r"urlopen", r"http\.client", r"socket\.create_connection"):
                assert not re.search(banned, source), (name, banned)


def test_the_room_and_session_are_untouched_by_the_quiz(rig):
    call(rig, "POST", "/api/rooms", {"count": 1})
    call(rig, "POST", "/api/questions", {"count": 1})
    assert rig.calls == []                                   # nothing reached the room's dispatch
    assert rig.request("GET", "/api/status")[0] in (401, 403)  # and the quiz grants no session


# ---- #9458: live sources, bank, scoring, timer, daily ----------------------------------

def _opentdb(count=6, category="Science &amp; Nature"):
    return {"results": [{"question": f"Which &quot;planet&quot; is red, take {i}?", "correct_answer": "Mars",
                         "incorrect_answers": ["Venus", "Jupiter", "<b>Saturn</b>"], "category": category,
                         "difficulty": "easy"} for i in range(count)]}


def _bank(tmp_path=None, get=None, **kw):
    calls = []

    def fetch(url, deadline):
        calls.append(url)
        superquiz_fetch.endpoint(url)   # every URL a provider builds must be on the allowlist
        if get is not None:
            return get(url)
        if "opentdb.com" in url:
            return _opentdb()
        raise OSError("down")
    kw.setdefault("lanes", providers.NETWORK_LANES)   # generated questions have their own tests
    bank = superquiz_bank.Bank(tmp_path, get_json=fetch, spawn=lambda work: (work(), True)[1], **kw)
    bank.calls = calls
    return bank


def test_fetch_allows_only_https_on_the_listed_hosts_and_never_runs_under_test():
    assert superquiz_fetch.endpoint("https://opentdb.com/api.php?amount=5") == ("opentdb.com", "/api.php?amount=5")
    for url in ("http://opentdb.com/api.php", "https://opentdb.com.evil.example/", "https://user@opentdb.com/",
                "https://opentdb.com:8443/", "https://192.168.1.1/", "https://example.com/", "https://opentdb.com/a b",
                "https://opentdb.com/#x", "file:///etc/passwd", None, 5, "https://opentdb.com/" + "a" * 3000):
        with pytest.raises(superquiz_fetch.FetchRefused):
            superquiz_fetch.endpoint(url)
    with pytest.raises(OSError):
        superquiz_fetch.fetch_json("https://opentdb.com/api.php?amount=1", 1e12)
    assert {lane.host for lane in providers.NETWORK_LANES} == set(superquiz_fetch.HOSTS)


def test_provider_questions_are_cleaned_capped_and_folded_into_the_game_topics():
    lane = next(lane for lane in providers.LANES if lane.key == "opentdb")
    out = providers.pull(lane, "Science", lambda url: _opentdb(3))
    assert len(out) == 3 and out[0]["question"] == 'Which "planet" is red, take 0?'
    assert out[0]["category"] == "Science" and out[0]["source"] == "Open Trivia DB" and out[0]["online"] is True
    assert out[0]["incorrect_answers"] == ["Venus", "Jupiter", "<b>Saturn</b>"]   # text, shown as text by the page
    assert providers.clean({"question": "Too few wrong answers here?", "answer": "A", "incorrect_answers": ["B"]}, "x") is None
    assert providers.clean({"question": "Hi?", "answer": "A", "incorrect_answers": ["B", "C"]}, "x") is None
    long = providers.clean({"question": "Q" * 900 + "?", "answer": "A" * 500, "incorrect_answers": ["B", "C", "A" * 500]}, "x")
    assert len(long["question"]) <= 400 and len(long["answer"]) <= 120 and long["incorrect_answers"] == ["B", "C"]
    assert providers.topic_for("Entertainment: Video Games") == "Games" and providers.topic_for("film_and_tv") == "Film & TV"
    assert providers.topic_for("Science: Computers") == "Technology" and providers.topic_for("") == "General Knowledge"
    link = {"question": "Which article is this one?", "answer": "A", "incorrect_answers": ["B", "C"]}
    assert "source_url" not in providers.clean(dict(link, source_url="https://evil.example/x"), "W", "en.wikipedia.org")
    assert "source_url" not in providers.clean(dict(link, source_url="javascript:alert(1)"), "W", "en.wikipedia.org")
    assert providers.clean(dict(link, source_url="https://en.wikipedia.org/wiki/A"), "W", "en.wikipedia.org")["source_url"]


@pytest.mark.parametrize("key, payload, expect", [
    ("trivia_api", [{"question": {"text": "Which river runs through Paris?"}, "correctAnswer": "Seine",
                     "incorrectAnswers": ["Loire", "Rhone", "Thames"], "category": "geography", "difficulty": "easy"}], "Seine"),
    ("wikipedia", {"query": {"pages": [{"title": t, "description": d} for t, d in (
        ("Bassoon", "double-reed woodwind instrument"), ("Lisbon", "capital of Portugal"),
        ("Mount Fuji", "volcano in Japan"), ("Fuji apple", "the Fuji apple cultivar"))]}}, "Bassoon"),
    ("openlibrary", {"docs": [{"key": f"/works/OL{i}W", "title": f"Book {i}", "author_name": [f"Author {i}"],
                               "edition_count": 40} for i in range(5)] + [{"title": "Rare", "author_name": ["Nobody"],
                                                                            "edition_count": 2}]}, "Author 0"),
    ("pokeapi", {"results": [{"name": n, "url": f"https://pokeapi.co/api/v2/pokemon/{i}/"}
                             for i, n in enumerate(("bulbasaur", "ivysaur", "venusaur", "mr-mime"), 1)]}, "Bulbasaur"),
])
def test_each_source_yields_playable_questions_from_its_own_reply_shape(key, payload, expect):
    lane = next(lane for lane in providers.LANES if lane.key == key)
    seen = []
    out = providers.pull(lane, None, lambda url: (seen.append(url), payload)[1])
    assert out and out[0]["answer"] == expect and len(out[0]["incorrect_answers"]) >= 2
    assert all(q["answer"] not in q["incorrect_answers"] and q["category"] in providers.TOPICS for q in out)
    assert all(superquiz_fetch.endpoint(url)[0] == lane.host for url in seen)
    assert all(q.get("source_url", "https://" + lane.host).startswith("https://" + lane.host + "/") or "source_url" not in q for q in out)
    if key == "wikipedia":
        assert "Fuji apple" not in {q["answer"] for q in out}   # its clue names the answer


def test_bank_tops_up_backs_off_failed_sources_and_serves_decks_without_waiting(tmp_path):
    now = [1000.0]
    bank = _bank(tmp_path, clock=lambda: now[0])
    superquiz_bank.install(bank)
    assert bank.size() == 0 and questions.get_questions("Science", 500)   # first request: packaged deck, at once
    assert bank.size() == 6                                               # ...and it asked for a top-up for next time
    states = {s["key"]: s for s in bank.status()["sources"]}
    assert states["opentdb"]["state"] == "ok" and states["opentdb"]["added"] == 6
    assert states["wikipedia"]["state"] == "down" and states["wikipedia"]["retry_in"] == 300
    deck = questions.get_questions("Science", 500)
    assert sum(1 for q in deck if q.get("online")) == 6 and "Science" in questions.topic_names()
    asked = len(bank.calls)
    assert bank.request_refill() is False and len(bank.calls) == asked     # too soon: nothing fetched
    now[0] += 31
    assert bank.request_refill() is True
    assert all("opentdb.com" in url for url in bank.calls[asked:])        # failed sources are left alone
    now[0] += 400
    bank.request_refill()
    assert {s["key"]: s["retry_in"] for s in bank.status()["sources"]}["wikipedia"] == 600   # and the wait doubles


def test_bank_survives_restart_keeps_to_its_cap_and_ignores_a_damaged_file(tmp_path, monkeypatch):
    bank = _bank(tmp_path)
    bank.request_refill()
    again = superquiz_bank.Bank(tmp_path)
    assert again.size() == 6 and again.all("Science")[0]["source"] == "Open Trivia DB"
    (tmp_path / superquiz_bank.FILE).write_text("{ torn", encoding="utf-8")
    assert superquiz_bank.Bank(tmp_path).size() == 0          # a damaged file reads as empty, never an error
    (tmp_path / superquiz_bank.FILE).write_text(json.dumps({"_schema": 1, "questions": [5, {"question": 5}, "x"]}), encoding="utf-8")
    assert superquiz_bank.Bank(tmp_path).size() == 0
    monkeypatch.setattr(superquiz_bank, "CAP", 10)
    monkeypatch.setattr(superquiz_bank, "TRIM", 4)
    small = superquiz_bank.Bank(None)
    for batch in range(4):
        small.add([{"question": f"Capped question {batch}-{i}?", "answer": "A", "incorrect_answers": ["B", "C"],
                    "category": "Science", "difficulty": "easy", "source": "T"} for i in range(5)])
    assert small.size() <= 10 and small.all()[-1]["question"] == "Capped question 3-4?"


def test_live_sources_can_be_switched_off_and_the_choice_is_kept(rig, tmp_path, monkeypatch):
    bank = _bank(tmp_path)
    superquiz_bank.install(bank)
    status = call(rig, "GET", "/api/sources")[1]
    assert status["online"] is True and status["bank_size"] == 6
    assert status["catalogue_size"] == len(questions._load_local_question_catalog()) >= 4353
    assert "Science" in status["topics"] and len(status["sources"]) == len(providers.NETWORK_LANES)
    assert call(rig, "POST", "/api/sources", {"online": "no"})[0] == 400
    off = call(rig, "POST", "/api/sources", {"online": False})[1]
    assert off["online"] is False and {s["state"] for s in off["sources"]} == {"off"}
    asked = len(bank.calls)
    deck = call(rig, "POST", "/api/questions", {"count": 100, "category": "Science"})[1]["questions"]
    assert not any(q.get("online") for q in deck) and len(bank.calls) == asked     # offline means offline
    assert superquiz_bank.Bank(tmp_path).online is False                           # remembered across restart
    bank.set_online(True)
    monkeypatch.setenv("SMOOTHCAST_SUPERQUIZ_ONLINE", "0")
    assert call(rig, "GET", "/api/sources")[1]["forced_off"] is True and bank.request_refill() is False


def test_without_an_injected_transport_nothing_is_fetched_under_test(rig):
    status = call(rig, "GET", "/api/sources")[1]
    assert status["available"] is False and status["bank_size"] == 0 and status["refilling"] is False


def _room(clock, timer=0, questions_=None):
    store = superquiz_rooms.RoomStore(clock=lambda: clock[0])
    deck = questions_ or [{"question": f"Q{i}?", "answer": "Right", "incorrect_answers": ["Wrong", "Other"],
                           "options": ["Right", "Wrong", "Other"], "type": "multiple_choice",
                           "explanation": "Because.", "source_url": "https://en.wikipedia.org/wiki/Right"} for i in range(3)]
    room = store.create(deck, "Ada", timer_seconds=timer)
    guest = store.join(room["code"], "Grace")["player_id"]
    store.start(room["code"], room["host_token"])
    return store, room["code"], room["host_token"], room["host_player_id"], guest


def test_a_room_snapshot_carries_nothing_the_answer_could_be_read_from_until_the_reveal():
    clock = [0.0]
    store, code, host, ada, grace = _room(clock)
    before = store.snapshot(code, player_id=grace)
    assert set(before["question"]) == {"question", "options", "type"}
    assert "Right" not in json.dumps({k: v for k, v in before.items() if k != "question"})
    store.answer(code, grace, "Right")
    assert "correct" not in json.dumps(store.snapshot(code, player_id=ada)["players"]).replace('"correct_count"', "").replace('"correct": null', "")
    after = store.reveal(code, host)
    assert after["question"]["answer"] == "Right" and after["question"]["explanation"] == "Because."


def test_points_reward_speed_and_streaks_and_a_miss_resets_the_streak():
    clock = [0.0]
    store, code, host, ada, grace = _room(clock, timer=20)
    clock[0] = 2.0
    store.answer(code, ada, "Right")        # fast
    clock[0] = 18.0
    store.answer(code, grace, "right!")     # slow, and case or punctuation never matter
    first = {p["name"]: p for p in store.reveal(code, host)["players"]}
    assert first["Ada"]["gained"] == 100 + 45 and first["Grace"]["gained"] == 100 + 5
    clock[0] += 10
    store.advance(code, host)
    store.answer(code, ada, "Right")
    store.answer(code, grace, "Wrong")
    second = {p["name"]: p for p in store.reveal(code, host)["players"]}
    assert second["Ada"]["gained"] == 100 + 50 + 10 and second["Ada"]["streak"] == 2
    assert second["Grace"]["gained"] == 0 and second["Grace"]["streak"] == 0 and second["Grace"]["best_streak"] == 1
    assert second["Ada"]["score"] == 305 and second["Ada"]["correct_count"] == 2
    assert store.reveal(code, host)["players"][0]["score"] == 305   # revealing twice never scores twice


def test_the_clock_is_enforced_and_reveals_by_itself_when_the_hosts_device_is_asleep():
    clock = [0.0]
    store, code, host, ada, grace = _room(clock, timer=10)
    assert store.snapshot(code, player_id=grace)["time_remaining_ms"] == 10_000
    clock[0] = 10.9                                   # inside the grace for a last-tick tap
    assert store.answer(code, ada, "Right")["accepted"]
    clock[0] = 11.6
    with pytest.raises(ValueError, match="not being accepted"):
        store.answer(code, grace, "Right")
    late = store.snapshot(code, player_id=grace)      # no host action happened
    assert late["revealed"] is True and late["time_remaining_ms"] is None and late["question"]["answer"] == "Right"
    with pytest.raises(ValueError):
        superquiz_rooms.RoomStore().create([{"question": "Q?", "answer": "A"}], timer_seconds=7)


def test_room_timer_choice_is_validated_at_the_door(rig):
    assert call(rig, "POST", "/api/rooms", {"count": 2, "timer_seconds": 7})[0] == 400
    assert call(rig, "POST", "/api/rooms", {"count": 2, "timer_seconds": True})[0] == 400
    room = call(rig, "POST", "/api/rooms", {"count": 2, "timer_seconds": 15, "formats": ["multiple_choice"]})[1]
    snapshot = call(rig, "GET", f"/api/rooms/{room['code']}", X_SuperQuiz_Host=room["host_token"])[1]
    assert snapshot["timer_seconds"] == 15 and snapshot["time_remaining_ms"] is None


@pytest.mark.parametrize("given, wanted, ok", [
    ("Shakespere", "Shakespeare", True), ("the beatles", "Beatles", True), ("Londno", "London", True),
    ("PARIS.", "Paris", True), ("Rome", "Roma", False), ("1945", "1946", False), ("12345", "12346", False),
    ("", "Paris", False), ("Berlin", "Paris", False),
])
def test_typed_answers_forgive_one_slip_in_a_longer_word_but_never_in_a_number(given, wanted, ok):
    assert superquiz_rooms.answer_matches(given, wanted) is ok


@pytest.mark.parametrize("given, ok", [
    ("01:15", True), ("1:15", True), ("1.15", True), (" 1:15 ", True),
    ("0:15", False), ("1:51", False), ("1:16", False), ("2:15", False), ("0:45", False), ("1:45", False),
    ("11:15", False), ("10:15", False), ("13:15", False), ("1:5", False), ("1:1", False), ("115", False),
    ("1:15 pm", False), ("-1:15", False), ("15", False), ("", False),
])
def test_a_typed_time_may_leave_out_the_leading_zero_but_must_be_the_right_time(given, ok):
    assert superquiz_rooms.answer_matches(given, "01:15", ["00:45", "01:45", "00:15"]) is ok


def test_the_leading_zero_is_only_forgiven_when_the_answer_is_a_time():
    assert not superquiz_rooms.answer_matches("7.50", "07.50")
    assert not superquiz_rooms.answer_matches("1:15", "11:15")
    assert superquiz_rooms.answer_matches("0:15", "00:15", ["01:15"])


def _typed(question, given):
    """What a type-it-in room decides about one typed answer."""
    dealt, = questions._room_question_batch([question], ["short_answer"])
    store = superquiz_rooms.RoomStore()
    room = store.create([dealt])
    store.start(room["code"], room["host_token"])
    store.answer(room["code"], room["host_player_id"], given)
    return store.reveal(room["code"], room["host_token"])["players"][0]["correct"]


def _card(answer, *wrong, prompt="A question?"):
    return {"question": prompt, "answer": answer, "incorrect_answers": list(wrong), "category": "Science"}


@pytest.mark.parametrize("given, wanted", [
    ("Pele", "Pelé"), ("Gabriel Garcia Marquez", "Gabriel García Márquez"), ("epee", "Épée"), ("3x2", "3x²"),
    ("Jorn Utzon", "Jørn Utzon"), ("1024", "1,024"), ("x ray", "X-ray"), ("ガス", "ガス"),
])
def test_a_typed_answer_needs_no_special_keyboard(given, wanted):
    assert _typed(_card(wanted, "Something else"), given) is True


@pytest.mark.parametrize("given, wanted, wrong", [
    ("Henry VII", "Henry VIII", "Henry VII"), ("Ireland", "Iceland", "Ireland"), ("10 yards", "12 yards", "10 yards"),
    ("11 yards", "12 yards", "10 yards"), ("George IV", "George VI", "George V"), ("Vitamin B", "Vitamin C", "Vitamin A"),
    ("-5", "5", "-5"), ("40", "-40", "0"), ("-1", "1", "\u22121"), ("カス", "ガス", "水"),
])
def test_a_different_answer_is_not_a_typing_slip(given, wanted, wrong):
    assert _typed(_card(wanted, wrong), given) is False


def test_no_packaged_question_marks_its_own_wrong_answer_right():
    import superquiz_catalogue
    for question in superquiz_catalogue.QUESTIONS:
        answer, wrong = question["answer"], question["incorrect_answers"]
        assert superquiz_rooms.answer_matches(answer, answer, wrong), question
        assert not [w for w in wrong if superquiz_rooms.answer_matches(w, answer, wrong)], question


def test_a_typed_question_about_a_list_shows_the_list():
    question = _card("Dolphin", "Shark", "Trout", "Newt", prompt="Which of these is a mammal?")
    dealt, = questions._room_question_batch([question], ["short_answer"])
    assert all(choice in dealt["question"] for choice in ("Dolphin", "Shark", "Trout", "Newt"))
    assert dealt["answer"] in {"1", "2", "3", "4"} and f"{dealt['answer']}. Dolphin" in dealt["question"]


def test_daily_ten_is_the_same_for_everyone_and_the_house_board_is_bounded(rig, tmp_path):
    first, again = call(rig, "GET", "/api/daily")[1], call(rig, "GET", "/api/daily")[1]
    assert first["questions"] == again["questions"] and len(first["questions"]) == 10
    assert [q["difficulty"] for q in first["questions"]] == ["easy"] * 3 + ["medium"] * 4 + ["hard"] * 3
    assert superquiz_daily.deck("2026-12-25") != superquiz_daily.deck("2026-12-26")
    assert call(rig, "POST", "/api/daily", {"name": "Ada", "score": 900, "correct": 7})[1]["scores"][0]["score"] == 900
    call(rig, "POST", "/api/daily", {"name": "ada", "score": 500, "correct": 4})         # a worse retry changes nothing
    board = call(rig, "POST", "/api/daily", {"name": "Grace", "score": 1200, "correct": 9})[1]["scores"]
    assert [(e["name"], e["score"]) for e in board] == [("Grace", 1200), ("Ada", 900)]
    for bad in ({"name": "", "score": 1, "correct": 1}, {"name": "X", "score": 99_999, "correct": 1},
                {"name": "X", "score": 10, "correct": 11}, {"name": "X", "score": True, "correct": 1}):
        assert call(rig, "POST", "/api/daily", bad)[0] == 400
    day = [datetime.date(2026, 12, 25)]
    kept = superquiz_daily.Board(tmp_path, today=lambda: day[0])
    kept.submit("Ada", 100, 1)
    day[0] = datetime.date(2026, 12, 28)
    kept.submit("Ada", 200, 2)
    stored = json.loads((tmp_path / superquiz_daily.FILE).read_text(encoding="utf-8"))["days"]
    assert list(stored) == ["2026-12-28"] and superquiz_daily.Board(tmp_path, today=lambda: day[0]).scores()[0]["score"] == 200


def test_page_slices_stay_small_and_the_script_has_no_triple_quote_or_template_traps():
    import superquiz_page
    assert superquiz_page.HTML.count("<script>") == 1 and superquiz_page.HTML.count("</script>") == 1
    assert superquiz_page.HTML.rstrip().endswith("</html>")
    for part in (superquiz_page.superquiz_page_markup, superquiz_page.superquiz_page_script_a,
                 superquiz_page.superquiz_page_script_b, superquiz_page.superquiz_page_script_c):
        assert len(part.PART.splitlines()) < 1000
