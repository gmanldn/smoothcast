"""Headless acceptance for slow receiver volume acknowledgements (#783)."""
from collections import deque

import pytest

from sleep_fade import SleepFader


@pytest.mark.parametrize("cancel_while_pending", [False, True])
def test_fade_coalesces_slow_volume_writes_and_cancels(cancel_while_pending):
    pending = deque()
    writes = []

    def set_volume(device, value):
        writes.append((device, value))
        return True

    def run(work, done):
        assert not pending, "more than one outstanding receiver request"
        pending.append((work, done))

    def ack():
        work, done = pending.popleft()
        done(work())

    fader = SleepFader(lambda _device: 60, set_volume, run)

    def tick(now, deadline=1000):
        fader.tick(now=now, deadline=deadline, fade_seconds=30,
                   device="TV", active=True)

    tick(975)
    ack()  # initial read
    tick(976)  # 48%; acknowledgement held over the next five ticks
    for now in range(977, 982):
        tick(now)
        assert len(pending) == 1 and writes == []
    if cancel_while_pending:
        tick(982, deadline=0)
        assert len(pending) == 1
        ack()
    else:
        ack()
        tick(982)
        assert len(pending) == 1
        ack()
        assert writes[-1] == ("TV", 36)  # latest eligible value, no queued intermediate writes
    tick(983, deadline=0)
    assert len(pending) == 1
    ack()
    for now in range(984, 990):
        tick(now, deadline=0)
    assert not pending and fader.phase is None
    assert writes == ([("TV", 48), ("TV", 60)] if cancel_while_pending
                      else [("TV", 48), ("TV", 36), ("TV", 60)])
