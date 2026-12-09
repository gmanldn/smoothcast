from concurrent.futures import ThreadPoolExecutor

from owner_loop import OwnerLoop


def test_cancelled_long_delay_timers_are_bounded_and_live_order_is_preserved():
    now = [0.0]
    loop = OwnerLoop(clock=lambda: now[0])
    seen = []
    loop.timeout_add_seconds(10, seen.append, "first")
    for _ in range(10000):
        source = loop.timeout_add_seconds(3600, seen.append, "cancelled")
        assert loop.source_remove(source)
        assert len(loop._heap) <= 64
    loop.timeout_add_seconds(10, seen.append, "second")
    loop.timeout_add_seconds(5, seen.append, "earlier")
    now[0] = 5
    assert loop.run_pending() == 1
    now[0] = 10
    assert loop.run_pending() == 2
    assert seen == ["earlier", "first", "second"]
    assert not loop._heap and not loop._sources


def test_concurrent_cancelled_sources_do_not_displace_repeating_work():
    now = [0.0]
    loop = OwnerLoop(clock=lambda: now[0])
    seen = []
    repeating = loop.timeout_add_seconds(1, lambda: seen.append(now[0]) or True)

    def churn():
        for _ in range(2000):
            source = loop.timeout_add_seconds(3600, lambda: False)
            assert loop.source_remove(source)

    with ThreadPoolExecutor(max_workers=4) as workers:
        for future in [workers.submit(churn) for _ in range(4)]:
            future.result(timeout=5)
    assert len(loop._heap) <= 64
    for i in range(1, 4):
        now[0] = i
        assert loop.run_pending() == 1
    assert seen == [1, 2, 3]
    assert loop.source_remove(repeating)
    assert not loop._heap and not loop._sources


def test_self_cancellation_during_compaction_cannot_repeat():
    loop = OwnerLoop(clock=lambda: 0.0)
    seen = []

    def callback():
        seen.append(1)
        for _ in range(100):
            source = loop.timeout_add_seconds(3600, lambda: False)
            assert loop.source_remove(source)
        assert loop.source_remove(own)
        return True

    own = loop.idle_add(callback)
    assert loop.run_pending() == 1
    assert loop.run_pending() == 0
    assert seen == [1] and not loop._heap
