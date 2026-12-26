"""Atomic single-reference activation survives a crash at every transition (#581)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import managed_activation as ma
import managed_generations as mg

pytestmark = pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"), reason="No race-safe staging primitive")

A, B, C = "a" * 40, "b" * 40, "c" * 40


class Crash(BaseException):
    """Simulated power loss: nothing after the raise point runs."""


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


def stage(root: Path, commit: str, tmp_path: Path) -> None:
    source = tmp_path / f"src-{commit[:2]}"
    source.mkdir(exist_ok=True)
    data = f"print('{commit[:4]}')\n".encode()
    (source / "main.py").write_bytes(data)
    mg.stage_local_snapshot(root, source, commit, {
        "main.py": {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}})


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted((root / "releases").rglob("*")):
        digest.update(path.relative_to(root).as_posix().encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


@pytest.fixture
def root(tmp_path):
    install = tmp_path / "install"
    install.mkdir(mode=0o700)
    for commit in (A, B, C):
        stage(install, commit, tmp_path)
    return install


def ok(_path):
    return True


def settle_into_a(root, clock):
    txn = ma.activate(root, A, probe=ok, clock=clock)
    ma.acknowledge(root, txn, A, clock=clock)
    return ma.read_active(root)


def test_release_manifest_can_exceed_activation_state_limit(root, monkeypatch):
    manifest = root / "releases" / A / "stage-manifest.json"
    content = manifest.read_bytes() + b" " * ma.MAX_JSON
    manifest.write_bytes(content)
    monkeypatch.setattr(mg, "MAX_MANIFEST_BYTES", len(content))
    ma.verify_release(root, A)
    with pytest.raises(ma.ActivationError, match="stage-manifest.json is corrupt"):
        monkeypatch.setattr(mg, "MAX_MANIFEST_BYTES", len(content) - 1)
        ma.verify_release(root, A)


def test_first_activation_then_upgrade_keeps_previous_and_every_release(root):
    clock, before = Clock(), tree_digest(root)
    settle_into_a(root, clock)
    assert ma.read_active(root) == {"current": A, "previous": None, "seq": 1, "runtime": None}
    txn = ma.activate(root, B, probe=ok, clock=clock)
    assert ma.read_active(root)["current"] == B  # switched, awaiting acknowledgement
    assert ma.acknowledge(root, txn, B, clock=clock) == "acked"
    assert ma.read_active(root) == {"current": B, "previous": A, "seq": 2, "runtime": None}
    assert tree_digest(root) == before  # live module trees never touched
    assert not (root / ma.LEASE).exists()
    if os.name != "nt":
        for name in (ma.ACTIVE, ma.JOURNAL):
            assert (root / name).stat().st_mode & 0o777 == 0o600


def test_idle_switch_waits_for_exact_new_primary_ack_even_after_lease_expiry(root):
    clock = Clock()
    settle_into_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    assert ma.defer_for_launch(root, txn, B) == "awaiting_launch"
    assert not (root / ma.LEASE).exists()
    clock.now += 10_000
    assert ma.recover(root, clock=clock) == "awaiting_launch"
    assert ma.read_active(root)["current"] == B
    with pytest.raises(ma.ActivationError, match="awaiting its primary"):
        ma.adopt_for_launch(root, txn, A, clock=clock)
    ma.adopt_for_launch(root, txn, B, clock=clock)
    assert ma.acknowledge(root, txn, B, clock=clock) == "acked"
    assert ma.read_active(root)["previous"] == A


def test_crash_at_every_activation_step_recovers_to_the_old_generation(root, tmp_path):
    clock = Clock()
    settle_into_a(root, clock)
    steps = []
    txn = ma.activate(root, B, probe=ok, clock=clock, hook=steps.append)
    ma.rollback(root, txn)
    assert len(steps) >= 8
    checked = 0
    for index in range(len(steps)):
        clock.now += 10_000
        ma.recover(root, clock=clock)  # settle anything left from the last run
        count = [0]

        def crash_here(_name, index=index, count=count):
            if count[0] == index:
                raise Crash(_name)
            count[0] += 1

        before = tree_digest(root)
        with pytest.raises(Crash):
            ma.activate(root, B, probe=ok, clock=clock, hook=crash_here)
        # Whatever the instant of the crash, the reference is old-or-new, whole.
        assert ma.read_active(root)["current"] in (A, B)
        journal = ma._load_journal(root)
        open_txn = journal is not None and journal["state"] not in ma.TERMINAL
        if open_txn:  # its lease is live: nobody may settle it from under the owner
            assert ma.recover(root, clock=clock) == "busy"
        clock.now += 10_000  # owner is gone and its lease expired
        outcome = ma.recover(root, clock=clock)
        assert outcome in ("aborted", "rolled_back", "idle") if open_txn else outcome == journal["state"]
        assert ma.read_active(root)["current"] == A, f"step {index}: never acknowledged"
        assert ma.recover(root, clock=clock) == outcome  # idempotent replay
        assert tree_digest(root) == before and not list(root.glob(".*.tmp"))
        checked += 1
    assert checked == len(steps)
    # After all that, a clean activation still works.
    clock.now += 10_000
    ma.recover(root, clock=clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    assert ma.acknowledge(root, txn, B, clock=clock) == "acked"


def test_crash_at_every_acknowledge_step_is_consistent_with_the_journal(root):
    clock = Clock()
    settle_into_a(root, clock)
    steps = []
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.acknowledge(root, txn, B, clock=clock, hook=steps.append)
    assert steps
    for index in range(len(steps)):
        clock.now += 10_000
        ma.recover(root, clock=clock)
        target, other = (B, A) if ma.read_active(root)["current"] == A else (A, B)
        txn = ma.activate(root, target, probe=ok, clock=clock)
        count = [0]

        def crash_here(_name, index=index, count=count):
            if count[0] == index:
                raise Crash(_name)
            count[0] += 1

        with pytest.raises(Crash):
            ma.acknowledge(root, txn, target, clock=clock, hook=crash_here)
        clock.now += 10_000
        outcome = ma.recover(root, clock=clock)
        current = ma.read_active(root)["current"]
        assert (outcome, current) in {("acked", target), ("rolled_back", other)}
        assert ma.recover(root, clock=clock) == outcome


@pytest.mark.parametrize("failure", ["probe_false", "probe_raises", "dirty", "extra", "missing", "linked"])
def test_unhealthy_or_modified_generation_is_never_switched(root, failure):
    clock = Clock()
    settle_into_a(root, clock)
    release = root / "releases" / B
    probe = ok
    if failure == "probe_false":
        probe = lambda _p: False  # noqa: E731
    elif failure == "probe_raises":
        def probe(_p):
            raise RuntimeError("gtk import failed")
    elif failure == "dirty":
        os.chmod(release, 0o700)
        os.chmod(release / "main.py", 0o600)
        (release / "main.py").write_text("tampered\n")
    elif failure == "extra":
        (release / "evil.py").write_text("x")
    elif failure == "missing":
        (release / "main.py").unlink()
    else:
        (release / "link.py").symlink_to("/etc/passwd")
    with pytest.raises(ma.ActivationError):
        ma.activate(root, B, probe=probe, clock=clock)
    assert ma.read_active(root) == {"current": A, "previous": None, "seq": 1, "runtime": None}
    assert not (root / ma.LEASE).exists()
    assert ma.recover(root, clock=clock) == "aborted"


def test_unstaged_and_invalid_commits_are_refused(root):
    for commit in ("d" * 40, "../x", "A" * 40, None):
        with pytest.raises(ma.ActivationError):
            ma.activate(root, commit, probe=ok)
    assert ma.read_active(root)["current"] is None


def test_wrong_commit_ack_and_late_ack_roll_back(root):
    clock = Clock()
    settle_into_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    with pytest.raises(ma.ActivationError, match="wrong generation"):
        ma.acknowledge(root, txn, C, clock=clock)  # same-version/new-SHA impostor
    assert ma.read_active(root) == {"current": A, "previous": None, "seq": 3, "runtime": None}
    txn = ma.activate(root, B, probe=ok, clock=clock, ack_seconds=60)
    clock.now += 61
    with pytest.raises(ma.ActivationError, match="expired"):
        ma.acknowledge(root, txn, B, clock=clock)
    assert ma.read_active(root)["current"] == A
    with pytest.raises(ma.ActivationError):
        ma.acknowledge(root, "feedfacefeedface", A, clock=clock)  # no such txn
    with pytest.raises(ma.ActivationError):
        ma.acknowledge(root, txn, B, clock=clock)  # already settled


def test_explicit_rollback_restores_previous_and_is_not_repeatable(root):
    clock = Clock()
    settle_into_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    assert ma.rollback(root, txn) == "rolled_back"
    assert ma.read_active(root)["current"] == A
    with pytest.raises(ma.ActivationError):
        ma.rollback(root, txn)
    # first-ever activation rolls back to "no managed generation" (flat install)
    flat = ma.activate(root, C, probe=ok, clock=clock)
    ma.rollback(root, flat)
    assert (root / "releases" / A).is_dir() and (root / "releases" / C).is_dir()


def test_live_lease_blocks_second_activator_but_expiry_allows_takeover(root):
    clock = Clock()
    txn = ma.activate(root, A, probe=ok, clock=clock, ack_seconds=60)
    with pytest.raises(ma.ActivationError, match="lease"):
        ma.activate(root, B, probe=ok, clock=clock)
    assert ma.recover(root, clock=clock) == "busy"
    clock.now += 61  # owner vanished; pid reuse is irrelevant, only expiry counts
    txn2 = ma.activate(root, B, probe=ok, clock=clock)
    assert txn2 != txn
    assert ma.read_active(root)["current"] == B  # A was never acknowledged: rolled back first
    assert ma.read_active(root)["previous"] is None
    assert ma.acknowledge(root, txn2, B, clock=clock) == "acked"


@pytest.mark.skipif(os.name == "nt", reason="POSIX lock")
def test_two_takers_of_an_expired_lease_never_both_win(root, monkeypatch):
    """#5570: taker A judges the lease expired, then taker B completes a takeover before A
    acts. A must not rename B's fresh live lease away and install its own."""
    hook = lambda _point: None  # noqa: E731
    ma._take_lease(root, "dead", 0.0, 10.0, hook)           # expired at now=100
    outcome, real, injected, rivals = {}, ma._lease_live, [], []

    def take(name):
        try:
            ma._take_lease(root, name, 100.0, 60.0, hook)
            outcome[name] = "won"
        except ma.ActivationError:
            outcome[name] = "refused"

    def interleaved(path, now):
        verdict = real(path, now)
        if not injected and threading.current_thread() is threading.main_thread():
            injected.append(1)
            rival = threading.Thread(target=take, args=("rival",))
            rivals.append(rival)
            rival.start()
            rival.join(0.5)          # unfixed: the rival finishes its whole takeover here
        return verdict

    monkeypatch.setattr(ma, "_lease_live", interleaved)
    take("first")
    for rival in rivals:
        rival.join(5)
        assert not rival.is_alive(), "rival lease taker did not finish"
    assert sorted(outcome.values()) == ["refused", "won"], outcome
    winner = [n for n, v in outcome.items() if v == "won"][0]
    assert json.loads((root / ma.LEASE).read_text())["txn"] == winner


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership model")
def test_lease_for_another_user_fails_closed(root):
    clock = Clock()
    ma.activate(root, A, probe=ok, clock=clock)
    path = root / ma.LEASE
    ma._atomic_write(path, {"txn": "x", "uid": os.getuid() + 1, "expires": clock.now + 999},
                     ma._noop)
    with pytest.raises(ma.ActivationError, match="another user"):
        ma.activate(root, B, probe=ok, clock=clock)
    with pytest.raises(ma.ActivationError, match="another user"):
        ma.recover(root, clock=clock)


