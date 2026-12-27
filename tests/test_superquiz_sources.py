"""Generated, Wikidata and OpenTDB question sources (Refs #9863)."""
import http.client
import http.server
import random
import re
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

import superquiz_fetch
import superquiz_generators as generators
import superquiz_providers as providers
import superquiz_questions as questions
import superquiz_wikidata as wikidata


@pytest.fixture(autouse=True)
def _fresh_session(monkeypatch):
    monkeypatch.setattr(providers.SESSION, "token", "")


def _offline(url):
    raise AssertionError("generated questions open no connection")


def test_generators_are_deterministic_varied_and_playable():
    first = generators.generate(None, 200, random.Random(7))
    assert first == generators.generate(None, 200, random.Random(7))
    assert len(first) == 200 == len({q["question"] for q in first})
    for seed in range(300):
        for q in generators.generate(None, 10, random.Random(seed)):
            choices = [q["answer"], *q["incorrect_answers"]]
            assert len({c.casefold() for c in choices}) == 4, q
            assert providers.clean(q, "x")["question"] == q["question"]
    assert generators.generate("History", 10) == [] and generators.generate("Mathematics", 0) == []
    lane = next(lane for lane in providers.LANES if lane.key == "generated")
    out = providers.pull(lane, "Mathematics", _offline)
    assert len(out) == lane.share and {q["category"] for q in out} == {"Mathematics"}


def test_generated_arithmetic_answers_are_right():
    for seed in range(200):
        for q in generators.generate("Mathematics", 9, random.Random(seed)):
            text, answer = q["question"], q["answer"]
            if match := re.fullmatch(r"What is (\d+) \+ (\d+) × (\d+)\?", text):
                a, b, c = map(int, match.groups())
                assert int(answer) == a + b * c
            elif match := re.fullmatch(r"What is (\d+)% of (\d+)\?", text):
                assert int(answer) * 100 == int(match[1]) * int(match[2])
            elif match := re.fullmatch(r"If (\d+)x \+ (\d+) = (\d+), what is x\?", text):
                assert int(match[1]) * int(answer) + int(match[2]) == int(match[3])
            elif match := re.match(r"What is the mean of (\d+), (\d+) and (\d+)", text):
                assert int(answer) * 3 == sum(map(int, match.groups()))


def _rows(*pairs):
    return {"results": {"bindings": [{"subject": {"value": key}, "subjectLabel": {"value": name},
                                      "answerLabel": {"value": answer}} for key, name, answer in pairs]}}


CAPITALS = _rows(("1", "France", "Paris"), ("2", "Japan", "Tokyo"), ("3", "Peru", "Lima"), ("4", "Kenya", "Nairobi"),
                 ("5", "South Africa", "Pretoria"), ("5", "South Africa", "Cape Town"),
                 ("6", "Mexico", "Mexico City"), ("7", "Q123", "Somewhere"))


def test_wikidata_keeps_only_unique_answers_that_the_prompt_does_not_give_away(monkeypatch):
    assert dict(wikidata.facts(CAPITALS)) == {"France": "Paris", "Japan": "Tokyo", "Peru": "Lima", "Kenya": "Nairobi"}
    monkeypatch.setattr(wikidata, "MAX_ROWS", 8)
    assert wikidata.facts(CAPITALS) == []   # a truncated reply could be hiding a second capital
    for bad in (None, [], {"results": {"bindings": "x"}}, {"results": {"bindings": [5]}}):
        assert wikidata.facts(bad) == []


def test_wikidata_lane_asks_one_fixed_query_and_matches_distractors_by_kind():
    lane = next(lane for lane in providers.LANES if lane.key == "wikidata")
    seen = []
    out = providers.pull(lane, "Geography", lambda url: (seen.append(url), CAPITALS)[1])
    assert len(seen) == 1 and superquiz_fetch.endpoint(seen[0])[0] == wikidata.HOST
    assert len(out) == 4 and {q["category"] for q in out} == {"Geography"}
    cities = {"Paris", "Tokyo", "Lima", "Nairobi"}
    assert all(q["answer"] in cities and set(q["incorrect_answers"]) == cities - {q["answer"]} for q in out)
    assert providers.pull(lane, "Music", _offline) == []
    for template in wikidata.TEMPLATES:
        assert template.topic in providers.TOPICS and superquiz_fetch.endpoint(template.url())


def test_every_opentdb_category_is_reachable_and_folds_to_its_topic():
    names = ("General Knowledge", "Entertainment: Books", "Entertainment: Film", "Entertainment: Music",
             "Entertainment: Musicals & Theatres", "Entertainment: Television", "Entertainment: Video Games",
             "Entertainment: Board Games", "Science & Nature", "Science: Computers", "Science: Mathematics",
             "Mythology", "Sports", "Geography", "History", "Politics", "Art", "Celebrities", "Animals", "Vehicles",
             "Entertainment: Comics", "Science: Gadgets", "Entertainment: Japanese Anime & Manga",
             "Entertainment: Cartoon & Animations")   # ids 9-32, in order
    ids = {i: topic for topic, found in providers._OPENTDB_IDS.items() for i in found}
    assert sorted(ids) == list(range(9, 33))
    assert all(providers.topic_for(name) == ids[i] for i, name in enumerate(names, 9))


