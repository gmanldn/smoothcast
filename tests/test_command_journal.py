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


_CRASH = (
    "import os, sys\n"
    "sys.path.insert(0, sys.argv[2])\n"
    "import command_journal as cj\n"
    "j = cj.CommandJournal(sys.argv[1])\n"
    "j.append('done', 'play'); j.settle('done', 'confirmed', 'ok')\n"
    "j.append('mid', 'seek', 30)\n"
    "j.append('run', 'pause'); j.settle('run', 'executing')\n"
    "os._exit(9)  # killed with no close/commit hook: between append and settle\n"
)


def test_kill_between_append_and_settle_surfaces_pending_on_reopen(tmp_path):
    import subprocess
    p = str(tmp_path / "j.db")
    src = str(Path(__file__).resolve().parents[1] / "src")
    assert subprocess.run([sys.executable, "-c", _CRASH, p, src], timeout=60).returncode == 9
    j = cj.CommandJournal(p)
    pend = j.pending()
    assert [(r["command_id"], r["status"]) for r in pend] == [("mid", cr.ACCEPTED), ("run", cr.EXECUTING)]
    assert j.get("done")["status"] == cr.CONFIRMED and j.get("done")["message"] == "ok"
    # restart resolves each pending row forward; none is silently lost or re-run as new
    assert j.append("mid", "seek", 30)["seq"] == pend[0]["seq"]
    for r in pend:
        assert j.settle(r["command_id"], cr.UNCERTAIN, "interrupted by restart")
    assert j.pending() == [] and j.get("mid")["status"] == cr.UNCERTAIN
    j.close()


def test_row_fields_are_bounded_so_one_phone_command_cannot_bloat_the_journal(tmp_path):
    j = cj.CommandJournal(str(tmp_path / "j.db"))
    big = "x" * 1_000_000
    row = j.append("c1", "seek", big)
    assert len(row["arg"]) == cj.MAX_ARG
    assert j.settle("c1", cr.FAILED, big)
    assert len(j.get("c1")["message"]) == cj.MAX_MESSAGE
    # An identity or action that cannot be stored faithfully is refused, never truncated
    # (truncation could alias two distinct commands onto one receipt).
    for cid, action in ((big, "play"), ("c2", big), ("", "play"), ("c3", "")):
        with pytest.raises(ValueError):
            j.append(cid, action)
    assert [r["command_id"] for r in j.prefix()] == ["c1"]
    j.close()


def test_open_stamps_schema_version_and_adopts_an_unstamped_journal(tmp_path):
    p = str(tmp_path / "j.db")
    db = sqlite3.connect(p)  # a journal written before versioning: table present, user_version 0
    db.execute(cj._SCHEMA)
    db.execute("INSERT INTO command_journal (command_id, action, status) VALUES ('old','play','accepted')")
    db.commit()
    db.close()
    j = cj.CommandJournal(p)
    assert j.get("old")["seq"] == 1
    j.close()
    assert sqlite3.connect(p).execute("PRAGMA user_version").fetchone()[0] == cj.SCHEMA_VERSION


def test_newer_schema_is_refused_without_touching_it(tmp_path):
    p = str(tmp_path / "j.db")
    cj.CommandJournal(p).close()
    db = sqlite3.connect(p)
    db.execute(f"PRAGMA user_version={cj.SCHEMA_VERSION + 1}")
    db.commit()
    db.close()
    with pytest.raises(cj.JournalVersionError):
        cj.CommandJournal(p)
    assert sqlite3.connect(p).execute("PRAGMA user_version").fetchone()[0] == cj.SCHEMA_VERSION + 1
