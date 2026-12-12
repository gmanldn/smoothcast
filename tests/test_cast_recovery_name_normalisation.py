"""The two-failure loop guard must hold when a receiver name carries stray whitespace or control characters (#900)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from cast_recovery import FailureContext, plan_recovery  # noqa: E402

RAW = "Living Room TV " + chr(0x202E) + chr(7)   # trailing space, bidi override, bell: cleaned to "Living Room TV"


def kinds(plan):
    return [o.kind for o in plan.options]


def test_retry_is_withdrawn_after_two_failures_even_for_an_untidy_name():
    ctx = FailureContext(device=RAW, error_code="cast.receiver_offline",
                         tried=((RAW, "direct"),))
    assert "retry" not in kinds(plan_recovery(ctx)), "history under the raw name must count"
    first = FailureContext(device=RAW, error_code="cast.receiver_offline")
    assert "retry" in kinds(plan_recovery(first))


def test_a_failed_alternate_target_is_not_offered_again_under_an_untidy_name():
    ctx = FailureContext(device="Kitchen", error_code="cast.receiver_offline",
                         targets=(RAW,), tried=((RAW, "direct"), (RAW, "direct")))
    plan = plan_recovery(ctx)
    assert [o.device for o in plan.options if o.kind == "alternate_target"] == []


def test_tidy_names_behave_as_before():
    ctx = FailureContext(device="TV", error_code="cast.receiver_offline",
                         targets=("Kitchen",), tried=(("TV", "direct"),))
    plan = plan_recovery(ctx)
    assert "retry" not in kinds(plan)
    assert [o.device for o in plan.options if o.kind == "alternate_target"] == ["Kitchen"]


def test_malformed_history_entries_are_ignored_not_fatal():
    ctx = FailureContext(device="TV", error_code="cast.receiver_offline",
                         tried=(("TV",), None, ["TV", "direct"], ("TV", ["x"]), (1, 2), ("TV", "direct")))  # type: ignore[arg-type]
    assert "retry" not in kinds(plan_recovery(ctx))
