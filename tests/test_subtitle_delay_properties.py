"""Algebraic guards for the subtitle delay maths (#5133).

The example tests pin individual numbers. These check the laws that keep subtitles in sync
whatever the inputs: the delay is always a bounded whole number of ms, a step then its opposite
returns to the start (away from the clamp), and the two ``setpts`` filters around the subtitle
renderer always cancel exactly, so the delay can never leak into audio/video timing.
"""
import random
import re

import subtitle_delay as sd

PTS = re.compile(r"setpts=PTS([+-]\d+\.\d{3})/TB")


def _shift(text):
    return float(PTS.fullmatch(text).group(1))


def test_normalize_is_bounded_whole_ms_and_idempotent():
    rng = random.Random(5133)
    for _ in range(5000):
        raw = rng.choice([rng.uniform(-1e6, 1e6), rng.randint(-10**9, 10**9), float("nan"), float("inf"),
                          None, True, "12", rng.uniform(-40, 40)])
        value = sd.normalize(raw)
        assert type(value) is int and -sd.LIMIT_MS <= value <= sd.LIMIT_MS, (raw, value)
        assert sd.normalize(value) == value


def test_step_up_then_down_returns_to_start_away_from_the_clamp():
    for ms in range(-sd.LIMIT_MS + sd.STEP_MS, sd.LIMIT_MS - sd.STEP_MS + 1, 37):
        assert sd.step(sd.step(ms, 1), -1) == ms, ms


def test_before_and_after_shifts_cancel_exactly_so_av_sync_is_untouched():
    rng = random.Random(51)
    for _ in range(5000):
        offset, delay = rng.choice([0, rng.uniform(0, 7200), rng.uniform(0, 5)]), rng.randint(-sd.LIMIT_MS, sd.LIMIT_MS)
        pair = sd.filter_shift(offset, delay)
        if pair is None:
            assert abs(offset - delay / 1000) < 0.0005
            continue
        assert _shift(pair[0]) + _shift(pair[1]) == 0, (offset, delay, pair)
        # a positive delay (cues later) must pull timestamps earlier before the renderer
        if offset == 0 and delay > 0:
            assert _shift(pair[0]) < 0


def test_label_never_shows_a_value_the_delay_cannot_hold():
    for ms in range(-sd.LIMIT_MS - 500, sd.LIMIT_MS + 501, 250):
        text = sd.label(ms)
        assert text == "Off" or abs(float(text.replace("−", "-").split()[0])) <= 30.0, (ms, text)
