"""SuperQuiz on the TV (#9715): the read-only board, reactions, awards, and the screen order."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

import portal
import portal_screen_page
import portal_screens as screens
import portal_superquiz_http as superquiz
import superquiz_board as board
import superquiz_rooms
import superquiz_tv_page
from test_portal import PIN, PortalRig

QUESTIONS = [
    {"question": "Capital of France?", "type": "multiple_choice", "options": ["Paris", "Rome", "Oslo", "Bonn"],
     "answer": "Paris", "explanation": "Paris is the capital.", "category": "Geography", "difficulty": "easy"},
    {"question": "2 + 2 = 4", "type": "true_false", "answer": "True", "category": "Mathematics", "difficulty": "easy"},
    {"question": "Red planet?", "type": "multiple_choice", "options": ["Mars", "Venus"], "answer": "Mars",
     "category": "Science", "difficulty": "easy"},
]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def game():
    clock = Clock()
    store = superquiz_rooms.RoomStore(clock=clock)
    made = store.create(QUESTIONS, "Ada", timer_seconds=20)
    seats = {"Ada": made["host_player_id"]}
    for name in ("Grace", "Linus"):
        seats[name] = store.join(made["code"], name)["player_id"]
    return store, clock, made, seats


def play(store, clock, made, seats, index, answers):
    """``answers``: name -> (answer, seconds taken)."""
    began = clock.now
    for name, (answer, seconds) in sorted(answers.items(), key=lambda item: item[1][1]):
        clock.now = began + seconds
        store.answer(made["code"], seats[name], answer, question_index=index)
    store.reveal(made["code"], made["host_token"])


def test_the_board_needs_only_the_code_and_never_holds_an_answer_before_the_reveal(game):
    store, clock, made, seats = game
    waiting = store.board(made["code"])
    assert waiting["state"] == "waiting" and waiting["code"] == made["code"] and waiting["is_host"] is False
    assert [p["name"] for p in waiting["players"]] == ["Ada", "Grace", "Linus"]
    assert all(p["id"] is None for p in waiting["players"])                     # no bearer id reaches a TV
    store.start(made["code"], made["host_token"])
    store.answer(made["code"], seats["Ada"], "Paris", question_index=0)
    shown = store.board(made["code"])
    assert shown["question"]["question"] == "Capital of France?" and shown["question"]["options"] == QUESTIONS[0]["options"]
    hidden = json.dumps(shown)
    assert "answer\"" not in json.dumps(shown["question"]) and "explanation" not in hidden and shown["fastest"] is None
    assert [p["answered"] for p in shown["players"]] == [True, False, False]
    assert all(p["answer"] is None and p["correct"] is None and p["gained"] is None for p in shown["players"])
    assert "host_token" not in hidden and made["host_token"] not in hidden and seats["Ada"] not in hidden
    store.reveal(made["code"], made["host_token"])
    after = store.board(made["code"])
    assert after["question"]["answer"] == "Paris" and after["players"][0]["correct"] is True


def test_no_question_is_sent_until_the_host_starts_the_round_or_a_rematch(game):
    store, clock, made, seats = game
    code, host = made["code"], made["host_token"]

    def views():
        return (store.board(code), store.snapshot(code, player_id=seats["Grace"]), store.snapshot(code, host_token=host))

    def waiting():
        return [(view["state"], view["question"], view["question_count"]) for view in views()]

    assert waiting() == [("waiting", None, len(QUESTIONS))] * 3
    assert store.start(code, host)["question"]["question"] == QUESTIONS[0]["question"]
    assert all(view["question"]["options"] == QUESTIONS[0]["options"] for view in views())
    for _ in QUESTIONS:
        store.reveal(code, host)
        clock.now += superquiz_rooms.REVEAL_MAX_SECONDS
        store.advance(code, host)
    assert store.replay(code, host, 1, QUESTIONS)["question"] is None
    assert waiting() == [("waiting", None, len(QUESTIONS))] * 3


def test_the_board_of_an_unknown_room_is_not_found(game):
    store = game[0]
    with pytest.raises(KeyError):
        store.board("NOPE99")


def test_fastest_finger_is_the_quickest_right_answer_and_only_after_the_reveal(game):
    store, clock, made, seats = game
    store.start(made["code"], made["host_token"])
    play(store, clock, made, seats, 0, {"Ada": ("Paris", 4.0), "Grace": ("Paris", 1.5), "Linus": ("Rome", 0.5)})
    assert store.board(made["code"])["fastest"] == {"name": "Grace", "seconds": 1.5}   # Linus was faster but wrong
    assert store.snapshot(made["code"], player_id=seats["Linus"])["fastest"] == {"name": "Grace", "seconds": 1.5}
    assert board.fastest({"x": {"name": "X", "answers": {0: {"correct": False, "seconds": 1}}}}, 0) is None
    assert board.fastest({}, 0) is None


def test_reactions_come_only_from_seated_players_from_the_list_and_not_too_fast(game):
    store, clock, made, seats = game
    assert store.react(made["code"], seats["Grace"], "🔥") == {"accepted": True}
    assert store.react(made["code"], seats["Grace"], "🎉") == {"accepted": False}        # same phone, too soon
    assert store.react(made["code"], seats["Linus"], "😂") == {"accepted": True}          # another phone is not held up
    clock.now += board.REACTION_GAP_SECONDS + 0.01
    assert store.react(made["code"], seats["Grace"], "🎉") == {"accepted": True}
    assert [(r["seq"], r["name"], r["emoji"]) for r in store.board(made["code"])["reactions"]] == [
        (1, "Grace", "🔥"), (2, "Linus", "😂"), (3, "Grace", "🎉")]
    for bad in ("<b>", "", None, "🔥🔥", "💩", 7, ["🔥"]):
        clock.now += 1
        with pytest.raises(ValueError, match="Choose one of the reactions shown"):
            store.react(made["code"], seats["Ada"], bad)
    with pytest.raises(ValueError, match="not in this room"):
        store.react(made["code"], "not-a-player", "🔥")
    with pytest.raises(KeyError):
        store.react("NOPE99", seats["Ada"], "🔥")
    assert len(store.board(made["code"])["reactions"]) == 3


def test_the_reaction_log_is_bounded_and_keeps_the_newest(game):
    store, clock, made, seats = game
    for _ in range(board.MAX_REACTIONS + 9):
        clock.now += 1
        store.react(made["code"], seats["Ada"], "👏")
    log = store.board(made["code"])["reactions"]
    assert len(log) == board.MAX_REACTIONS and log[-1]["seq"] == board.MAX_REACTIONS + 9 and log[0]["seq"] == 10
    assert len(board.REACTIONS) == len(set(board.REACTIONS)) == 8


def test_the_final_board_has_a_podium_and_only_clear_awards(game):
    store, clock, made, seats = game
    store.start(made["code"], made["host_token"])
    plan = [{"Ada": ("Paris", 6.0), "Grace": ("Paris", 1.0), "Linus": ("Rome", 2.0)},
            {"Ada": ("True", 5.0), "Grace": ("True", 1.0), "Linus": ("True", 9.0)},
            {"Ada": ("Venus", 3.0), "Grace": ("Mars", 2.0), "Linus": ("Mars", 8.0)}]
    for index, answers in enumerate(plan):
        play(store, clock, made, seats, index, answers)
        assert "podium" not in store.board(made["code"])                               # only once the game is over
        clock.now += 5
        store.advance(made["code"], made["host_token"])
    final = store.board(made["code"])
    assert final["state"] == "finished"
    assert [p["place"] for p in final["podium"]] == [1, 2, 3] and final["podium"][0]["name"] == "Grace"
    assert {p["name"] for p in final["podium"]} == {"Ada", "Grace", "Linus"}
    assert final["podium"][0]["score"] > final["podium"][1]["score"] > final["podium"][2]["score"]
    awards = {a["title"]: a["name"] for a in final["awards"]}
    assert awards == {"Hot streak": "Grace", "Sharpshooter": "Grace", "Quick draw": "Grace"}
    assert all(a["why"] for a in final["awards"])


def test_awards_are_left_out_when_tied_or_too_thin():
    def player(name, best, correct, answers):
        return {"name": name, "score": 100 * correct, "best_streak": best, "correct": correct,
                "answers": {i: {"correct": ok, "seconds": s} for i, (ok, s) in enumerate(answers)}}
    tied = {"a": player("A", 2, 2, [(True, 1), (True, 1), (False, 1)]), "b": player("B", 2, 2, [(True, 1), (True, 1), (False, 1)])}
    assert board.awards(tied) == []
    thin = {"a": player("A", 1, 1, [(True, 1)]), "b": player("B", 0, 0, [(False, 1)])}
    assert board.awards(thin) == []                                 # one right answer is not a streak, a rate or a pace
    assert board.awards({}) == [] and board.podium({}) == []
    shared = {"a": player("A", 0, 2, []), "b": player("B", 0, 2, []), "c": player("C", 0, 1, [])}
    assert [(p["place"], p["name"]) for p in board.podium(shared)] == [(1, "A"), (1, "B"), (3, "C")]


# ------------------------------------------------------------------ over HTTP

@pytest.fixture()
def rig():
    superquiz.reset_for_tests()
    made = PortalRig()
    yield made
    made.server.shutdown()
    made.server.server_close()
    superquiz.reset_for_tests()


def call(rig, method, path, body=None, **headers):
    origin = None if method == "GET" else f"http://{rig.host}"
    status, raw, response_headers = rig.request(
        method, "/superquiz" + path, body, origin=origin, content_type=None if body is None else "application/json",
        extra_headers={name.replace("_", "-"): value for name, value in headers.items()} or None)
    kind = response_headers.get("Content-Type", "")
    return status, (json.loads(raw) if kind.startswith("application/json") and raw else raw), response_headers


def test_the_tv_page_and_board_are_served_without_a_session_and_reactions_need_a_seat(rig):
    status, page, headers = call(rig, "GET", "/tv")
    assert status == 200 and headers["Content-Type"].startswith("text/html") and "no-store" in headers["Cache-Control"]
    assert b"<title>SuperQuiz on the TV" in page and "Set-Cookie" not in headers
    made = superquiz.room_store().create(QUESTIONS, "Ada")
    code = made["code"]
    status, view, _ = call(rig, "GET", f"/api/rooms/{code}/board")
    assert status == 200 and view["code"] == code and view["state"] == "waiting" and view["reactions"] == []
    assert call(rig, "GET", "/api/rooms/NOPE99/board")[0] == 404
    assert call(rig, "GET", f"/api/rooms/{code}")[0] == 403                      # the full room view still needs a seat
    seat = made["host_player_id"]
    assert call(rig, "POST", f"/api/rooms/{code}/react", {"player_id": seat, "emoji": "🎉"})[0] == 403     # no session header
    assert call(rig, "POST", f"/api/rooms/{code}/react", {"player_id": seat, "emoji": "🎉"}, X_SuperQuiz_Player="someone-else")[0] == 403
    status, reply, _ = call(rig, "POST", f"/api/rooms/{code}/react", {"player_id": seat, "emoji": "🎉"}, X_SuperQuiz_Player=seat)
    assert status == 200 and reply == {"accepted": True}
    assert call(rig, "POST", f"/api/rooms/{code}/react", {"player_id": seat, "emoji": "nope"}, X_SuperQuiz_Player=seat)[0] == 409
    assert [r["emoji"] for r in call(rig, "GET", f"/api/rooms/{code}/board")[1]["reactions"]] == ["🎉"]


# ------------------------------------------------------------------- the page

PAGE = superquiz_tv_page.html("9.9.9")
SCRIPT = re.search(r"<script>(.*?)</script>", PAGE, re.S).group(1)


def test_the_tv_page_is_self_contained_and_never_parses_text_as_markup():
    assert not re.search(r"""<(?:script|link|img|iframe|audio|video|source)\b[^>]*\b(?:src|href)=""", PAGE)
    assert "@import" not in PAGE and "url(" not in PAGE and "9.9.9" in PAGE and "__VERSION__" not in PAGE
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "localStorage", "X-SuperQuiz-Host"):
        assert banned not in SCRIPT, banned
    assert "/*QR*/" not in PAGE and "/*BOARD*/" not in PAGE and "const qrSvg" in SCRIPT and "superquizQr" in SCRIPT


def test_the_tv_page_only_reads_the_board_and_the_open_rooms():
    asked = re.findall(r'\bapi\((.*?)\)[;.]', SCRIPT)
    assert sorted(asked) == ['"/rooms"', '"/rooms/" + encodeURIComponent(asked) + "/board"']
    assert SCRIPT.count("fetch(") == 1 and "method" not in re.search(r"fetch\([^;]*;", SCRIPT).group(0)   # GET only


def test_the_tv_page_is_sized_for_a_television_and_respects_reduced_motion():
    assert "--u:min(1vw,1.78vh)" in PAGE and "prefers-reduced-motion:reduce" in PAGE and "max-aspect-ratio:1/1" in PAGE
    assert 'matchMedia("(prefers-reduced-motion: reduce)")' in SCRIPT and "wakeLock" in SCRIPT
    for part in ('id="sound"', 'id="leave"', 'id="back"', 'id="stage"', 'id="roomCode"', 'id="confetti"'):
        assert part in PAGE, part
    assert 'location.assign("/screen")' in SCRIPT and 'params.get("from") === "screen"' in SCRIPT


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_the_tv_script_parses(tmp_path):
    path = tmp_path / "tv.js"
    path.write_text(SCRIPT, encoding="utf-8")
    assert subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, timeout=30).stderr == ""


def test_the_phone_page_offers_the_tv_and_reactions():
    page = superquiz.page_html()
    assert "📺 Show on the TV" in page and "Cast the quiz here" in page and 'action: "board", value: seat.code' in page
    assert '"/api/session"' in page and 'post("react", {emoji})' in page and "Send a reaction to the TV" in page
    listed = re.search(r"const REACTIONS = (\[[^\]]+\]);", page).group(1)
    assert tuple(json.loads(listed)) == board.REACTIONS                       # the phone offers exactly what the room accepts
    assert "innerHTML" not in page


# ------------------------------------------------------- the SmoothCast screen

def _screen(registry, name="Living room TV"):
    return registry.register("owner-key", "owner", name, {"video/mp4"}).id


def test_a_screen_takes_a_board_order_whose_address_the_room_builds():
    registry = screens.ScreenRegistry(can_transcode=lambda: True)
    sid = _screen(registry)
    receipt = registry.command(sid, "board", value="AB12CD", command_id="c" * 16)
    assert receipt == registry.command(sid, "board", value="AB12CD", command_id="c" * 16)       # a retry is the same order
    orders = registry.poll(sid, "owner-key", 0)["orders"]
    assert [(o["kind"], o["url"]) for o in orders] == [("board", "/superquiz/tv?room=AB12CD&from=screen")]
    with pytest.raises(screens.ScreenError) as reused:
        registry.command(sid, "board", value="ZZ99ZZ", command_id="c" * 16)
    assert reused.value.status == 409


@pytest.mark.parametrize("value", ["", "abc", "ab12cd", "../../x", "AB12CD&x=1", "A" * 13, "AB 12", None, 5, ["AB12CD"],
                                   "//elsewhere.example", "AB12CD\n"])
def test_a_board_order_refuses_anything_that_is_not_a_room_code(value):
    registry = screens.ScreenRegistry(can_transcode=lambda: True)
    sid = _screen(registry)
    with pytest.raises(screens.ScreenError) as refused:
        registry.command(sid, "board", value=value)
    assert refused.value.status == 400 and registry.poll(sid, "owner-key", 0)["orders"] == []


def test_a_screen_that_is_playing_is_not_taken_over_by_the_quiz():
    registry = screens.ScreenRegistry(can_transcode=lambda: True)
    sid = _screen(registry)
    registry.command(sid, "play", item="item1", title="Film", suffix=".mp4")
    with pytest.raises(screens.ScreenError) as busy:
        registry.command(sid, "board", value="AB12CD")
    assert busy.value.status == 409 and "Stop it first" in busy.value.message
    registry.command(sid, "stop")
    assert registry.command(sid, "board", value="AB12CD")["seq"] > 0


def test_the_screen_page_follows_a_board_order_once_and_only_to_the_quiz():
    page = portal_screen_page.screen_page(pin_required=False, client_schema=1, client_build="1.2.3-abcdef012345").decode()
    assert 'o.kind==="board"&&typeof o.url==="string"&&o.url.startsWith("/superquiz/tv?")' in page
    assert 'sessionStorage.setItem("sc_board_order",mark)' in page and "location.assign(o.url)" in page


def test_the_screen_page_says_which_build_it_is_when_it_joins():
    page = portal_screen_page.screen_page(pin_required=False, client_schema=1, client_build="1.2.3-abcdef012345").decode()
    assert '"X-SmoothCast-Client-Schema":"1","X-SmoothCast-Client-Build":"1.2.3-abcdef012345"' in page
    odd = portal_screen_page.screen_page(client_build='x"};alert(1);//').decode()
    assert "alert(1)" not in odd and '"X-SmoothCast-Client-Build":""' in odd
    assert "__SC_SCREEN_" not in page


def test_a_browser_can_join_as_a_screen(rig):
    """A browser sends Sec-Fetch-Mode; without the page's build the room refuses the join (the defect this fixes)."""
    status, raw, _ = rig.request("GET", "/screen")
    page = raw.decode()
    schema = re.search(r'"X-SmoothCast-Client-Schema":"(\d+)"', page).group(1)
    build = re.search(r'"X-SmoothCast-Client-Build":"([^"]+)"', page).group(1)
    assert status == 200 and schema == str(portal.CLIENT_SCHEMA) and build == portal.page_build()
    origin = f"http://{rig.host}"
    body = {"pin": PIN, "name": "Living room TV"}
    bare = rig.request("POST", "/api/login", body, origin=origin, extra_headers={"Sec-Fetch-Mode": "cors"})
    assert bare[0] == 409 and b"Reload this page" in bare[1]
    joined = rig.request("POST", "/api/login", body, origin=origin, extra_headers={
        "Sec-Fetch-Mode": "cors", "X-SmoothCast-Client-Schema": schema, "X-SmoothCast-Client-Build": build})
    assert joined[0] == 200 and json.loads(joined[1])["csrf"]