@pytest.mark.parametrize("name", [ma.ACTIVE, ma.JOURNAL, ma.LEASE])
@pytest.mark.parametrize("junk", [b"", b"{", b"[]", b'{"current": "../x"}', b"\xff" * 10])
def test_corrupt_state_files_fail_closed_without_guessing(root, name, junk):
    clock = Clock()
    settle_into_a(root, clock)
    (root / name).write_bytes(junk)
    with pytest.raises(ma.ActivationError):
        ma.activate(root, B, probe=ok, clock=clock)
    assert (root / "releases" / A).is_dir()


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="Race-safe no-follow open is unavailable")
@pytest.mark.parametrize("name", [ma.ACTIVE, ma.JOURNAL, ma.LEASE])
def test_state_symlink_fails_closed_without_reading_external_file(root, tmp_path, name):
    secret = tmp_path / "external-state.json"
    secret.write_text('{"current": null, "txn": "foreign"}')
    (root / name).symlink_to(secret)

    with pytest.raises(ma.ActivationError):
        ma.read_active(root) if name == ma.ACTIVE else ma.recover(root)

    assert secret.read_text() == '{"current": null, "txn": "foreign"}'
    assert (root / "releases" / A).is_dir()


def test_disk_full_while_switching_leaves_reference_and_releases_intact(root, monkeypatch):
    clock = Clock()
    settle_into_a(root, clock)
    full = {"on": False}
    real = os.fsync

    def fsync(fd):
        if full["on"]:
            raise OSError(28, "No space left on device")
        return real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    before = tree_digest(root)

    def probe(_path):
        full["on"] = True  # the disk fills right after the health probe
        return True

    with pytest.raises(ma.ActivationError):
        ma.activate(root, B, probe=probe, clock=clock)
    full["on"] = False
    assert ma.read_active(root) == {"current": A, "previous": None, "seq": 1, "runtime": None}
    clock.now += 10_000
    assert ma.recover(root, clock=clock) in ("aborted", "rolled_back")
    assert tree_digest(root) == before and not list(root.glob(".*.tmp"))


