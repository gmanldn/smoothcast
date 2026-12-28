"""SuperQuiz hands-free hosting and the finale option (#9914)."""
from __future__ import annotations

import json

import pytest

import portal_superquiz_http as superquiz
import superquiz_rooms as rooms
import superquiz_tv_page
from test_portal import PortalRig

DECK = [{"question": f"Q{n}?", "type": "multiple_choice", "options": ["A", "B"], "answer": "A",
         "category": "Science", "difficulty": "easy"} for n in range(4)]
READ = 3
PAUSE = rooms.AUTO_ADVANCE_PAUSE_SECONDS


class Game:
    def __init__(self, count=3, **options):
        self.now = 1000.0
        self.store = rooms.RoomStore(clock=lambda: self.now)
        self.made = self.store.create(DECK[:count], "Ada", reveal_seconds=READ, **options)
        self.code, self.token = self.made["code"], self.made["host_token"]
        self.seats = {"Ada": self.made["host_player_id"]}
        for name in ("Grace", "Linus"):
            self.seats[name] = self.store.join(self.code, name)["player_id"]
        self.store.start(self.code, self.token)

    def view(self):
        return self.store.snapshot(self.code, host_token=self.token)

    def answer(self, name, text="A"):
        view = self.view()
        return self.store.answer(self.code, self.seats[name], text, question_index=view["question_index"], round_id=view["round"])

    def wait(self, seconds):
        self.now += seconds


def test_the_answer_is_revealed_as_soon_as_everyone_is_in_without_a_clock():
    game = Game(auto_advance=True)
    game.answer("Ada")
    game.answer("Grace")
    assert game.view()["revealed"] is False                    # Linus is still thinking
    game.answer("Linus", "B")
    seen = game.store.board(game.code)                          # the next read by anyone, here the TV
    assert seen["revealed"] is True and seen["question_index"] == 0
    assert [p["gained"] for p in seen["players"]] == [100, 100, 0]


def test_without_hands_free_nothing_moves_until_the_host_says_so():
    game = Game()
    for name in game.seats:
        game.answer(name)
    game.wait(60)
    view = game.view()
    assert view["revealed"] is False and view["auto_advance"] is False and view["advance_in_ms"] is None
    game.store.reveal(game.code, game.token)
    game.wait(600)
    assert game.view()["question_index"] == 0 and game.view()["advance_in_ms"] is None


def test_the_game_moves_on_by_itself_after_the_reading_time_and_a_pause():
    game = Game(auto_advance=True)
    for name in game.seats:
        game.answer(name)
    first = game.view()
    assert first["revealed"] is True and first["advance_in_ms"] == 1000 * (READ + PAUSE)
    game.wait(READ + PAUSE - 0.5)
    almost = game.view()
    assert almost["question_index"] == 0 and almost["advance_in_ms"] == 500
    game.wait(0.5)
    moved = game.view()
    assert moved["question_index"] == 1 and moved["revealed"] is False and moved["advance_in_ms"] is None
    assert moved["players"][0]["answered"] is False            # a clean question, nothing carried over


def test_a_whole_game_plays_out_hands_free_and_ends():
    game = Game(count=3, auto_advance=True)
    for index in range(3):
        assert game.view()["question_index"] == index and game.view()["state"] == "playing"
        for name in game.seats:
            game.answer(name)
        assert game.view()["revealed"] is True
        game.wait(READ + PAUSE)
    done = game.store.board(game.code)
    assert done["state"] == "finished" and done["advance_in_ms"] is None and len(done["podium"]) == 3
    game.wait(600)
    assert game.view()["state"] == "finished"                  # it stops at the end; a rematch is the host's call


def test_the_host_can_still_reveal_early_and_move_on_sooner():
    game = Game(auto_advance=True)
    game.answer("Ada")
    assert game.store.reveal(game.code, game.token)["revealed"] is True      # not everyone was in
    with pytest.raises(ValueError, match="second to read"):
        game.store.advance(game.code, game.token)
    game.wait(READ)
    assert game.store.advance(game.code, game.token)["question_index"] == 1  # before the automatic move
    game.wait(READ + PAUSE + 5)
    assert game.view()["question_index"] == 1 and game.view()["revealed"] is False   # the old timer does not fire again


