"""Edge pins for cast_recovery: which options each catalogued failure may offer, keyword
classification, resume-point clamping, name/history normalisation bounds, the option
ordering helpers and plan_for_window."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_recovery as cr  # noqa: E402


def _kinds(code, **kw):
    plan = cr.plan_recovery(cr.FailureContext("TV", error_code=code, targets=("A", "B"), **kw))
    return [o.kind for o in plan.options]


def test_each_catalogued_failure_offers_only_the_options_that_can_help():
    both = ["alternate_target", "alternate_target"]
    expected = {
        "cast.receiver_offline": ["retry", *both],
        "cast.command_in_progress": ["retry"],
        "cast.playback_changed": ["retry"],
        "cast.playback_unconfirmed": ["retry"],
        "cast.no_supported_format": both,
        "cast.settings_unsupported": both,
        "cast.audio_only_unverified": both,
        "ffmpeg.decoder_timeout": ["retry", "alternate_encoding"],
        "discovery.failed": ["retry"],
        "network.port_in_use": ["retry"],
        "ffmpeg.decoder_failed": [],
        "media.unavailable": [],
        "media.changed": ["retry"],
        "cast.command_failed": ["retry", "alternate_encoding", *both],
    }
    for code, kinds in expected.items():
        assert _kinds(code) == kinds, code
    assert _kinds(None) == _kinds("not.a.code") == expected["cast.command_failed"]


def test_a_non_retryable_catalogued_failure_never_offers_a_retry():
    assert "retry" not in _kinds("ffmpeg.missing")


def test_keyword_classification_is_case_insensitive_and_exact():
    cases = {
        "Receiver OFFLINE": "cast.receiver_offline",
        "host unreachable": "cast.receiver_offline",
        "host not reachable": "cast.receiver_offline",
        "Connection refused": "cast.receiver_offline",
        "no route to host": "cast.receiver_offline",
        "timed out connecting to tv": "cast.receiver_offline",
        "receiver did not respond in time": "cast.receiver_offline",
        "No supported format": "cast.no_supported_format",
        "unsupported format": "cast.no_supported_format",
        "unsupported media": "cast.no_supported_format",
        "codec not supported": "cast.no_supported_format",
        "probe timed out": "ffmpeg.decoder_timeout",
        "took too long": "ffmpeg.decoder_timeout",
        "Discovery failed": "discovery.failed",
        "port still in use": "network.port_in_use",
        "address already in use": "network.port_in_use",
        "DLNA error": "dlna.command_failed",
    }
    for text, code in cases.items():
        assert cr.classify_message(text) == code, text
    for text in ("dlna", "fine", "", None):
        assert cr.classify_message(text) is None, text


def test_safe_position_rejects_non_finite_and_odd_values_and_clamps_to_duration():
    inf, nan = float("inf"), float("nan")
    assert cr.safe_position(inf) == 0.0 and cr.safe_position(nan) == 0.0
    assert cr.safe_position(-1) == 0.0 and cr.safe_position(10 ** 400) == 0.0
    assert cr.safe_position(True) == 0.0 and cr.safe_position("5") == 0.0
    assert cr.safe_position(30, 20) == 20.0 and cr.safe_position(10, 20) == 10.0
    assert cr.safe_position(30, -5) == 30.0 and cr.safe_position(30, 0) == 30.0
    assert cr.safe_position(30, True) == 30.0
    assert cr.safe_position(30, "20") == 30.0
    assert cr.safe_position(30, inf) == 30.0 and cr.safe_position(30, nan) == 30.0
    assert cr.safe_position(30, 10 ** 400) == 30.0


def test_format_position():
    assert cr.format_position(-5) == "0:00"
    assert cr.format_position(59.9) == "0:59"
    assert cr.format_position(3599) == "59:59"
    assert cr.format_position(3600) == "1:00:00"
    assert cr.format_position(3661) == "1:01:01"
    assert cr.format_position(36000 + 125) == "10:02:05"


def test_device_names_are_trimmed_then_cut_to_the_limit():
    name = "  " + "a" * 70
    plan = cr.plan_recovery(cr.FailureContext(name, error_code="cast.command_in_progress"))
    assert plan.options[0].device == "a" * cr.MAX_NAME
    assert cr._clean("\x00 b\u202e") == "b"
    assert cr._clean(5) == ""


def test_history_is_bounded_and_accepts_lists():
    def retry(tried):
        ctx = cr.FailureContext("TV", error_code="cast.command_in_progress", tried=tried)
        return any(o.kind == "retry" for o in cr.plan_recovery(ctx).options)

    assert not retry((("TV", "direct"),))
    assert not retry([["TV", "direct"]])
    assert retry((("TV", "direct", "x"),)) and retry(((1, 2),)) and retry(("TV",))
    junk = tuple((f"o{i}", "direct") for i in range(63))
    assert not retry(junk + (("TV", "direct"),))          # the 64th entry still counts
    assert retry(junk + (("o", "o"), ("TV", "direct")))   # the 65th is ignored


def test_the_encoding_option_names_the_next_rung_and_keeps_the_resume_point():
    ctx = cr.FailureContext("TV", mode="remux", position=42, stage="seek")
    opt = next(o for o in cr.plan_recovery(ctx).options if o.kind == "alternate_encoding")
    assert opt.label == "Convert for TV (transcode)" and opt.mode == "transcode"
    assert opt.position == 42.0 and "while seeking" in opt.reason
    assert not [o for o in cr.plan_recovery(cr.FailureContext("TV", mode="transcode")).options
                if o.kind == "alternate_encoding"]
    ctx = cr.FailureContext("TV", mode="remux", tried=(("TV", "transcode"),) * 2)
    assert not [o for o in cr.plan_recovery(ctx).options if o.kind == "alternate_encoding"]
    ctx = cr.FailureContext("TV", mode="direct", tried=(("TV", "remux"),) * 2)
    opt = next(o for o in cr.plan_recovery(ctx).options if o.kind == "alternate_encoding")
    assert opt.mode == "transcode"
    ctx = cr.FailureContext("TV", mode="direct", tried=(("TV", "remux"),))
    opt = next(o for o in cr.plan_recovery(ctx).options if o.kind == "alternate_encoding")
    assert opt.mode == "remux"


def test_the_stage_words_and_target_option_details():
    for stage, words in (("seek", "while seeking"), ("launch", "while starting"),
                         ("transfer", "during playback")):
        plan = cr.plan_recovery(cr.FailureContext("TV", stage=stage, targets=("A",), position=7))
        target = next(o for o in plan.options if o.kind == "alternate_target")
        assert words in target.reason and target.position == 7.0 and target.device == "A"
        assert target.label == "Continue on A"


def test_target_options_skip_blank_duplicate_and_twice_failed_receivers():
    ctx = cr.FailureContext("TV", targets=("", "TV", "A", "A", "B", "C", "D", "E"),
                            tried=(("B", "direct"),) * 2 + (("C", "direct"),))
    names = [o.device for o in cr.plan_recovery(ctx).options if o.kind == "alternate_target"]
    assert names == ["A", "C", "D"]
    ctx = cr.FailureContext("TV", targets=("A", "B", "C", "D"))
    assert len([o for o in cr.plan_recovery(ctx).options if o.kind == "alternate_target"]) == 3


def test_only_the_first_thirty_two_discovered_targets_are_considered():
    inside = cr.FailureContext("TV", targets=("TV",) * 31 + ("X",))
    outside = cr.FailureContext("TV", targets=("TV",) * 32 + ("Y",))
    assert [o.device for o in cr.plan_recovery(inside).options if o.kind == "alternate_target"] == ["X"]
    assert not [o for o in cr.plan_recovery(outside).options if o.kind == "alternate_target"]


def test_summary_line_lists_each_kind_once_or_none():
    plan = cr.plan_recovery(cr.FailureContext("TV", targets=("A", "B")))
    assert cr.summary_line(plan) == (
        "Recovery: place 0:00 saved; options: retry, alternate_encoding, alternate_target")
    empty = cr.plan_recovery(cr.FailureContext("TV", error_code="media.unavailable"))
    assert cr.summary_line(empty).endswith("options: none")


def _window(**kw):
    base = dict(_device=lambda: "TV", tracker=SimpleNamespace(value=lambda: 50.0), session=None,
                _attempt_mode="", _cast_tried=(), devices=(), device_info={})
    base.update(kw)
    return SimpleNamespace(**base)


def test_plan_for_window_reads_the_live_state():
    assert cr.plan_for_window(_window(_device=lambda: "")) is None
    assert cr.plan_for_window(object()) is None
    plan = cr.plan_for_window(_window(device_info={"duration": 20}), "device offline")
    assert plan.position == 20.0
    plan = cr.plan_for_window(_window(tracker=None))
    assert plan.position == 0.0
    session = SimpleNamespace(mode="remux")
    plan = cr.plan_for_window(_window(session=session))
    assert [o.mode for o in plan.options if o.kind == "alternate_encoding"] == ["transcode"]
    assert "during playback" in next(
        (o.reason for o in cr.plan_for_window(_window(
            session=session, devices=(SimpleNamespace(name="A"),))).options
         if o.kind == "alternate_target"))
    assert "while starting" in next(
        o.reason for o in cr.plan_for_window(_window(devices=(SimpleNamespace(name="A"),))).options
        if o.kind == "alternate_target")
    plan = cr.plan_for_window(_window(session=session, _attempt_mode="transcode"))
    assert not [o for o in plan.options if o.kind == "alternate_encoding"]
    plan = cr.plan_for_window(_window(devices=(SimpleNamespace(name=""), SimpleNamespace(name="A"))))
    assert [o.device for o in plan.options if o.kind == "alternate_target"] == ["A"]


def test_plan_for_window_uses_only_the_last_sixteen_failures():
    tried = [("x", "y")] * 5 + [("TV", "direct")] + [("o", "o")] * 15
    plan = cr.plan_for_window(_window(_cast_tried=tried), "device offline")
    assert not [o for o in plan.options if o.kind == "retry"]