def test_concurrent_activators_exactly_one_wins(root):
    clock = Clock()
    results, gate = [], threading.Barrier(6)

    def worker(commit):
        gate.wait()
        try:
            results.append(("ok", ma.activate(root, commit, probe=ok, clock=clock)))
        except ma.ActivationError as exc:
            results.append(("refused", str(exc)))

    threads = [threading.Thread(target=worker, args=(c,)) for c in (A, B, C, A, B, C)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for kind, _ in results if kind == "ok") == 1
    winner = ma.read_active(root)
    assert winner["current"] in (A, B, C) and winner["seq"] == 1


def test_staged_notice_only_when_current_differs_from_running(root):
    clock = Clock()
    assert ma.staged_notice(root, A) is None
    txn = ma.activate(root, A, probe=ok, clock=clock)
    ma.acknowledge(root, txn, A, clock=clock)
    assert ma.staged_notice(root, A) is None
    txn = ma.activate(root, B, probe=ok, clock=clock)
    ma.acknowledge(root, txn, B, clock=clock)
    assert "not yet running" in ma.staged_notice(root, A)
    assert ma.staged_notice(root, B) is None


@pytest.mark.parametrize("filename", ["main.py", "stage-manifest.json"])
def test_release_with_hardlinked_file_is_rejected_before_switch(root, tmp_path, filename):
    clock = Clock()
    settle_into_a(root, clock)
    target = root / "releases" / B / filename
    # The bytes still match. A second writable name makes the release mutable.
    os.link(target, tmp_path / "external-alias")
    with pytest.raises(ma.ActivationError, match="link|ordinary private file"):
        ma.activate(root, B, probe=ok, clock=clock)
    assert ma.read_active(root)["current"] == A