def test_with_a_clock_the_timer_reveals_and_hands_free_moves_on():
    game = Game(auto_advance=True, timer_seconds=10)
    game.answer("Ada")
    game.wait(10 + rooms.TIMER_GRACE_SECONDS)
    assert game.view()["revealed"] is True
    game.wait(READ + PAUSE)
    assert game.view()["question_index"] == 1


def test_without_a_clock_a_player_who_never_answers_leaves_it_to_the_host():
    game = Game(auto_advance=True)
    game.answer("Ada")
    game.answer("Grace")
    game.wait(3600)
    assert game.view()["revealed"] is False                     # never reveals over someone's head
    assert game.store.reveal(game.code, game.token)["revealed"] is True


def test_the_finale_can_be_switched_off():
    game = Game(count=3, finale=False, auto_advance=True)
    gained = []
    for index in range(3):
        assert game.view()["finale"] is False
        game.answer("Ada")
        gained.append(game.store.reveal(game.code, game.token)["players"][0]["gained"])
        game.wait(READ + PAUSE)
        game.view()
    assert gained == [100, 100 + rooms.POINTS_STREAK_STEP, 100 + 2 * rooms.POINTS_STREAK_STEP]     # no doubling
    on = Game(count=3)
    assert on.store._rooms[on.code]["finale_on"] is True        # on unless switched off


def test_a_rematch_keeps_both_choices():
    game = Game(count=3, auto_advance=True, finale=False)
    for _ in range(3):
        for name in game.seats:
            game.answer(name)
        game.view()
        game.wait(READ + PAUSE)
    assert game.view()["state"] == "finished"
    plan = game.store.replay_plan(game.code, game.token, 1)
    game.store.replay(game.code, game.token, plan["round"], DECK[:3])
    game.store.start(game.code, game.token, round_id=2)
    again = game.view()
    assert again["round"] == 2 and again["auto_advance"] is True
    game.wait(600)
    assert game.view()["question_index"] == 0                   # nothing moved while nobody had answered
    for name in game.seats:
        game.answer(name)
    assert game.view()["revealed"] is True and game.view()["finale"] is False


@pytest.mark.parametrize("bad", [{"auto_advance": 1}, {"auto_advance": "yes"}, {"finale": 0}, {"finale": None}])
def test_the_choices_must_be_plainly_on_or_off(bad):
    with pytest.raises(ValueError, match="each be on or off"):
        rooms.RoomStore().create(DECK, "Ada", **bad)


def test_the_room_route_takes_the_choices_and_refuses_odd_values():
    superquiz.reset_for_tests()
    rig = PortalRig()
    try:
        def create(**extra):
            status, raw, _ = rig.request("POST", "/superquiz/api/rooms", {"host_name": "Ada", "count": 3, **extra},
                                         origin=f"http://{rig.host}", content_type="application/json")
            return status, json.loads(raw)

        status, made = create(auto_advance=True, finale=False)
        room = superquiz.room_store()._rooms[made["code"]]
        assert status == 201 and room["auto_advance"] is True and room["finale_on"] is False
        status, plain = create()
        room = superquiz.room_store()._rooms[plain["code"]]
        assert status == 201 and room["auto_advance"] is False and room["finale_on"] is True       # older clients are unchanged
        for odd in ({"auto_advance": "true"}, {"finale": 1}):
            status, reply = create(**odd)
            assert status == 400 and "each be on or off" in reply["error"]
    finally:
        rig.server.shutdown()
        rig.server.server_close()
        superquiz.reset_for_tests()


def test_the_phone_offers_both_choices_and_shows_each_player_their_own_line():
    page = superquiz.page_html()
    assert 'toggle("Hands-free hosting"' in page and 'toggle("Double-points finale"' in page
    assert "auto_advance: saved.handsFree !== false, finale: saved.finale !== false" in page
    assert "You can still tap Reveal or Next." in page and '" · hands-free"' in page
    for words in ("You share the lead", "You are in the lead", "⚡ fastest finger", '"next in "', '" · auto in "'):
        assert words in page, words


def test_the_tv_shows_answer_shares_a_count_in_and_the_automatic_move():
    tv = superquiz_tv_page.html("1")
    for words in ('"Here we go · question 1"', 'class: "share"', 'part + "% · "', '"Next question in " + wait + "…"',
                  "snap.auto_advance", ".tile .share{position:absolute"):
        assert words in tv, words
