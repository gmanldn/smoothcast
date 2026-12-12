"""JSON can carry integers of any size and floats like 1e999 (inf): float()/int() on them raises
OverflowError, which these readers did not catch. peer and receiver telemetry must degrade like any unusable value."""
import pytest

import buffer_health
import core_liveness
import mesh_heartbeat
import network_activity

HUGE, INF = 10**400, float("inf")

CASES = {
    "core_liveness._bounded": core_liveness._bounded,
    "buffer_health._ahead": buffer_health._ahead,
    "mesh_heartbeat._count": mesh_heartbeat._count,
    "network_activity._number": network_activity._number,
}


@pytest.mark.parametrize("name", sorted(CASES))
@pytest.mark.parametrize("hostile", [HUGE, -HUGE, INF], ids=["huge", "-huge", "inf"])
def test_huge_or_infinite_numbers_degrade_like_any_unusable_value(name, hostile):
    fn = CASES[name]
    try:
        fn(hostile)
    except OverflowError as exc:
        pytest.fail(f"{name} raised {exc!r}")
