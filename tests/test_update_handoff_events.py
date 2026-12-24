"""Malformed interruptions must never leave a rolling handoff eligible to commit."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import update_handoff as uh


@pytest.mark.parametrize("state", [uh.IDLE, uh.PREPARING, uh.READY, uh.COMMITTED, uh.ABORTED])
@pytest.mark.parametrize("event", [[], {}, {"seek"}, None, True, 7, b"seek", "unknown"])
def test_unknown_event_fails_closed_at_every_phase(state, event):
    prior = uh.Handoff(state=state, reason="previous", rollback_required=state == uh.ABORTED)
    result = uh.interrupt(prior, event)
    if state in (uh.COMMITTED, uh.ABORTED):
        assert result is prior
    else:
        assert result.state == uh.ABORTED and result.reason == "uncertain_event"
        assert result.rollback_required is (state != uh.IDLE)
        assert uh.interrupt(result, event) is result
        assert not uh.rollback(result).rollback_required


@pytest.mark.parametrize("event", ["seek", "load", "source_change", "rate_change"])
def test_recognised_interruptions_retain_reason(event):
    for state in (uh.PREPARING, uh.READY):
        result = uh.interrupt(uh.Handoff(state=state), event)
        assert result.state == uh.ABORTED and result.reason == event
        assert result.rollback_required
