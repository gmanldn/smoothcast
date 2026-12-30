"""A SuperQuiz room reaches a real SmoothCast screen page, and only when that screen is free (#10398).

The phone and the screen are separate Chromium contexts on one loopback room. Run through
``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import contextlib

import pytest

import portal_superquiz_http as superquiz
import superquiz_questions as quiz
import superquiz_visual as visual
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

HOST = 'localStorage.setItem("sq2.profile", JSON.stringify({name: "Uma"}))'


@pytest.fixture
def quiet_quiz(monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_SUPERQUIZ_ONLINE", "off")   # no live question source is contacted
    superquiz.reset_for_tests()
    yield
    superquiz.reset_for_tests()


@contextlib.contextmanager
def party(viewport):
    """A phone on the SuperQuiz home page and a TV waiting on ``/screen``, in one room."""
    with chromium() as browser:
        room = Room([])
        try:
            phone = Guest(browser, room, "Uma", viewport)
            tv = Guest(browser, room, "Hall TV", (1280, 720))
            tv.page.goto(room.origin + "/screen", wait_until="domcontentloaded")
            if not tv.page.locator("#startView").is_visible():
                tv.page.locator("#name").fill("Hall TV")
                tv.page.locator("#loginSubmit").click()
            tv.page.locator("#startButton").click()
            wait_until(lambda: any(s["ready"] for s in room.server.screens.snapshot()), "the TV to register")
            phone.context.add_init_script(HOST)
            phone.page.goto(room.origin + "/superquiz/", wait_until="domcontentloaded")
            yield room, phone, tv
            phone.assert_clean()
            tv.assert_clean()
        finally:
            room.close()


def button(phone, name):
    return phone.page.get_by_role("button", name=name)


def cast_and_check(phone, tv):
    """Press the one free screen and follow the board onto the TV."""
    button(phone, "Hall TV · Cast the quiz here").click()
    phone.page.get_by_text("Sent to Hall TV.").wait_for()
    tv.page.wait_for_url("**/superquiz/tv?room=*")
    code = tv.page.locator("#roomCode")
    code.wait_for(state="visible")
    assert phone.page.get_by_text("Room " + code.inner_text()).count() >= 1
    tv.page.locator(".seat-grid").get_by_text("Uma").wait_for()
    # The board only watches: the TV never receives the seat or the host's key.
    seat = phone.page.evaluate('JSON.parse(localStorage.getItem("sq2.party"))')
    assert seat["hostToken"] and seat["playerId"]
    page = tv.page.url + tv.page.content()
    assert seat["hostToken"] not in page and seat["playerId"] not in page


@pytest.mark.parametrize("viewport", [(320, 800), (1280, 900)], ids=["phone-320", "desktop"])
def test_the_lobby_picker_puts_the_board_on_a_free_screen(viewport, quiet_quiz):
    with party(viewport) as (_room, phone, tv):
        button(phone, "Party").click()
        button(phone, "Set up a room").click()
        button(phone, "Open the room").click()
        button(phone, "Show on the TV").click()
        cast_and_check(phone, tv)
        assert phone.page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_a_screen_that_is_playing_cannot_be_taken_over(quiet_quiz):
    with party((390, 844)) as (room, phone, tv):
        tv.page.route("**/api/media/**", lambda route: None)    # the film never arrives, so the TV stays busy
        screen, = room.server.screens.snapshot()
        room.server.screens.command(screen["id"], "play", item="film", suffix=".mp4")
        wait_until(lambda: room.server.screens.snapshot()[0]["state"] == "loading", "the TV to start the film")
        button(phone, "Party").click()
        button(phone, "Set up a room").click()
        button(phone, "Open the room").click()
        button(phone, "Show on the TV").click()
        taken = button(phone, "Hall TV · In use")
        taken.wait_for()
        assert taken.is_disabled() and "/superquiz/tv" not in tv.page.url


def test_cast_to_tv_on_home_opens_the_picker_once_and_reaches_the_tv(quiet_quiz):
    with party((390, 844)) as (_room, phone, tv):
        shortcut = phone.page.get_by_role("link", name="Show an existing room on this screen")
        assert shortcut.get_attribute("href") == "/superquiz/tv"
        button(phone, "Cast to TV").click()
        button(phone, "Open room & choose TV").click()      # the picker follows without another tap
        cast_and_check(phone, tv)
        phone.page.keyboard.press("Escape")
        button(phone, "Hall TV").wait_for(state="hidden")
        for _ in range(2):                                   # the lobby repaints on each poll and must not reopen it
            with phone.page.expect_response(lambda reply: "/superquiz/api/rooms/" in reply.url):
                pass
        assert button(phone, "Hall TV").count() == 0


def test_a_visual_round_survives_a_reload_reaches_the_tv_mid_game_and_ends_with_its_host(quiet_quiz):
    """One game, start to stop: pick a topic, join, reload, cast while playing, leave by the logo (#10405)."""
    with party((390, 844)) as (room, phone, tv):
        guest = Guest(phone.context.browser, room, "Arthur", (390, 844))
        guest.context.add_init_script(HOST.replace("Uma", "Arthur"))
        button(phone, "Party").click()
        button(phone, "Set up a room").click()
        find, tally = phone.page.get_by_label("Find a topic"), phone.page.get_by_role("dialog").locator("[role=status]").first
        topics = phone.page.locator(".fold .chip[data-value]:visible")
        find.fill("link th")
        assert topics.all_inner_texts() == [topics.first.inner_text()] and "Link Three" in topics.first.inner_text()
        button(phone, "Select shown").click()
        assert tally.inner_text().startswith("1 topic selected")
        find.press("Escape")                                                   # clears the search, keeps the choice
        phone.page.get_by_text("Visual rounds · 1 of 3 picked").click()
        family = phone.page.locator("details.fold[open]")
        every = family.locator(".chip[data-value]").count()
        assert every > 1
        family.get_by_role("button", name="Select all").click()
        assert tally.inner_text().startswith(f"{every} topics selected")
        family.get_by_role("button", name="Unselect all").click()
        assert tally.inner_text().startswith("Any topic")
        find.fill("no such topic")
        phone.page.get_by_text("No topic matches that.").wait_for()
        find.fill("link th")
        topics.click()
        assert tally.inner_text().startswith("1 topic selected")
        phone.page.get_by_role("switch", name="Hands-free hosting").click()    # this room needs its host
        button(phone, "Open the room").click()
        code = phone.page.locator(".code-big").inner_text()
        invitation = f"{room.origin}/superquiz/?room={code}"
        guest.page.goto(invitation, wait_until="domcontentloaded")
        button(guest, "I'm ready").wait_for()
        button(phone, "Start the game").click()

        clue = phone.page.locator("h2.qtext")
        clue.wait_for()
        prompt = clue.get_attribute("aria-label")
        tiles = prompt.split(" \u00b7 ")[1:]
        assert len(tiles) == 3
        guest.page.locator("h2.qtext").wait_for()
        guest.page.goto(invitation, wait_until="domcontentloaded")             # the QR code, scanned again mid-round
        guest.page.locator("h2.qtext").wait_for()
        assert guest.page.locator(".scores .score-chip").count() == 2          # the same seat, not a third player

        button(phone, "Show on the TV").click()
        button(phone, "Hall TV \u00b7 Cast the quiz here").click()
        tv.page.locator("h1.qtext").wait_for()
        for screen in (phone, guest, tv):
            shown = screen.page.locator(".qtext")
            assert shown.get_attribute("aria-label") == prompt
            assert shown.locator("span span").all_inner_texts() == tiles
            assert screen.page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        phone.page.keyboard.press("Escape")
        phone.accept_confirms = ("Leave this game?",)
        phone.page.locator("#brand").click()
        guest.page.get_by_text("This room has ended").wait_for()
        tv.page.get_by_text("That room has ended").wait_for()
        for screen, path in ((guest, code), (tv, code + "/board")):            # how a page learns that its room closed
            assert set(screen.http_errors) == {f"GET /superquiz/api/rooms/{path} -> 404"}
            screen.http_errors.clear()
        guest.assert_clean()


CUT_ANSWERS = """[...document.querySelectorAll(".tile")].filter((tile) => {
  const box = tile.getBoundingClientRect(), text = tile.querySelector(".label").getBoundingClientRect();
  return text.top < box.top - 1 || text.bottom > box.bottom + 1;
}).map((tile) => tile.textContent)"""


def test_a_reveal_shows_whole_answers_on_the_tv_and_the_finale_fits_a_phone(quiet_quiz):
    """Six players' names and a long explanation once squeezed the right answer out of sight (#10405)."""
    longest = max((q for q in visual.QUESTIONS if q["category"] == "Time Shuffle"), key=lambda q: len(q["question"]))
    turns = next(q for q in visual.QUESTIONS if q["category"] == "Turn Tracker")
    cards = quiz._room_question_batch([longest, turns, turns], ["multiple_choice"])
    with party((320, 700)) as (room, phone, tv):
        store = superquiz.room_store()
        made = store.create(cards, "Uma")
        code = made["code"]
        for name in ("Bartholomew", "Christina", "Dee", "Evangeline", "Fred"):
            store.join(code, name)
        phone.page.evaluate("(seat) => localStorage.setItem('sq2.party', JSON.stringify(seat))",
                            {"code": code, "playerId": made["host_player_id"], "hostToken": made["host_token"]})
        phone.page.goto(f"{room.origin}/superquiz/?room={code}", wait_until="domcontentloaded")
        button(phone, "Start the game").click()
        phone.page.locator("h2.qtext").wait_for()
        store.answer(code, made["host_player_id"], cards[0]["answer"])
        store.reveal(code, made["host_token"])
        tv.page.goto(f"{room.origin}/superquiz/tv?room={code}", wait_until="domcontentloaded")
        tv.page.locator(".has-board .tile.right .who").get_by_text("Uma").wait_for()
        assert tv.page.locator(".tile.right").inner_text().count(cards[0]["answer"]) == 1
        assert tv.page.evaluate(CUT_ANSWERS) == []
        explanation = tv.page.locator(".explain").bounding_box()
        assert explanation["y"] + explanation["height"] <= 720

        for _ in range(2):                                   # on to the last question, without the reading pause
            with store._lock:
                store._advance_locked(store._rooms[code])
        phone.page.get_by_text("Finale \u00d72").wait_for()
        assert phone.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
