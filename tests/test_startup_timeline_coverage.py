"""startup_timeline marks, snapshot ordering/budget and idle recording."""
import pytest

import startup_timeline as st


@pytest.fixture(autouse=True)
def _clean():
    st.reset()
    yield
    st.reset()


class _Stats:
    def __init__(self):
        self.rows = []

    def record(self, name, ms):
        self.rows.append((name, ms))


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(st.time, "monotonic", lambda: now["t"])
    st.reset()
    return now


def test_marks_are_first_write_wins_and_ordered(clock):
    clock["t"] += 0.5
    st.mark("b")
    clock["t"] += 0.25
    st.mark("a")
    st.mark("b")                       # ignored
    snap = st.snapshot()
    assert list(snap["marks_ms"]) == ["b", "a"]    # by time, not by name
    assert snap["marks_ms"] == {"b": 500.0, "a": 750.0}
    assert snap["within_budget"] is None
    assert snap["budget_ms"] == st.BUDGET_MS


@pytest.mark.parametrize("elapsed,within", [
    (st.BUDGET_MS / 1000.0, True),            # exactly on budget
    (st.BUDGET_MS / 1000.0 + 0.001, False),
])
def test_within_budget_edge(clock, elapsed, within):
    clock["t"] += elapsed
    st.mark("interactive")
    assert st.snapshot()["within_budget"] is within


def test_mark_idle_records_reached_phases_only(clock, monkeypatch):
    import latency_stats
    stats = _Stats()
    monkeypatch.setattr(latency_stats, "shared", lambda: stats)
    clock["t"] += 0.1
    st.mark("main")
    clock["t"] += 0.1
    st.mark("presented")
    assert st.mark_idle() is False     # one-shot GLib idle callback
    names = [n for n, _ in stats.rows]
    assert names == ["app.startup", "startup.main", "startup.presented"]
    assert dict(stats.rows)["app.startup"] == pytest.approx(200.0)


def test_reset_clears_marks_and_restarts_clock(clock):
    st.mark("x")
    clock["t"] += 5
    st.reset()
    assert st.snapshot()["marks_ms"] == {}
    st.mark("y")
    assert st.snapshot()["marks_ms"]["y"] == 0.0
