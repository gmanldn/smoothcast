"""Real SQLite durability, operation fencing and crash recovery, no service I/O."""
from contextlib import closing
from dataclasses import replace
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from service_rollout_journal import Intent, Journal, Receipt, RecoveryProof

OLD, NEW, NEXT = (c * 40 for c in "abc")
FIRST = Intent("mesh", 1, OLD, "old-birth", NEW)


@pytest.fixture
def journal(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    j = Journal(directory / "mesh.sqlite", "mesh")
    j.initialise()
    return j


def test_terminal_receipt_cannot_replay_and_next_operation_is_exact(journal):
    assert journal.read() == Receipt(0, "idle", None)
    assert not journal.record(replace(FIRST, serial=2), "intent")
    assert journal.record(FIRST, "intent")
    assert not journal.record(FIRST, "intent")
    assert not journal.record(replace(FIRST, serial=2), "intent")
    assert not journal.record(replace(FIRST, candidate_sha=NEXT), "committed")
    assert journal.record(FIRST, "committed")
    assert not journal.record(FIRST, "intent")
    assert not journal.record(FIRST, "rolled_back")
    second = Intent("mesh", 2, NEW, "new-birth", NEXT)
    assert journal.record(second, "intent")
    assert journal.record(second, "rolled_back")
    assert journal.read() == Receipt(2, "rolled_back", second)


def test_journal_connection_syncs_the_rollback_journal_unlink(journal):
    with closing(journal._connect()) as db:
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 3  # EXTRA
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_journal_in_another_mode_is_refused_without_a_write(journal):
    """In WAL mode EXTRA no longer makes a commit durable, so nothing may use it (#8929)."""
    assert journal.record(FIRST, "intent")
    with closing(sqlite3.connect(journal.path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    with pytest.raises(RuntimeError, match="unexpected rollout journal mode"):
        journal.read()
    with pytest.raises(RuntimeError, match="unexpected rollout journal mode"):
        journal.record(FIRST, "committed")
    with closing(sqlite3.connect(journal.path)) as db:
        assert db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    assert journal.read() == Receipt(1, "intent", FIRST)


def test_missing_or_uninitialised_journal_does_not_enrol_itself(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    j = Journal(directory / "mesh.sqlite", "mesh")
    with pytest.raises(OSError):
        j.record(FIRST, "intent")
    assert not j.path.exists()
    fd = os.open(j.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with pytest.raises(RuntimeError, match="schema"):
        j.record(FIRST, "intent")
    with pytest.raises(FileExistsError):
        j.initialise()


def test_wrong_owner_and_future_schema_refused(journal):
    with pytest.raises(RuntimeError, match="owner"):
        Journal(journal.path, "portal").read()
    with closing(sqlite3.connect(journal.path)) as db, db:
        db.execute("PRAGMA user_version=2")
    with pytest.raises(RuntimeError, match="schema"):
        journal.record(FIRST, "intent")
    with closing(sqlite3.connect(journal.path)) as db, db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)


def test_garbage_bytes_journal_fails_closed_and_is_preserved(journal):
    """A corrupt file is never read as idle, written through or re-enrolled (#8929)."""
    garbage = bytes(range(256)) * 16
    journal.path.write_bytes(garbage)
    proof = RecoveryProof(1, "mesh", NEW, "new-birth", True, True, True)
    for operation in (journal.read, lambda: journal.record(FIRST, "intent"),
                      lambda: journal.reconcile(FIRST, proof)):
        with pytest.raises(sqlite3.DatabaseError, match="not a database"):
            operation()
    with pytest.raises(FileExistsError):
        journal.initialise()
    assert journal.path.read_bytes() == garbage


@pytest.mark.parametrize("change", [{"owned": False}, {"healthy": 1}, {"continuity": None},
                                      {"serial": True}, {"serial": 2}, {"service": "portal"},
                                      {"sha": NEXT}, {"instance": "old-birth"}])
def test_uncertain_reconciliation_preserves_intent(journal, change):
    assert journal.record(FIRST, "intent")
    proof = RecoveryProof(1, "mesh", NEW, "new-birth", True, True, True)
    assert not journal.reconcile(FIRST, replace(proof, **change))
    assert journal.read() == Receipt(1, "intent", FIRST)
    assert journal.reconcile(FIRST, proof)
    assert journal.read() == Receipt(1, "committed", FIRST)


def test_recovered_old_generation_records_rollback(journal):
    assert journal.record(FIRST, "intent")
    proof = RecoveryProof(1, "mesh", OLD, "restored-birth", True, True, True)
    assert journal.reconcile(FIRST, proof)
    assert journal.read() == Receipt(1, "rolled_back", FIRST)


def test_crashed_writer_leaves_pending_and_blocks_new_intent(journal):
    script = ("import os,sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
              "from service_rollout_journal import Journal,Intent; "
              "j=Journal(Path(sys.argv[2]),'mesh'); "
              "assert j.record(Intent('mesh',1,'a'*40,'old-birth','b'*40),'intent'); os._exit(17)")
    child = subprocess.run([sys.executable, "-c", script,
                            str(Path(__file__).resolve().parents[1] / "src"), str(journal.path)],
                           timeout=10, check=False)
    assert child.returncode == 17
    assert journal.read() == Receipt(1, "intent", FIRST)
    assert not journal.record(replace(FIRST, serial=2), "intent")
    assert journal.reconcile(FIRST, RecoveryProof(1, "mesh", OLD, "old-birth", True, True, True))
    assert journal.record(replace(FIRST, serial=2), "intent")


def test_intent_waits_out_a_slow_competing_writer(journal):
    """A durable commit can hold the write lock well past a UI budget (#9094)."""
    holder = sqlite3.connect(journal.path, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    release = threading.Timer(0.6, holder.execute, ("ROLLBACK",))
    release.start()
    try:
        assert journal.record(FIRST, "intent")
    finally:
        release.join(5)
        holder.close()


def test_competing_connections_can_consume_serial_only_once(journal):
    script = ("import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
              "from service_rollout_journal import Journal,Intent; "
              "j=Journal(Path(sys.argv[2]),'mesh'); "
              "print(int(j.record(Intent('mesh',1,'a'*40,'old-birth','b'*40),'intent')))")
    argv = [sys.executable, "-c", script, str(Path(__file__).resolve().parents[1] / "src"), str(journal.path)]
    children = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    try:
        answers = [child.communicate(timeout=10) for child in children]
        assert [child.returncode for child in children] == [0, 0], answers
        assert sorted(out.strip() for out, _ in answers) == ["0", "1"]
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


@pytest.mark.skipif(os.name == "nt", reason="POSIX private storage permissions")
def test_linked_or_public_journal_refuses_writes(journal):
    alias = journal.path.with_name("alias.sqlite")
    alias.symlink_to(journal.path)
    with pytest.raises(OSError, match="unsafe"):
        Journal(alias, "mesh").record(FIRST, "intent")
    journal.path.chmod(0o644)
    with pytest.raises(PermissionError):
        journal.record(FIRST, "intent")


def test_crash_during_uncommitted_terminal_write_preserves_intent(journal):
    assert journal.record(FIRST, "intent")
    script = ("import os,sqlite3,sys; db=sqlite3.connect(sys.argv[1]); "
              "db.execute('BEGIN IMMEDIATE'); "
              "db.execute(\"UPDATE rollout SET phase='committed'\"); os._exit(19)")
    child = subprocess.run([sys.executable, "-c", script, str(journal.path)], timeout=10, check=False)
    assert child.returncode == 19
    assert journal.read() == Receipt(1, "intent", FIRST)
    assert journal.record(FIRST, "cancelled")
    assert not journal.record(FIRST, "intent")
    assert journal.record(replace(FIRST, serial=2), "intent")


def test_malformed_operation_and_phase_cannot_create_intent(journal):
    for bad in (replace(FIRST, serial=True), replace(FIRST, serial=0),
                replace(FIRST, service="portal"), replace(FIRST, previous_sha=NEW),
                replace(FIRST, previous_instance="")):
        assert not journal.record(bad, "intent")
    for phase in (None, [], "idle", "committed"):
        assert not journal.record(FIRST, phase)
    assert journal.read() == Receipt(0, "idle", None)


@pytest.mark.parametrize("phase", ["intent", "committed"])
@pytest.mark.parametrize("trigger", [
    "BEFORE UPDATE ON rollout BEGIN SELECT RAISE(IGNORE); END",
    "AFTER UPDATE ON rollout BEGIN UPDATE rollout SET previous_instance='wrong-birth'; END",
    "AFTER UPDATE ON rollout BEGIN DELETE FROM rollout; END",
])
def test_unconfirmed_write_rolls_back_and_never_claims_receipt(journal, phase, trigger):
    if phase == "committed":
        assert journal.record(FIRST, "intent")
    previous = journal.read()
    # A schema anomaly may allow UPDATE to succeed without the expected row.
    # Exercise the real SQLite transaction, not a mocked cursor.
    with closing(sqlite3.connect(journal.path)) as db, db:
        db.execute("CREATE TRIGGER unexpected_receipt " + trigger)
    with pytest.raises(RuntimeError, match="rollout"):
        journal.record(FIRST, phase)
    assert journal.read() == previous
    with closing(sqlite3.connect(journal.path)) as db, db:
        db.execute("DROP TRIGGER unexpected_receipt")
    assert journal.record(FIRST, phase)
    assert journal.read() == Receipt(1, phase, FIRST)