@pytest.mark.parametrize("metadata", [
    None, {"size": True, "sha256": "a" * 64},
    {"size": -1, "sha256": "a" * 64},
    {"size": mg.MAX_FILE_BYTES + 1, "sha256": "a" * 64},
    {"size": 1, "sha256": "not-a-hash"},
])
def test_release_reuses_staging_manifest_schema(root, metadata):
    manifest = root / "releases" / B / "stage-manifest.json"
    manifest.write_text(json.dumps({"commit": B, "files": {"main.py": metadata}}))
    with pytest.raises(ma.ActivationError, match="invalid file metadata"):
        ma.verify_release(root, B)


def test_release_rejects_file_larger_than_declared_without_reading_body(root, monkeypatch):
    target = root / "releases" / B / "main.py"
    with target.open("ab") as handle:
        handle.write(b"unexpected append")
    real = ma.hashlib.sha256

    def no_payload_hash(*args, **kwargs):
        digest = real(*args, **kwargs)
        class NoUpdate:
            def update(self, _block):
                pytest.fail("file larger than manifest must be refused before hashing")
            def hexdigest(self):
                return digest.hexdigest()
        return NoUpdate()

    monkeypatch.setattr(ma.hashlib, "sha256", no_payload_hash)
    with pytest.raises(ma.ActivationError, match="failed verification"):
        ma.verify_release(root, B)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO fixture")
def test_interpreter_bytecode_cache_never_dirties_a_generation(root):
    """#1815: running a managed generation writes ``__pycache__`` back into it.
    That derived cache must not fail verification and disable the update path."""
    for name in ("__pycache__/main.cpython-313.pyc", "pkg/__pycache__/mod.cpython-313.pyc"):
        target = root / "releases" / A / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"cache")
    ma.verify_release(root, A)                       # still verifies clean
    ma.activate(root, A, probe=ok, clock=Clock())    # and can still be activated


@pytest.mark.parametrize("name", ["extra.py", "setup/leftover.pyc", "notes/readme.txt"])
def test_unexpected_source_files_still_fail_verification(root, name):
    """The cache exemption is narrow: any other stray file is still dirty source."""
    target = root / "releases" / B / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"stray")
    with pytest.raises(ma.ActivationError, match="missing or unexpected files"):
        ma.verify_release(root, B)


def test_fifo_manifest_and_state_files_fail_without_blocking(root):
    manifest = root / "releases" / B / "stage-manifest.json"
    manifest.unlink()
    os.mkfifo(manifest)
    with pytest.raises(ma.ActivationError, match="ordinary private file"):
        ma.verify_release(root, B)
    active = root / ma.ACTIVE
    os.mkfifo(active)
    with pytest.raises(ma.ActivationError, match="ordinary private file"):
        ma.read_active(root)


def test_release_directory_cannot_be_redirected_via_symlink(root, tmp_path):
    releases = root / "releases"
    moved = tmp_path / "outside-releases"
    releases.rename(moved)
    releases.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ma.ActivationError, match="ordinary release directory"):
        ma.verify_release(root, B)

@pytest.mark.parametrize("expires", [float("nan"), float("inf"), -float("inf"), True])
def test_nonfinite_lease_cannot_authorise_recovery(root, expires):
    clock = Clock()
    txn = ma.activate(root, A, probe=ok, clock=clock)
    lease = ma._read(root / ma.LEASE)
    lease["expires"] = expires
    ma._atomic_write(root / ma.LEASE, lease, ma._noop)
    before = ma.read_active(root)
    with pytest.raises(ma.ActivationError, match="lease is corrupt"):
        ma.recover(root, clock=clock)
    with pytest.raises(ma.ActivationError, match="lease is corrupt"):
        ma.acknowledge(root, txn, A, clock=clock)
    assert ma.read_active(root) == before


def test_acknowledgement_cannot_borrow_another_transactions_lease(root):
    clock = Clock()
    txn = ma.activate(root, A, probe=ok, clock=clock)
    lease = ma._read(root / ma.LEASE)
    lease["txn"] = "differenttransaction"
    ma._atomic_write(root / ma.LEASE, lease, ma._noop)
    before = ma.read_active(root)
    with pytest.raises(ma.ActivationError, match="does not own"):
        ma.acknowledge(root, txn, A, clock=clock)
    assert ma.read_active(root) == before
    assert ma._read(root / ma.LEASE) == lease
    assert ma._read(root / ma.JOURNAL)["state"] == "switched"