def test_opentdb_reuses_a_session_token_and_drops_it_when_spent():
    token, code, seen = "a1" * 32, [0], []

    def get(url):
        seen.append(url)
        if "api_token.php" in url:
            return {"response_code": 0, "token": token}
        return {"response_code": code[0], "results": []}

    providers.opentdb(None, 5, get)
    providers.opentdb("Science", 5, get)
    assert sum("api_token" in url for url in seen) == 1
    assert [parse_qs(urlsplit(u).query).get("token") for u in seen[1:]] == [[token], [token]]
    for spent in (3, 4):
        code[0] = spent
        providers.opentdb(None, 5, get)
        assert providers.SESSION.token == ""


def test_opentdb_still_asks_without_a_usable_token():
    def get(url):
        if "api_token.php" in url:
            raise OSError("limited")
        assert "token" not in url
        return {"results": []}

    assert providers.opentdb(None, 5, get) == []
    assert providers.SESSION.current(lambda url: {"token": "not a token&x=1" * 3}) == ""


@pytest.mark.parametrize("sized", (True, False))
def test_a_reply_that_closes_the_connection_is_still_read(monkeypatch, sized):
    """Every real source answers ``Connection: close``; http.client then drops ``connection.sock``."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Connection", "close")
            if sized:
                self.send_header("Content-Length", "12")
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    serving = threading.Thread(target=server.handle_request, daemon=True)
    serving.start()
    monkeypatch.setattr(superquiz_fetch, "under_test", lambda: False)
    monkeypatch.setattr(superquiz_fetch, "_Pinned",
                        lambda host, deadline: http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5))
    try:
        assert superquiz_fetch.fetch_json("https://opentdb.com/api.php", time.monotonic() + 5) == {"ok": True}
    finally:
        serving.join(5)
        server.server_close()


@pytest.mark.parametrize("head", (b"HTTP/1.1 200 OK\r\nX-Slow: ",
                                  b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"), ids=("headers", "body"))
def test_a_trickled_reply_is_cut_off_at_the_deadline(monkeypatch, head):
    """A byte now and then restarts the socket timeout, so only an absolute cut-off ends it."""
    ours, theirs = socket.socketpair()
    stop = threading.Event()

    def drip():
        try:
            theirs.sendall(head)
            for _ in range(40):
                if stop.wait(0.1):
                    break
                theirs.sendall(b"1")
        except OSError:
            pass
        theirs.close()

    class Wire(http.client.HTTPConnection):
        def connect(self):
            self.sock = ours

    sender = threading.Thread(target=drip, daemon=True)
    sender.start()
    monkeypatch.setattr(superquiz_fetch, "under_test", lambda: False)
    monkeypatch.setattr(superquiz_fetch, "_Pinned", lambda host, deadline: Wire(host))
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            superquiz_fetch.fetch_json("https://opentdb.com/api.php", started + 0.5)
        assert time.monotonic() - started < 2.5
    finally:
        stop.set()
        sender.join(5)
        ours.close()


@pytest.mark.parametrize("lane, wrap", [
    (providers.opentdb, lambda rows: {"results": rows}),
    (providers.trivia_api, lambda rows: rows),
    (providers.wikipedia, lambda rows: {"query": {"pages": rows}}),
    (providers.openlibrary, lambda rows: {"docs": rows}),
    (providers.pokeapi, lambda rows: {"results": rows}),
], ids=("opentdb", "trivia_api", "wikipedia", "openlibrary", "pokeapi"))
def test_an_oversized_reply_is_read_only_up_to_the_batch_limit(lane, wrap):
    row = {"title": "a", "description": "b", "author_name": ["c"], "name": "d", "url": "1"}
    assert len(lane(None, 12, lambda url: wrap([row] * 500))) <= providers.BATCH_LIMIT


def test_only_the_first_wrong_answers_of_an_entry_are_examined():
    entry = {"question": "Long enough?", "answer": "a", "incorrect_answers": ["b"] * 20 + ["c", "d"]}
    assert providers.clean(entry, "x") is None


@pytest.mark.parametrize("difficulty", [None, "easy", "medium", "hard"])
def test_maths_decks_never_run_out_without_live_sources(difficulty):
    deck = questions.get_questions("Mathematics", 40, difficulty=difficulty)
    seen = {questions._question_signature(q) for q in deck}
    again = questions.get_questions("Mathematics", 40, excluded_signatures=seen, difficulty=difficulty)
    assert len(deck) == len(again) == 40
    assert not seen & {questions._question_signature(q) for q in again}
    assert difficulty is None or {q["difficulty"] for q in deck + again} == {difficulty}


def test_generators_leave_the_challenge_deck_curated():
    deck = questions.get_questions("Mathematics", 100, difficulty="challenge")
    assert all(q["source"] != generators.LABEL for q in deck)
