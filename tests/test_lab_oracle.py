"""The lab's wire oracle judges recorded receiver calls independently (#5123)."""
import pytest

import lab_oracle as lo

PASSIVE = [("urn:x-cast:com.google.cast.tp.heartbeat", {"type": "PING"}),
           ("urn:x-cast:com.google.cast.receiver", {"type": "GET_STATUS"}),
           ("urn:x-cast:com.google.cast.media", {"type": "GET_STATUS"})]
PLAY = PASSIVE + [("urn:x-cast:com.google.cast.media", {"type": "LOAD"}),
                  ("urn:x-cast:com.google.cast.media", {"type": "PLAY"})]


def test_passive_observation_passes_with_no_control_actions():
    assert lo.judge(PASSIVE, expected=[]).ok


@pytest.mark.parametrize("kind", ["LOAD", "STOP", "LAUNCH", "PAUSE", "SET_VOLUME"])
def test_unsolicited_control_action_is_a_violation(kind):
    verdict = lo.judge(PASSIVE + [("n", {"type": kind})], expected=[])
    assert not verdict.ok and verdict.unexpected == (kind,)


def test_expected_actions_must_appear_in_order_and_report_observed():
    assert lo.judge(PLAY, expected=["LOAD", "PLAY"]).ok
    verdict = lo.judge(PLAY, expected=["PLAY", "LOAD"])
    assert not verdict.ok and verdict.missing == ("LOAD",)
    assert verdict.observed == ("LOAD", "PLAY")


def test_extra_control_action_beyond_expected_fails():
    verdict = lo.judge(PLAY + [("n", {"type": "STOP"})], expected=["LOAD", "PLAY"])
    assert not verdict.ok and verdict.unexpected == ("STOP",)


def test_malformed_calls_fail_closed():
    assert not lo.judge([("n", "garbage")], expected=[]).ok
    assert not lo.judge([("n", {})], expected=[]).ok