@pytest.mark.parametrize("duration", [0, -1, float("nan"), float("inf"), True])
def test_invalid_lease_duration_refused_before_state_mutation(root, duration):
    with pytest.raises(ma.ActivationError, match="duration"):
        ma.activate(root, A, probe=ok, clock=Clock(), ack_seconds=duration)
    assert not (root / ma.LEASE).exists()
    assert not (root / ma.JOURNAL).exists()
    assert ma.read_active(root)["current"] is None


@pytest.mark.parametrize("name", [ma.ACTIVE, ma.JOURNAL, ma.LEASE])
def test_deeply_nested_state_is_reported_as_activation_error(root, name):
    clock = Clock()
    settle_into_a(root, clock)
    state = root / name
    state.write_text('{"nested":' + "[" * 10000 + "]" * 10000 + "}")
    with pytest.raises(ma.ActivationError, match="corrupt"):
        ma.activate(root, B, probe=ok, clock=clock)
    assert (root / "releases" / A / "main.py").is_file()


@pytest.mark.parametrize("state", [[], {}, None, 123])
def test_non_string_journal_state_is_refused_without_mutation(root, state):
    clock = Clock()
    settle_into_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    journal = ma._read(root / ma.JOURNAL)
    journal["state"] = state
    ma._atomic_write(root / ma.JOURNAL, journal, ma._noop)
    before = ma.read_active(root)
    with pytest.raises(ma.ActivationError, match="corrupt"):
        ma.recover(root, clock=clock)
    with pytest.raises(ma.ActivationError, match="corrupt"):
        ma.rollback(root, txn)
    assert ma.read_active(root) == before
    assert ma._read(root / ma.JOURNAL) == journal


def test_rollback_cannot_borrow_another_transactions_lease(root):
    clock = Clock()
    txn = ma.activate(root, A, probe=ok, clock=clock)
    lease = ma._read(root / ma.LEASE)
    lease["txn"] = "differenttransaction"
    ma._atomic_write(root / ma.LEASE, lease, ma._noop)
    before = ma.read_active(root)
    with pytest.raises(ma.ActivationError, match="does not own"):
        ma.rollback(root, txn)
    assert ma.read_active(root) == before
    assert ma._read(root / ma.LEASE) == lease
    assert ma._read(root / ma.JOURNAL)["state"] == "switched"


def runtime_file(root: Path) -> Path:
    """A fake install-owned interpreter, inside the installation root."""
    path = root / ".venv" / "bin" / "python"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"#!/bin/sh\nexit 0\n")
    return path


def test_runtime_reference_requires_an_install_owned_ordinary_file(root, tmp_path):
    runtime = runtime_file(root)
    reference = ma.runtime_reference(root, runtime)
    assert reference["python"] == str(runtime)
    assert len(reference["fingerprint"]) == 64
    assert ma.runtime_reference(root, runtime) == reference  # stable without changes
    outside = tmp_path / "python"
    outside.write_bytes(b"x")
    with pytest.raises(ma.ActivationError, match="inside the installation"):
        ma.runtime_reference(root, outside)
    with pytest.raises(ma.ActivationError, match="absolute"):
        ma.runtime_reference(root, Path(".venv/bin/python"))
    with pytest.raises(ma.ActivationError, match="inspect"):
        ma.runtime_reference(root, root / ".venv" / "missing")
    with pytest.raises(ma.ActivationError, match="ordinary file"):
        ma.runtime_reference(root, root / ".venv")


def test_runtime_matches_rejects_a_moved_or_replaced_interpreter(root):
    runtime = runtime_file(root)
    reference = ma.runtime_reference(root, runtime)
    assert ma.runtime_matches(root, reference) is True
    runtime.write_bytes(b"#!/bin/sh\n# replaced\n")
    assert ma.runtime_matches(root, reference) is False
    assert ma.runtime_matches(root, {"python": reference["python"],
                                     "fingerprint": "0" * 64}) is False
    assert ma.runtime_matches(root, None) is False
    runtime.unlink()
    assert ma.runtime_matches(root, reference) is False


def test_activation_records_and_rollback_restores_the_runtime_reference(root):
    clock = Clock()
    runtime = runtime_file(root)
    before = ma.runtime_reference(root, runtime)
    txn = ma.activate(root, A, probe=ok, runtime=runtime, clock=clock)
    assert ma.read_active(root)["runtime"] == before
    ma.acknowledge(root, txn, A, clock=clock)
    runtime.write_bytes(b"#!/bin/sh\n# repaired\n")  # a different verified runtime
    repaired = ma.runtime_reference(root, runtime)
    txn = ma.activate(root, B, probe=ok, runtime=runtime, clock=clock)
    assert ma.read_active(root)["runtime"] == repaired
    assert ma.rollback(root, txn) == "rolled_back"
    assert ma.read_active(root) == {"current": A, "previous": None, "seq": 3,
                                    "runtime": before}


