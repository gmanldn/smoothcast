"""The existing coordinator must stop admissions after a grant or uncertain mutation."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q


class Boundary:
    def __init__(self):
        self.inhibited = False
        self.polls = []

    def poll(self, holder, **kwargs):
        self.polls.append(holder)
        return True

    def inhibit(self):
        self.inhibited = True


@pytest.fixture
def queue(monkeypatch):
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    monkeypatch.setattr(q, "preflight_waiting", lambda rows: None)
    monkeypatch.setattr(q, "preview_chain", lambda rows: None)
    seen = []
    monkeypatch.setattr(q, "integrate_with_retry", lambda n, *a, **kw: seen.append(n) or True)
    return seen


def test_grant_between_confirmed_tickets_prevents_next_admission(queue):
    boundary = Boundary()
    assert q.sweep(True, 20, "holder", rows=[1, 2, 3], boundary=boundary)
    assert queue == [1]
    assert boundary.polls == ["holder"]


def test_dry_run_never_polls_mailbox(queue):
    boundary = Boundary()
    assert q.sweep(False, 20, "holder", rows=[1, 2], boundary=boundary)
    assert queue == [1, 2]
    assert not boundary.polls


def test_uncertain_ticket_inhibits_future_handoffs(queue, monkeypatch):
    boundary = Boundary()

    def uncertain(*args, **kwargs):
        raise q.MutationUncertain("lost merge acknowledgement")

    monkeypatch.setattr(q, "integrate_with_retry", uncertain)
    assert q.sweep(True, 20, "holder", rows=[1, 2], boundary=boundary)
    assert boundary.inhibited
    assert not boundary.polls


def test_promotion_helpers_participate_in_runtime_refresh():
    for name in ("promotion_boundary.py", "promotion_mailbox.py", "promotion_handoff.py"):
        assert "scripts/ci/" + name in q.RUNTIME_HELPERS
