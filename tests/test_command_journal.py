import sys
from pathlib import Path

import sqlite3

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import command_journal as cj
import command_receipt as cr


def test_append_is_idempotent_ordered_and_durable_across_reopen(tmp_path):
    p = str(tmp_path / "j.db")
    j = cj.CommandJournal(p)
    a = j.append("a", "play")
    b = j.append("b", "seek", 30)
    assert j.append("a", "pause")["action"] == "play" and j.append("a", "play")["seq"] == a["seq"]
    assert a["seq"] < b["seq"] and b["arg"] == "30" and a["status"] == cr.ACCEPTED
    j.close()
    j2 = cj.CommandJournal(p)
    assert [r["command_id"] for r in j2.prefix()] == ["a", "b"]
    assert [r["command_id"] for r in j2.prefix(after_seq=a["seq"])] == ["b"]
    assert [r["command_id"] for r in j2.pending()] == ["a", "b"]
    j2.close()


def test_receipt_only_moves_forward_and_terminal_is_final(tmp_path):
    j = cj.CommandJournal(str(tmp_path / "j.db"))
    j.append("a", "play")
    assert j.settle("a", cr.EXECUTING) and j.get("a")["status"] == cr.EXECUTING
    assert j.settle("a", cr.CONFIRMED, "ok")
    assert not j.settle("a", cr.FAILED) and not j.settle("a", cr.EXECUTING)
    assert j.get("a")["status"] == cr.CONFIRMED and j.get("a")["message"] == "ok"
    assert not j.settle("nope", cr.CONFIRMED) and not j.settle("a", "bogus")
    assert j.pending() == []


def test_trim_is_bounded_and_never_drops_pending(tmp_path):
    j = cj.CommandJournal(str(tmp_path / "j.db"), max_rows=5)
    j.append("keep", "play")
    for i in range(20):
        j.append(f"n{i}", "pause")
        j.settle(f"n{i}", cr.CONFIRMED)
    assert j.get("keep")["status"] == cr.ACCEPTED
    assert len(j.prefix(limit=10**6)) <= 7
    assert j.get("n19") is not None and j.get("n0") is None


def test_failed_append_rolls_back_and_journal_stays_usable(tmp_path):
    j = cj.CommandJournal(str(tmp_path / "j.db"))
    j.append("old", "play")
    j.settle("old", cr.CONFIRMED)
    with pytest.raises(sqlite3.IntegrityError):
        j.append("x", None)  # action NOT NULL violated: must raise, not look committed
    assert j.get("x") is None and [r["command_id"] for r in j.prefix()] == ["old"]
    assert j.append("y", "play")["seq"] == 2