def test_reactivating_the_current_commit_requires_a_new_runtime(root):
    clock = Clock()
    runtime = runtime_file(root)
    txn = ma.activate(root, A, probe=ok, runtime=runtime, clock=clock)
    ma.acknowledge(root, txn, A, clock=clock)
    with pytest.raises(ma.ActivationError, match="already current"):
        ma.activate(root, A, probe=ok, runtime=runtime, clock=clock)
    runtime.write_bytes(b"#!/bin/sh\n# repaired\n")
    txn = ma.activate(root, A, probe=ok, runtime=runtime, clock=clock)
    assert ma.read_active(root)["runtime"] == ma.runtime_reference(root, runtime)
    assert ma.acknowledge(root, txn, A, clock=clock) == "acked"


def test_malformed_runtime_reference_fails_closed(root):
    (root / ma.ACTIVE).write_text(json.dumps(
        {"current": A, "previous": None, "seq": 1, "runtime": {"python": 5}}))
    with pytest.raises(ma.ActivationError, match="runtime reference"):
        ma.read_active(root)
    (root / ma.ACTIVE).write_text(json.dumps(
        {"current": A, "previous": None, "seq": 1,
         "runtime": {"python": "/usr/bin/python3", "fingerprint": "nope"}}))
    with pytest.raises(ma.ActivationError, match="runtime reference"):
        ma.read_active(root)


def test_pending_transaction_exposes_only_open_work(root):
    clock = Clock()
    assert ma.pending_transaction(root) is None
    txn = ma.activate(root, A, probe=ok, clock=clock)
    pending = ma.pending_transaction(root)
    assert pending is not None and pending["txn"] == txn
    assert pending["state"] == "switched" and pending["to"] == A
    ma.acknowledge(root, txn, A, clock=clock)
    assert ma.pending_transaction(root) is None
    (root / ma.JOURNAL).write_text("{")
    with pytest.raises(ma.ActivationError):
        ma.pending_transaction(root)


