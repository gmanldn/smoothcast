"""SuperQuiz's own maths and logic questions: generated, so they never run out (#9863).

Original to SmoothCast (same licence as the project): no provider, no network, no data
file. Each answer is computed, and the wrong answers are the slips a player would make.
Pass a seeded ``random.Random`` for a reproducible set.
"""
from __future__ import annotations

import random
from typing import Callable, Optional

LABEL = "SmoothCast generators"
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_NAMES = ("Ada", "Ben", "Cleo", "Dev", "Esme", "Finn", "Gita", "Hugo", "Iris", "Jon", "Kofi", "Lena")
_ROMAN = ((100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))
Made = tuple[str, str, list[str], str]   # prompt, answer, wrong answers, difficulty


def _numbers(rng: random.Random, answer: int, *slips: int) -> list[str]:
    """Three distinct non-negative wrong numbers: the likely slips first, then near misses."""
    wrong: list[int] = []
    near = [answer + d for d in rng.sample((-10, -3, -2, -1, 1, 2, 3, 10, 11, 12), 10)]
    for value in (*slips, *near):
        if value >= 0 and value != answer and value not in wrong:
            wrong.append(value)
        if len(wrong) == 3:
            break
    return [str(v) for v in wrong]


def _order(rng: random.Random) -> Made:
    a, b, c = rng.randint(2, 20), rng.randint(2, 12), rng.randint(2, 12)
    answer = a + b * c
    return f"What is {a} + {b} × {c}?", str(answer), _numbers(rng, answer, (a + b) * c, a * b + c), "easy"


def _percent(rng: random.Random) -> Made:
    rate, base = rng.choice((5, 10, 15, 20, 25, 30, 40, 60, 75)), 20 * rng.randint(2, 40)
    answer = base * rate // 100
    return f"What is {rate}% of {base}?", str(answer), _numbers(rng, answer, base - answer, answer * 2), "easy"


def _equation(rng: random.Random) -> Made:
    x, a, b = rng.randint(2, 15), rng.randint(2, 9), rng.randint(1, 20)
    total = a * x + b
    return f"If {a}x + {b} = {total}, what is x?", str(x), _numbers(rng, x, total // a, total - b), "medium"


def _sequence(rng: random.Random) -> Made:
    kind = rng.choice(("add", "double", "square", "sum"))
    if kind == "add":
        start, step = rng.randint(1, 30), rng.randint(3, 17)
        terms = [start + step * i for i in range(5)]
    elif kind == "double":
        start, ratio = rng.randint(1, 9), rng.choice((2, 3))
        terms = [start * ratio ** i for i in range(5)]
    elif kind == "square":
        start = rng.randint(1, 12)
        terms = [(start + i) ** 2 for i in range(5)]
    else:
        terms = [rng.randint(1, 6), rng.randint(7, 12)]
        while len(terms) < 5:
            terms.append(terms[-1] + terms[-2])
    answer = terms[-1]
    shown = ", ".join(map(str, terms[:-1]))
    slip = terms[-2] + (terms[-2] - terms[-3])
    return f"What comes next: {shown}, …?", str(answer), _numbers(rng, answer, slip), "medium"


def _average(rng: random.Random) -> Made:
    mean = rng.randint(8, 60)
    a, b = rng.randint(1, 7), rng.randint(1, 7)
    values = rng.sample((mean - a, mean - b, mean + a + b), 3)
    return (f"What is the mean of {values[0]}, {values[1]} and {values[2]}?", str(mean),
            _numbers(rng, mean, sorted(values)[1], sum(values)), "medium")


def _angles(rng: random.Random) -> Made:
    a, b = rng.randint(20, 90), rng.randint(20, 80)
    answer = 180 - a - b
    return (f"A triangle has angles of {a}° and {b}°. How many degrees is the third?", str(answer),
            _numbers(rng, answer, 360 - a - b, a + b), "easy")


def _roman(rng: random.Random) -> Made:
    value = rng.randint(14, 199)
    left, numeral = value, ""
    for size, letters in _ROMAN:
        while left >= size:
            numeral, left = numeral + letters, left - size
    return f"Which number is the Roman numeral {numeral}?", str(value), _numbers(rng, value, value + 20, value - 5), "medium"


def _weekday(rng: random.Random) -> Made:
    today, days = rng.randrange(7), rng.randint(10, 200)
    answer = _DAYS[(today + days) % 7]
    return (f"If today is {_DAYS[today]}, what day will it be in {days} days?", answer,
            rng.sample([d for d in _DAYS if d != answer], 3), "hard")


def _ranking(rng: random.Random) -> Made:
    order = rng.sample(_NAMES, 4)   # tallest first
    clues = rng.sample([f"{order[i]} is taller than {order[i + 1]}" for i in range(3)], 3)
    place = rng.choice((0, 3))
    word = "tallest" if place == 0 else "shortest"
    return (f"{'. '.join(clues)}. Who is the {word}?", order[place],
            [n for n in order if n != order[place]], "medium")


def _binary(rng: random.Random) -> Made:
    value = rng.randint(9, 63)
    return (f"What is the binary number {value:b} in decimal?", str(value),
            _numbers(rng, value, value ^ 1, value ^ 4, value * 2), "hard")


_MATHS: tuple[Callable[[random.Random], Made], ...] = (
    _order, _percent, _equation, _sequence, _average, _angles, _roman, _weekday, _ranking)
_BY_TOPIC = {"Mathematics": _MATHS, "Technology": (_binary,), None: (*_MATHS, _binary)}


def generate(topic: Optional[str], count: int, rng: Optional[random.Random] = None) -> list[dict[str, object]]:
    """Up to ``count`` distinct questions for a topic; none for a topic nothing here covers."""
    templates = _BY_TOPIC.get(topic)
    if not templates or count <= 0:
        return []
    rng = rng or random.SystemRandom()
    out: list[dict[str, object]] = []
    seen: set[str] = set()
    order: list[Callable[[random.Random], Made]] = []
    for _ in range(count * 3):   # bounded: a repeated prompt is simply drawn again
        if len(out) >= count:
            break
        order = order or rng.sample(templates, len(templates))   # every kind once before any repeats
        template = order.pop()
        prompt, answer, wrong, difficulty = template(rng)
        if prompt in seen:
            continue
        seen.add(prompt)
        out.append({"question": prompt, "answer": answer, "incorrect_answers": wrong, "difficulty": difficulty,
                    "category": "Technology" if template is _binary else "Mathematics"})
    return out
