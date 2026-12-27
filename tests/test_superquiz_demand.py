"""SuperQuiz bank: demand-aware refill, fair source order and per-topic quotas (#9864)."""
from __future__ import annotations


import superquiz_bank
import superquiz_providers as providers
import superquiz_questions


def _questions(topic, n, tag="q", difficulty="medium"):
    return [{"question": f"{topic} {tag} number {i}?", "answer": "A", "incorrect_answers": ["B", "C"],
             "category": topic, "difficulty": difficulty, "source": "T"} for i in range(n)]


def _bank(topics_served=("Science", "History"), lanes=None):
    now, calls = [1000.0], []

    def fetch(topic, count, get_json):
        if topic and topic not in topics_served:
            return []
        get_json(f"https://opentdb.com/{topic}")
        return _questions(topic or "General Knowledge", 2, f"live{len(calls)}")
    lanes = lanes or (providers.Lane("a", "A", "opentdb.com", fetch, 5),)
    bank = superquiz_bank.Bank(None, clock=lambda: now[0], lanes=lanes, get_json=lambda url, d: calls.append(url),
                               spawn=lambda work: (work(), True)[1])
    return bank, now, calls


def test_a_thin_topic_is_refilled_soon_although_the_bank_is_full():
    bank, now, calls = _bank()
    bank.add(_questions("Geography", superquiz_bank.CAP - superquiz_bank.TRIM))
    assert bank.request_refill() is True and bank.request_refill("Science") is False   # the 30s floor
    now[0] += 31
    assert bank.request_refill() is True and calls[-1].endswith("/Science")   # remembered, served proactively
    now[0] += 31
    assert bank.request_refill("Science") is True and len(calls) == 3
    assert bank.status()["thin_topics"] == ["Science"]
    now[0] += superquiz_bank.DEMAND_SECONDS + 1
    assert bank.request_refill() is False and bank.status()["thin_topics"] == []   # demand lapses


def test_wanted_topics_take_turns_and_unknown_names_are_not_remembered():
    bank, now, calls = _bank()
    bank.request_refill("Science")
    for step in range(4):
        now[0] += 31
        bank.request_refill("Science" if step % 2 else "History")
        bank.request_refill("a made up topic")
    assert [url.rsplit("/", 1)[1] for url in calls[:5]] == ["Science", "History", "Science", "History", "Science"]
    assert set(bank._wanted) == {"Science", "History"}


def test_a_thin_topic_nothing_can_add_to_is_asked_for_less_often():
    bank, now, calls = _bank(topics_served=())
    bank.add(_questions("Geography", superquiz_bank.CAP - superquiz_bank.TRIM))
    started = 0
    for _ in range(20):
        started += bank.request_refill("Engineering")
        now[0] += 31
    assert started <= 5


def test_every_source_gets_to_go_first():
    order = []

    def lane(key):
        return providers.Lane(key, key, "opentdb.com", lambda t, c, g: (order.append(key), [])[1], 5)
    bank, _, _ = _bank(lanes=(lane("a"), lane("b"), lane("c")))
    for _ in range(3):
        bank.refill()
    assert order[::3] == ["a", "b", "c"]


def test_nothing_is_fetched_after_opting_out_even_mid_pass():
    holder, asked = [], []

    def first(topic, count, get_json):
        get_json("https://opentdb.com/one")
        holder[0].set_online(False)
        get_json("https://opentdb.com/two")
        return []
    lanes = (providers.Lane("a", "A", "opentdb.com", first, 5),
             providers.Lane("b", "B", "opentdb.com", lambda t, c, g: (asked.append("second"), [])[1], 5))
    bank, now, calls = _bank(lanes=lanes)
    holder.append(bank)
    bank.request_refill("Science")
    now[0] += 3600
    assert bank.request_refill("Science") is False
    assert calls == ["https://opentdb.com/one"] and asked == []
    assert bank._lane_state["a"]["state"] == "idle"   # stopping is not the source failing


def test_a_flood_in_one_topic_does_not_push_out_a_small_one(monkeypatch):
    monkeypatch.setattr(superquiz_bank, "CAP", 40)
    monkeypatch.setattr(superquiz_bank, "TRIM", 10)
    bank = superquiz_bank.Bank(None)
    bank.add(_questions("Food", 4, difficulty="hard"))
    for round_ in range(5):
        bank.add(_questions("Science", 20, f"round {round_}"))
    assert bank.topics() == {"Food": 4, "Science": 26} and bank.size() == 30
    assert bank.all()[-1]["question"] == "Science round 4 number 19?"
    assert bank.add(_questions("Food", 4, difficulty="hard")) == 0   # still known, not added twice


def test_an_offline_source_keeps_its_topic_questions():
    asked = []

    def offline(topic, count, get_json):
        asked.append(topic)
        return _questions(topic or "General Knowledge", 2)
    bank, _, _ = _bank(lanes=(providers.Lane("g", "G", "", offline, 2),))
    bank.request_refill("Science")
    assert asked == ["Science"] and bank.topics() == {"Science": 2}