def _equivalent_fixture(tmp_path, *, changed_code=False):
    install = tmp_path / "equivalent-install"
    install.mkdir(mode=0o700)
    runtime = install / "python"
    runtime.write_bytes(b"test interpreter")
    for commit, patch in ((A, 1), (B, 2)):
        source = tmp_path / f"equivalent-{patch}"
        source.mkdir()
        files = {
            "src/version.py": f"MAJOR = 2\nMINOR = 6\nPATCH = {patch}\n".encode(),
            "src/app.py": b"print('different')" if patch == 2 and changed_code else b"print('same')",
            "docs/readme.md": str(patch).encode(),
        }
        for name, payload in files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        mg.stage_local_snapshot(install, source, commit, {
            name: {"size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
            for name, payload in files.items()})
    clock = Clock()
    txn = ma.activate(install, A, probe=ok, runtime=runtime, clock=clock)
    ma.acknowledge(install, txn, A, clock=clock)
    return install, runtime, clock


def test_equivalent_activation_settles_without_new_primary(tmp_path):
    install, runtime, clock = _equivalent_fixture(tmp_path)
    before = tree_digest(install)
    ma.activate(install, B, probe=ok, runtime=runtime, equivalent_to=A, clock=clock)
    assert ma.read_active(install)["current"] == B
    assert ma.read_active(install)["previous"] == A
    assert ma.activation_outcome(install) == ("settled", B)
    assert ma.pending_transaction(install) is None
    assert ma.recover(install, clock=clock) == "settled"
    assert tree_digest(install) == before


@pytest.mark.parametrize("failure", ["changed_code", "wrong_baseline", "runtime_changed", "probe_mutation"])
def test_equivalent_activation_refuses_unsafe_candidate(tmp_path, failure):
    install, runtime, clock = _equivalent_fixture(tmp_path, changed_code=failure == "changed_code")
    before = ma.read_active(install)
    if failure == "runtime_changed":
        runtime.write_bytes(b"changed interpreter")
    def probe(path):
        if failure == "probe_mutation":
            (path / "src" / "app.py").write_bytes(b"tampered")
        return True
    with pytest.raises(ma.ActivationError):
        ma.activate(install, B, probe=probe, runtime=runtime,
                    equivalent_to=C if failure == "wrong_baseline" else A, clock=clock)
    assert ma.read_active(install) == before
    assert ma.pending_transaction(install) is None


@pytest.mark.parametrize("step", ["after_switch", "state:settled"])
def test_equivalent_activation_crash_recovery(tmp_path, step):
    install, runtime, clock = _equivalent_fixture(tmp_path)
    def hook(name):
        if name == step:
            raise Crash(name)
    with pytest.raises(Crash):
        ma.activate(install, B, probe=ok, runtime=runtime, equivalent_to=A,
                    clock=clock, hook=hook)
    clock.now += 10_000
    expected = ("settled", B) if step == "state:settled" else ("rolled_back", A)
    assert (ma.recover(install, clock=clock), ma.read_active(install)["current"]) == expected


def test_equivalent_activation_expired_lease_never_switches(tmp_path):
    install, runtime, clock = _equivalent_fixture(tmp_path)
    before = ma.read_active(install)
    def probe(_path):
        clock.now += 100
        return True
    with pytest.raises(ma.ActivationError, match="lease expired"):
        ma.activate(install, B, probe=probe, runtime=runtime, equivalent_to=A,
                    clock=clock, ack_seconds=60)
    assert ma.read_active(install) == before
    assert ma.pending_transaction(install) is None


# ---- #5660: a launch during a switch or rollback sees one verified generation, never waits ---

def _launch_view(root):
    """What a launch does on this path: pass the install-idle check (the updater's lock never
    delays it, #5569), then resolve the active generation and verify it."""
    import install_location
    install_location.wait_install_idle(root, allow_update=True, timeout=0.5)
    active = ma.read_active(root)
    ma.verify_release(root, active["current"])
    return active["current"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock model")
def test_launch_during_switch_and_rollback_sees_one_verified_generation(root):
    import install_location
    clock, seen = Clock(), []

    def launch_at(point):
        result = {}
        thread = threading.Thread(target=lambda: result.setdefault("commit", _launch_view(root)))
        thread.start()
        thread.join(5)
        assert not thread.is_alive(), f"launch hung at {point}"
        seen.append((point, result["commit"]))

    settle_into_a(root, clock)
    with install_location.update_lock(root):                     # the updater holds its lock throughout
        txn = ma.activate(root, B, probe=ok, clock=clock, hook=launch_at)
        launch_at("switched")
        ma.rollback(root, txn, hook=launch_at)
        launch_at("rolled_back")
    commits = [commit for _point, commit in seen]
    assert set(commits) <= {A, B}, seen                          # never a partial or third generation
    assert commits[0] == A and (("after_switch", B) in seen or ("switched", B) in seen), seen
    assert dict(seen)["rolled_back"] == A
    assert any(point.startswith("active.json") for point, _c in seen)   # read while active.json was being replaced


# ---- guard: failed probes and failed cleanups never leave a half-activated generation ----

@pytest.mark.parametrize("verdict", [1, "ok", [True], None, False])
def test_only_an_exact_true_probe_verdict_activates(root, verdict):
    clock = Clock()
    before = settle_into_a(root, clock)
    with pytest.raises(ma.ActivationError, match="Health probe rejected"):
        ma.activate(root, B, probe=lambda _path: verdict, clock=clock)
    assert ma.read_active(root) == before
    assert ma.pending_transaction(root) is None
    assert ma.activation_outcome(root)[0] == "aborted"


def test_a_failing_cleanup_never_hides_the_probe_rejection(root):
    clock = Clock()
    before = settle_into_a(root, clock)

    def hook(step):
        if step == "state:aborted":
            raise RuntimeError("disk full while recording the abort")

    with pytest.raises(ma.ActivationError, match="Health probe rejected"):
        ma.activate(root, B, probe=lambda _path: False, clock=clock, hook=hook)
    assert ma.read_active(root) == before          # never switched; recovery settles the journal
    clock.now += 10_000
    assert ma.recover(root, clock=clock) in {"aborted", "rolled_back"}
    assert ma.read_active(root) == before


def test_rollback_leaves_a_reference_that_already_moved_on_alone(root):
    clock = Clock()
    settle_into_a(root, clock)
    ma.acknowledge(root, ma.activate(root, C, probe=ok, clock=clock), C, clock=clock)
    current = ma.read_active(root)
    stale = {"txn": "stale", "to": B, "from": A, "prev_before": None,
             "runtime_before": None, "state": "switched"}
    assert ma._rollback(root, stale, ma._noop) == "rolled_back"
    assert ma.read_active(root) == current          # only the transaction's own switch is undone
    assert current["current"] == C


def test_equivalent_activation_never_undoes_a_lease_another_owner_took(tmp_path):
    install, runtime, clock = _equivalent_fixture(tmp_path)

    def probe(_path):
        ma._atomic_write(install / ma.LEASE, {"txn": "otherowner", "uid": os.getuid(),
                                              "expires": clock.now + 60}, ma._noop)
        return True

    before = ma.read_active(install)
    with pytest.raises(ma.ActivationError):
        ma.activate(install, B, probe=probe, runtime=runtime, equivalent_to=A, clock=clock)
    assert ma.read_active(install) == before
    pending = ma.pending_transaction(install)
    assert pending is not None and pending["state"] == "probed"   # left for its real owner
    assert ma._validated_lease(install)["txn"] == "otherowner"


def test_acknowledgement_at_the_exact_lease_expiry_rolls_back(root):
    clock = Clock()
    before = settle_into_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock, ack_seconds=60)
    clock.now += 60                                   # the lease expires at exactly this instant
    with pytest.raises(ma.ActivationError, match="lease expired"):
        ma.acknowledge(root, txn, B, clock=clock)
    assert ma.read_active(root)["current"] == before["current"]
    assert ma.activation_outcome(root)[0] == "rolled_back"


def test_acknowledgement_is_refused_when_the_reference_is_no_longer_the_switched_generation(root):
    clock = Clock()
    settle_into_a(root, clock)
    txn = ma.activate(root, B, probe=ok, clock=clock)
    active = ma.read_active(root)
    ma._atomic_write(root / ma.ACTIVE, {**active, "current": C, "seq": active["seq"] + 1}, ma._noop)
    with pytest.raises(ma.ActivationError, match="wrong generation"):
        ma.acknowledge(root, txn, B, clock=clock)
    assert ma.activation_outcome(root)[0] != "acked"


def _switched_to_b(root):
    clock = Clock()
    settle_into_a(root, clock)
    return clock, ma.activate(root, B, probe=ok, clock=clock)


def _point_reference_at(root, commit):
    active = ma.read_active(root)
    ma._atomic_write(root / ma.ACTIVE, {**active, "current": commit, "seq": active["seq"] + 1}, ma._noop)


def test_recovery_aborts_a_launch_wait_whose_reference_moved_away(root):
    clock, txn = _switched_to_b(root)
    assert ma.defer_for_launch(root, txn, B) == "awaiting_launch"
    assert ma.recover(root, clock=clock) == "awaiting_launch"       # still the switched generation
    _point_reference_at(root, A)
    assert ma.recover(root, clock=clock) == "aborted"
    assert ma.pending_transaction(root) is None


def test_superseding_a_deferred_switch_does_not_mark_it_rolled_back(root):
    clock, txn = _switched_to_b(root)
    ma.defer_for_launch(root, txn, B)
    states = []
    ma.activate(root, C, probe=ok, clock=clock,
                hook=lambda _n: states.append(ma.activation_outcome(root)))
    assert ("aborted", B) in states and ("rolled_back", B) not in states  # #9351
    assert ma.read_active(root)["previous"] == A


def test_deferring_for_launch_requires_the_switched_generation_to_still_be_current(root):
    _clock, txn = _switched_to_b(root)
    _point_reference_at(root, A)
    with pytest.raises(ma.ActivationError, match="No matching switched"):
        ma.defer_for_launch(root, txn, B)
    assert ma.pending_transaction(root)["state"] == "switched"


def test_deferring_for_launch_requires_this_transactions_own_lease(root):
    clock, txn = _switched_to_b(root)
    ma._atomic_write(root / ma.LEASE, {"txn": "otherowner", "uid": os.getuid(),
                                       "expires": clock.now + 60}, ma._noop)
    with pytest.raises(ma.ActivationError, match="no longer owns"):
        ma.defer_for_launch(root, txn, B)
    assert ma.pending_transaction(root)["state"] == "switched"


def test_adopting_a_launch_wait_requires_the_switched_generation_to_still_be_current(root):
    clock, txn = _switched_to_b(root)
    ma.defer_for_launch(root, txn, B)
    _point_reference_at(root, A)
    with pytest.raises(ma.ActivationError, match="No matching generation"):
        ma.adopt_for_launch(root, txn, B, clock=clock)
    assert not (root / ma.LEASE).exists()


def test_equivalent_activation_refuses_to_settle_someone_elses_open_transaction(tmp_path):
    install, runtime, clock = _equivalent_fixture(tmp_path)
    ma.activate(install, B, probe=ok, runtime=runtime, clock=clock)   # switched, never acknowledged
    clock.now += 10_000                                               # its lease has lapsed
    opened = ma.read_active(install)
    with pytest.raises(ma.ActivationError, match="open transaction"):
        ma.activate(install, B, probe=ok, runtime=runtime, equivalent_to=A, clock=clock)
    assert ma.read_active(install) == opened
    assert ma.pending_transaction(install)["state"] == "switched"


def test_equivalent_activation_refuses_when_the_installer_marker_shadows_the_generation(tmp_path):
    install, runtime, clock = _equivalent_fixture(tmp_path)
    before = ma.read_active(install)
    ma._atomic_write(install / ma.MARKER, {"active_seq": before["seq"] + 5}, ma._noop)
    assert ma.generation_shadowed(install) is True
    with pytest.raises(ma.ActivationError, match="baseline or runtime changed"):
        ma.activate(install, B, probe=ok, runtime=runtime, equivalent_to=A, clock=clock)
    assert ma.read_active(install) == before


def test_equivalent_activation_refuses_when_the_reference_changed_after_the_baseline_was_read(tmp_path):
    install, runtime, clock = _equivalent_fixture(tmp_path)

    def probe(_path):
        active = ma.read_active(install)
        ma._atomic_write(install / ma.ACTIVE, {**active, "seq": active["seq"] + 1}, ma._noop)
        return True

    with pytest.raises(ma.ActivationError, match="proof failed"):
        ma.activate(install, B, probe=probe, runtime=runtime, equivalent_to=A, clock=clock)
    assert ma.read_active(install)["current"] == A
    assert ma.activation_outcome(install)[0] != "settled"