def test_a_short_deck_brings_the_next_top_up_forward_and_names_the_difficulty():
    asked = []

    def fetch(topic, count, get_json, difficulty=None):
        asked.append((topic, difficulty))
        get_json("https://opentdb.com/x")
        return _questions(topic or "General Knowledge", 2, f"live{len(asked)}", difficulty or "medium")
    bank, now, _ = _bank(lanes=(providers.Lane("a", "A", "opentdb.com", fetch, 5, True),))
    bank.add(_questions("Geography", superquiz_bank.CAP - superquiz_bank.TRIM))
    bank.add(_questions("Science", superquiz_bank.THIN_TOPIC))
    assert bank.request_refill("Science") is True   # first time asked
    now[0] += 31
    assert bank.request_refill("Science") is False   # neither thin nor short: the full bank waits
    assert bank.request_refill("Science", "hard", 4) is True and asked[-1] == ("Science", "hard")
    assert bank.request_refill("Science", "hard", 4) is False   # never inside the 30s floor
    bank.set_online(False)
    now[0] += 31
    assert bank.request_refill("Science", "hard", 4) is False and len(asked) == 2


def test_a_difficulty_reaches_only_the_sources_that_take_one():
    seen = []
    for key, parameter in (("opentdb", "difficulty=hard"), ("trivia_api", "difficulties=hard")):
        lane = next(lane for lane in providers.LANES if lane.key == key)
        providers.pull(lane, "Science", lambda url: (seen.append(url), {})[1], difficulty="hard")
        assert parameter in seen[-1]
        providers.pull(lane, "Science", lambda url: (seen.append(url), {})[1], difficulty="challenge")
        assert "difficult" not in seen[-1]


def test_a_trimmed_question_is_not_added_again_even_after_a_restart(monkeypatch, tmp_path):
    monkeypatch.setattr(superquiz_bank, "CAP", 40)
    monkeypatch.setattr(superquiz_bank, "TRIM", 10)
    flood = _questions("Science", 50)
    bank = superquiz_bank.Bank(tmp_path)
    bank.add(flood)
    assert bank.size() == 30 and bank.add(flood) == 0
    again = superquiz_bank.Bank(tmp_path)
    assert again.size() == 30 and again.add(flood) == 0 and again.add(_questions("Science", 1, "new")) == 1
    monkeypatch.setattr(superquiz_bank, "DROPPED_CAP", 5)   # bounded: the oldest marks go first
    again.add(_questions("Science", 20, "more"))
    assert len(again._dropped) == 5


def test_source_turn_backoff_and_session_survive_a_restart_without_a_request(monkeypatch, tmp_path):
    monkeypatch.setattr(providers.SESSION, "token", "")
    now, wall, asked = [1000.0], [5_000_000.0], []

    def down(topic, count, get_json):
        asked.append("a")
        providers.SESSION.token = "abcdef0123456789"
        raise OSError
    lanes = (providers.Lane("a", "A", "opentdb.com", down, 5),
             providers.Lane("b", "B", "opentdb.com", lambda t, c, g: (asked.append("b"), [])[1], 5))

    def start():
        return superquiz_bank.Bank(tmp_path, lanes=lanes, clock=lambda: now[0], wall=lambda: wall[0],
                                   get_json=lambda url, d: asked.append(url))
    start().refill()
    providers.SESSION.token, asked[:], now[0] = "", [], 7.0   # a new process has a new monotonic clock
    wall[0] += 100
    bank = start()
    assert asked == [] and providers.SESSION.token == "abcdef0123456789"
    assert bank._lane_state["a"]["retry_at"] == now[0] + superquiz_bank.BACKOFF_FIRST - 100
    bank.refill()
    assert asked == ["b"]   # "a" is still backed off
    now[0] += superquiz_bank.BACKOFF_FIRST
    asked.clear()
    bank.refill()
    assert asked == ["a", "b"] and bank._lane_state["a"]["wait"] == 2 * superquiz_bank.BACKOFF_FIRST


def test_the_a_large_topic_is_used_up_before_anything_repeats(monkeypatch):
    bank = superquiz_bank.Bank(None)
    bank.add(_questions("Geography", 300))
    monkeypatch.setitem(superquiz_bank._SHARED, "bank", bank)
    seen: set = set()
    total = len(superquiz_questions._pool("Geography", set()))
    assert total > 300
    while len(seen) < total:
        deck = superquiz_questions.get_questions("Geography", 10, excluded_signatures=seen)
        marks = {superquiz_bank.signature(q) for q in deck}
        assert deck and len(marks) == len(deck) and not marks & seen
        seen |= marks
    assert superquiz_questions.get_questions("Geography", 10, excluded_signatures=seen) == []
