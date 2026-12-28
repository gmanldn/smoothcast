"""Crash-safe switch of ONE current-generation reference, with rollback (#581).

A staged, hash-verified ``releases/<commit>`` (see ``managed_generations``) is
made current by atomically replacing a single owner-only file, ``active.json``
(``{"current", "previous", "seq", "runtime"}``). Release directories are never
renamed, deleted or modified, so a running primary keeps its modules. Every step
is recorded in an fsynced ``journal.json`` guarded by a per-install, per-user
lease so ``recover`` can replay after a crash at ANY point and reach a coherent
state.

``runtime`` records the install-owned interpreter the generation was verified
against (see ``runtime_reference``), so the launch-time half refuses a moved or
replaced Python/GTK installation instead of silently using a different one.

This module starts and stops nothing: no process is signalled (PIDs are never
trusted), no GTK, network, pip or user-data access. The caller supplies the
GUI-free health ``probe`` and later reports the new primary's exact-commit
acknowledgement. Without one before the lease expires, recovery rolls back.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import stat
import time
from typing import Callable

import managed_generations as mg

ACTIVE, JOURNAL, LEASE = "active.json", "journal.json", "activation.lease"
MARKER = "install-marker.json"  # written by the installer (#3106)
TERMINAL = {"acked", "settled", "rolled_back", "aborted"}
MAX_JSON = 1 << 20
DEFAULT_ACK_SECONDS = 300.0
# Marks a lease taken under the boot service's lifetime locks (``install_location.boot_service_lock``).
SERVICE_OWNED = "boot_service"
# No lease this module writes outlives this; a lease expiring further ahead was stamped by a
# wrong (later corrected) clock and must not wedge activation and recovery.
MAX_LEASE_SECONDS = 3600.0


class ActivationError(RuntimeError):
    """Activation refused or rolled back; the previous generation still runs."""


def _noop(_step: str) -> None:
    """Crash-injection point; tests raise from here."""


def _atomic_write(path: Path, payload: dict, hook: Callable[[str], None]) -> None:
    data = json.dumps(payload, sort_keys=True).encode("utf-8")
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        hook(f"{path.name}:tmp_written")
        os.replace(tmp, path)
        hook(f"{path.name}:replaced")
        mg._sync_dir(path.parent)
    except OSError as exc:
        raise ActivationError(f"Cannot persist {path.name}: {exc.strerror or exc}") from exc
    finally:
        tmp.unlink(missing_ok=True)


def _read(path: Path, *, single_link: bool = False, max_bytes: int | None = None) -> dict | None:
    limit = MAX_JSON if max_bytes is None else max_bytes
    try:
        # A malicious/corrupt FIFO must not hang startup before fstat.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = (mg._open_source_file(path, single_link=single_link)
              if os.name == "nt" else os.open(path, flags))
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or (single_link and info.st_nlink != 1):
                raise ActivationError(f"{path.name} is not an ordinary private file")
            raw = handle.read(limit + 1)
    except FileNotFoundError:
        return None
    except (OSError, mg.StageError) as exc:
        raise ActivationError(f"Cannot read {path.name}: {exc}") from exc
    try:
        value = json.loads(raw) if len(raw) <= limit else None
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise ActivationError(f"{path.name} is corrupt; refusing to guess")
    return value


def _commit(value: object, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not mg._COMMIT.fullmatch(value):
        raise ActivationError("Invalid generation commit in activation state")
    return value


def _runtime_record(value: object) -> dict | None:
    """Strict shape check for a recorded runtime reference; never repairs."""
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"python", "fingerprint"}
            or not isinstance(value.get("python"), str) or not value["python"]
            or "\x00" in value["python"] or not os.path.isabs(value["python"])
            or not isinstance(value.get("fingerprint"), str)
            or not mg._HASH.fullmatch(value["fingerprint"])):
        raise ActivationError("Invalid runtime reference in activation state")
    return {"python": value["python"], "fingerprint": value["fingerprint"]}


def runtime_reference(root: Path, python: Path | str) -> dict:
    """Validate and fingerprint an install-owned runtime interpreter.

    Deliberate shared-runtime decision (#581): a staged generation runs on the
    installation's own runtime instead of a per-generation pip environment, so
    activation records exactly which interpreter was verified. The fingerprint
    covers the resolved target and its file identity; a later launch refuses a
    moved or replaced interpreter rather than silently using a different
    Python/GTK installation.
    """
    root = Path(root)
    root_abs = os.path.abspath(os.fspath(root))
    try:
        raw = os.fspath(python)
        if not os.path.isabs(raw):
            raise ActivationError("Runtime interpreter path must be absolute")
        inside = os.path.commonpath([os.path.abspath(raw), root_abs])
    except TypeError as exc:
        raise ActivationError("Runtime interpreter path is invalid") from exc
    except ValueError as exc:
        raise ActivationError("Runtime interpreter must live inside the installation") from exc
    if inside != root_abs:
        raise ActivationError("Runtime interpreter must live inside the installation")
    try:
        resolved = Path(raw).resolve(strict=True)
        info = resolved.stat()
    except OSError as exc:
        raise ActivationError(f"Cannot inspect runtime interpreter: {exc.strerror or exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ActivationError("Runtime interpreter is not an ordinary file")
    fingerprint = hashlib.sha256("\x00".join(
        (str(resolved), str(info.st_dev), str(info.st_ino),
         str(info.st_size), str(info.st_mtime_ns))).encode("utf-8")).hexdigest()
    return {"python": raw, "fingerprint": fingerprint}


def runtime_matches(root: Path, reference: object) -> bool:
    """True while the recorded interpreter is unchanged and still install-owned."""
    record = _runtime_record(reference)
    if record is None:
        return False
    try:
        return record == runtime_reference(root, record["python"])
    except ActivationError:
        return False


STATES = TERMINAL | {"planned", "probed", "switched", "awaiting_launch"}


def _load_journal(root: Path) -> dict | None:
    """Strictly validated journal; a malformed one is never interpreted."""
    data = _read(Path(root) / JOURNAL)
    if data is None:
        return None
    txn = data.get("txn")
    state = data.get("state")
    if (not isinstance(state, str) or state not in STATES or not isinstance(txn, str)
            or not txn.isalnum() or len(txn) > 64):
        raise ActivationError("journal.json is corrupt; refusing to guess")
    _commit(data.get("to"))
    _commit(data.get("from"), True)
    _commit(data.get("prev_before"), True)
    _runtime_record(data.get("runtime"))
    _runtime_record(data.get("runtime_before"))
    if "equivalent_to" in data:
        if (_commit(data["equivalent_to"]) != data.get("from")
                or data.get("runtime") is None or data.get("runtime") != data.get("runtime_before")):
            raise ActivationError("Equivalent activation journal is corrupt")
    elif state == "settled":
        raise ActivationError("Equivalent activation journal is missing its baseline")
    return data


def activation_outcome(root: Path) -> tuple[str | None, str | None]:
    """Return the validated last activation state and target for retry policy."""
    journal = _load_journal(Path(root))
    if journal is None:
        return None, None
    return journal["state"], journal["to"]


def read_active(root: Path) -> dict:
    """Return ``{"current","previous","seq","runtime"}``; flat installs are empty."""
    data = _read(Path(root) / ACTIVE)
    if data is None:
        return {"current": None, "previous": None, "seq": 0, "runtime": None}
    seq = data.get("seq")
    if type(seq) is not int or seq < 0:
        raise ActivationError("Invalid activation sequence")
    return {"current": _commit(data.get("current"), True),
            "previous": _commit(data.get("previous"), True), "seq": seq,
            "runtime": _runtime_record(data.get("runtime"))}


_BYTECODE_CACHE_DIR = "__pycache__"
_BYTECODE_SUFFIXES = (".pyc", ".pyo")


def _is_bytecode_cache(relative: str) -> bool:
    """Derived interpreter bytecode, never authoritative release content.

    Running a managed generation with Python writes ``__pycache__`` back into
    the release. Those files are regenerable, are absent from the plan and
    appear only *after* the build has run, so counting them as unexpected would
    make every used generation fail its own verification and disable its update
    path. A planned file is never treated as cache.
    """
    parts = relative.split("/")
    return _BYTECODE_CACHE_DIR in parts[:-1] and relative.endswith(_BYTECODE_SUFFIXES)


def _is_reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def verify_release(root: Path, commit: str) -> None:
    """Re-hash a staged generation; any dirty/missing/extra/linked source fails."""
    _commit(commit)
    root = Path(root)
    release = root / "releases" / commit
    if os.name != "nt" and not hasattr(os, "O_NOFOLLOW"):
        raise ActivationError("Secure release verification requires no-follow file handles")
    for directory in (root, release.parent, release):
        try:
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or _is_reparse(info):
                raise ActivationError("Generation is not staged in an ordinary release directory")
        except OSError as exc:
            raise ActivationError("Generation is not staged in an ordinary release directory") from exc
    meta = _read(release / "stage-manifest.json", single_link=True, max_bytes=mg.MAX_MANIFEST_BYTES)
    if meta is None or meta.get("commit") != commit:
        raise ActivationError("Generation manifest is missing or for another commit")
    try:
        planned = mg._manifest(meta.get("files"))
    except mg.StageError as exc:
        raise ActivationError("Generation manifest has invalid file metadata or paths") from exc
    planned_names = {name for name, _size, _sha in planned}
    try:
        seen = set()
        for path in release.rglob("*"):
            relative = path.relative_to(release).as_posix()
            info = path.lstat()
            if _is_reparse(info) or stat.S_ISLNK(info.st_mode):
                raise ActivationError("Generation contains a link or special file")
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ActivationError("Generation contains a link or special file")
            if relative not in planned_names and _is_bytecode_cache(relative):
                continue                     # interpreter cache, not release content
            seen.add(relative)
        if seen != planned_names | {"stage-manifest.json"}:
            raise ActivationError("Generation has missing or unexpected files (dirty source)")
        for name, expected_size, expected_hash in planned:
            digest, size = hashlib.sha256(), 0
            path = release.joinpath(*name.split("/"))
            with os.fdopen(mg._open_source_file(path), "rb") as handle:
                info = os.fstat(handle.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_size != expected_size):
                    raise ActivationError(f"Generation file failed verification: {name}")
                while block := handle.read(min(mg.BUFFER, expected_size + 1 - size)):
                    size += len(block)
                    if size > expected_size:
                        raise ActivationError(f"Generation file grew during verification: {name}")
                    digest.update(block)
            if size != expected_size or not hmac.compare_digest(digest.hexdigest(), expected_hash):
                raise ActivationError(f"Generation file failed verification: {name}")
    except (OSError, mg.StageError) as exc:
        raise ActivationError(f"Cannot safely read staged generation: {exc}") from exc


def _finite_time(value: object) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _validated_lease(root: Path) -> dict | None:
    path = Path(root) / LEASE
    lease = _read(path)
    if lease is None:
        return None
    if os.name != "nt" and (path.lstat().st_uid != os.getuid() or lease.get("uid") != os.getuid()):
        raise ActivationError("Activation lease belongs to another user")
    txn = lease.get("txn")
    if (not isinstance(txn, str) or not txn.isalnum() or len(txn) > 64
            or not _finite_time(lease.get("expires"))):
        raise ActivationError("Activation lease is corrupt")
    return lease


def _lease_live(root: Path, now: float) -> bool:
    """True while another owner's lease is unexpired. Liveness is by expiry, never PID."""
    if not _finite_time(now):
        raise ActivationError("Invalid activation clock")
    lease = _validated_lease(root)
    return (lease is not None and lease["expires"] > now
            and lease["expires"] - now <= MAX_LEASE_SECONDS)


def _holds_lifetime_locks(root: Path) -> bool:
    try:
        import install_location
    except ImportError:  # loaded alone, outside the installer's modules: never the supervisor
        return False
    return install_location.holds_boot_service_lock(root)


def _take_lease(root: Path, txn: str, now: float, ttl: float, hook) -> None:
    """Exclusive acquire: a complete lease file is hard-linked into place, so
    exactly one concurrent caller wins and no reader sees a partial lease. An
    EXPIRED lease is first renamed away (only one caller can win that rename)."""
    if ttl > MAX_LEASE_SECONDS:
        raise ActivationError("Invalid activation lease duration or clock")
    lease = {"txn": txn, "uid": os.getuid() if os.name != "nt" else 0, "expires": now + ttl}
    if _holds_lifetime_locks(root):
        lease[SERVICE_OWNED] = True  # lets the next supervisor prove this owner is gone (#10165)
    scratch = root / f".{LEASE}.{secrets.token_hex(6)}.tmp"
    _atomic_write(scratch, lease, hook)
    lock_fd = _lock_takeover(root)
    try:
        for _attempt in range(3):
            try:
                os.link(scratch, root / LEASE)
                mg._sync_dir(root)
                return
            except FileExistsError:
                if _lease_live(root, now):
                    raise ActivationError("Another activation holds this installation's lease") from None
                try:
                    os.rename(root / LEASE, root / f".{LEASE}.{secrets.token_hex(6)}.tmp")
                except FileNotFoundError:
                    pass
            except OSError as exc:
                raise ActivationError(f"Cannot take activation lease: {exc.strerror or exc}") from exc
        raise ActivationError("Another activation holds this installation's lease")
    finally:
        scratch.unlink(missing_ok=True)
        if lock_fd is not None:
            os.close(lock_fd)       # closing drops the flock


def _lock_takeover(root: Path) -> int | None:
    """Serialise lease takeover (#5570). Judging a lease expired and renaming it away are two
    steps; without this a second taker can install a live lease in between and have it
    renamed away by the first. The lock is held only across that short sequence. Returns the
    open fd (None where flock is unavailable: the hard-link create still excludes a plain
    race there)."""
    try:
        import fcntl
    except ImportError:
        return None
    try:
        fd = os.open(root / f".{LEASE}.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as exc:
        raise ActivationError(f"Cannot take activation lease: {exc.strerror or exc}") from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError as exc:
        os.close(fd)
        raise ActivationError(f"Cannot take activation lease: {exc.strerror or exc}") from exc
    return fd


def _save(root: Path, journal: dict, state: str, hook) -> dict:
    journal = {**journal, "state": state}
    _atomic_write(root / JOURNAL, journal, hook)
    hook(f"state:{state}")
    return journal


def _finish(root: Path, journal: dict, state: str, hook) -> str:
    _save(root, journal, state, hook)
    lease = _read(root / LEASE)
    if lease and lease.get("txn") == journal["txn"]:
        (root / LEASE).unlink(missing_ok=True)
        mg._sync_dir(root)
    return state


def _rollback(root: Path, journal: dict, hook, outcome: str = "rolled_back") -> str:
    """Idempotent: restore the pre-activation reference, keep every release."""
    active = read_active(root)
    if active["current"] == journal["to"]:
        _atomic_write(root / ACTIVE, {"current": journal["from"],
                                      "previous": journal["prev_before"],
                                      "seq": active["seq"] + 1,
                                      "runtime": _runtime_record(journal.get("runtime_before"))}, hook)
    return _finish(root, journal, outcome, hook)


def _equivalent_release(root: Path, baseline: str, candidate: str) -> bool:
    """Prove equivalence from verified immutable generations, never staged.json."""
    import restart_scope

    def manifest(commit: str) -> dict:
        verify_release(root, commit)
        release = root / "releases" / commit
        meta = _read(release / "stage-manifest.json", single_link=True,
                     max_bytes=mg.MAX_MANIFEST_BYTES)
        if meta is None or meta.get("commit") != commit:
            raise ActivationError("Equivalent activation requires a verified manifest")
        files = dict(meta["files"])
        # Generated provenance is verified by verify_release and must bind to
        # this generation. It is not executable content.
        with (release / mg.BUILD_MARKER).open("rb") as handle:
            marker = handle.read(129)
        if len(marker) > 128 or marker.splitlines()[:1] != [commit.encode("ascii")]:
            raise ActivationError("Equivalent activation build marker is invalid")
        files.pop(mg.BUILD_MARKER)
        return files

    def reader(commit: str):
        def read(relative: str) -> bytes:
            with (root / "releases" / commit / relative).open("rb") as handle:
                return handle.read(restart_scope.MAX_VERSION_BYTES + 1)
        return read

    verdict = restart_scope.classify(manifest(baseline), manifest(candidate),
                                     read_old=reader(baseline), read_new=reader(candidate))
    return verdict.scope == restart_scope.SCOPE_NONE


def activate(root: Path, commit: str, *, probe: Callable[[Path], bool],
             runtime: Path | str | None = None, equivalent_to: str | None = None,
             clock: Callable[[], float] = time.time, ack_seconds: float = DEFAULT_ACK_SECONDS,
             hook: Callable[[str], None] = _noop) -> str:
    """Make *commit* current. Returns the transaction id awaiting acknowledgement.

    ``runtime`` is the install-owned interpreter the generation will run on; it
    is verified and recorded with the switch (None records none). Any failure
    before the single switch leaves ``active.json`` untouched. Re-activating the
    current commit is refused unless a newly verified runtime is being recorded.

    Explicit equivalent mode instead settles the transaction without a new
    primary acknowledgement. The caller must establish the loaded baseline
    and hold the install-wide lock. Only a matching managed current reference,
    unchanged runtime and independently verified no-restart diff qualify.
    """
    root = Path(root)
    mg._directory(root)
    commit = str(_commit(commit))
    if equivalent_to is not None:
        _commit(equivalent_to)
    runtime_ref = runtime_reference(root, runtime) if runtime is not None else None
    now = clock()
    if (not _finite_time(now) or not _finite_time(ack_seconds)
            or ack_seconds <= 0 or not _finite_time(now + ack_seconds)):
        raise ActivationError("Invalid activation lease duration or clock")
    txn = secrets.token_hex(8)
    _take_lease(root, txn, now, ack_seconds, hook)  # excludes every other activator
    try:
        prior = _load_journal(root)
        if prior is not None and prior.get("state") not in TERMINAL:
            if equivalent_to is not None:
                raise ActivationError("Equivalent activation refuses an open transaction")
            _settle(root, prior, hook)  # we hold the lease, so its owner's has expired
        active = read_active(root)
        if equivalent_to is not None and (
                active["current"] != equivalent_to or runtime_ref is None
                or active["runtime"] != runtime_ref or generation_shadowed(root)):
            raise ActivationError("Equivalent activation baseline or runtime changed")
        if active["current"] == commit and active["runtime"] == runtime_ref:
            raise ActivationError("Generation is already current")
    except Exception:  # a simulated hard crash (BaseException) must leave state as-is
        (root / LEASE).unlink(missing_ok=True)
        raise
    journal = {"txn": txn, "to": commit, "from": active["current"],
               "prev_before": active["previous"], "runtime": runtime_ref,
               "runtime_before": active["runtime"], "state": "planned"}
    if equivalent_to is not None:
        journal["equivalent_to"] = equivalent_to
    try:
        _save(root, journal, "planned", hook)
        verify_release(root, commit)
        if probe(root / "releases" / commit) is not True:
            raise ActivationError("Health probe rejected the staged generation")
        journal = _save(root, journal, "probed", hook)
        hook("before_switch")
        if equivalent_to is not None:
            if (not _equivalent_release(root, equivalent_to, commit)
                    or read_active(root) != active or not runtime_matches(root, runtime_ref)
                    or generation_shadowed(root)):
                raise ActivationError("Equivalent activation proof failed")
            lease = _validated_lease(root)
            if lease is None or lease["txn"] != txn or lease["expires"] <= clock():
                raise ActivationError("Equivalent activation lease expired")
        _atomic_write(root / ACTIVE, {"current": commit, "previous": active["current"],
                                      "seq": active["seq"] + 1, "runtime": runtime_ref}, hook)
        hook("after_switch")
        journal = _save(root, journal, "switched", hook)
        if equivalent_to is not None:
            # Distinct terminal outcome: no claim that a new process started.
            _finish(root, journal, "settled", hook)
    except Exception as exc:
        # In equivalent mode the caller also owns the installation-wide lock.
        # Never undo another transaction if its activation lease was replaced.
        lease = _validated_lease(root) if equivalent_to is not None else None
        if equivalent_to is None or (lease is not None and lease["txn"] == txn):
            _abort_or_rollback(root, journal, hook)
        if isinstance(exc, ActivationError):
            raise
        raise ActivationError(f"Activation failed safely: {type(exc).__name__}") from exc
    return txn


def _abort_or_rollback(root: Path, journal: dict, hook) -> None:
    try:
        if read_active(root)["current"] == journal["to"]:
            _rollback(root, journal, hook)
        else:
            _finish(root, journal, "aborted", hook)
    except Exception:  # noqa: BLE001 - the lease expiry + recover() settle it later
        pass


def acknowledge(root: Path, txn: str, commit: str, *,
                clock: Callable[[], float] = time.time, hook: Callable[[str], None] = _noop) -> str:
    """The NEW primary reports its exact commit; anything else rolls back."""
    root = Path(root)
    journal = _load_journal(root)
    if (journal is None or journal.get("txn") != txn
            or journal.get("state") not in ("switched", "awaiting_launch")
            or "equivalent_to" in journal):
        raise ActivationError("No matching activation awaits acknowledgement")
    lease = _validated_lease(root)
    if lease is not None and lease["txn"] != txn:
        raise ActivationError("Acknowledgement does not own the activation lease")
    now = clock()
    if not _finite_time(now):
        raise ActivationError("Invalid activation clock")
    if lease is None or lease["expires"] <= now:
        _rollback(root, journal, hook)
        raise ActivationError("Acknowledgement arrived after the lease expired; rolled back")
    if commit != journal["to"] or read_active(root)["current"] != journal["to"]:
        _rollback(root, journal, hook)
        raise ActivationError("Primary acknowledged the wrong generation; rolled back")
    return _finish(root, journal, "acked", hook)


def defer_for_launch(root: Path, txn: str, commit: str, *,
                     hook: Callable[[str], None] = _noop) -> str:
    """Keep an idle-install switch pending until the next primary proves itself."""
    root = Path(root)
    journal = _load_journal(root)
    if (journal is None or journal.get("txn") != txn
            or journal.get("state") != "switched" or "equivalent_to" in journal
            or journal.get("to") != commit
            or read_active(root)["current"] != commit):
        raise ActivationError("No matching switched generation can be deferred")
    lease = _validated_lease(root)
    if lease is None or lease.get("txn") != txn:
        raise ActivationError("Idle installer no longer owns the activation lease")
    _save(root, journal, "awaiting_launch", hook)
    (root / LEASE).unlink(missing_ok=True)
    mg._sync_dir(root)
    return "awaiting_launch"


def adopt_for_launch(root: Path, txn: str, commit: str, *,
                     clock: Callable[[], float] = time.time,
                     ack_seconds: float = DEFAULT_ACK_SECONDS,
                     hook: Callable[[str], None] = _noop) -> None:
    """Acquire a fresh bounded acknowledgement lease for the next primary."""
    root = Path(root)
    journal = _load_journal(root)
    if (journal is None or journal.get("txn") != txn
            or journal.get("state") != "awaiting_launch"
            or journal.get("to") != commit or read_active(root)["current"] != commit):
        raise ActivationError("No matching generation is awaiting its primary")
    now = clock()
    if (not _finite_time(now) or not _finite_time(ack_seconds)
            or ack_seconds <= 0 or not _finite_time(now + ack_seconds)):
        raise ActivationError("Invalid activation lease duration or clock")
    _take_lease(root, txn, now, ack_seconds, hook)


def pending_transaction(root: Path) -> dict | None:
    """The open (non-terminal) activation journal, or None.

    For the activator that still holds the lease: it can roll back its own
    unacknowledged switch explicitly instead of waiting for the next launch to
    settle it. A malformed journal raises rather than being interpreted.
    """
    journal = _load_journal(Path(root))
    return None if journal is None or journal.get("state") in TERMINAL else journal


def rollback(root: Path, txn: str, *, hook: Callable[[str], None] = _noop) -> str:
    """Explicit rollback of an unacknowledged activation (e.g. failed launch)."""
    root = Path(root)
    journal = _load_journal(root)
    if journal is None or journal.get("txn") != txn or journal.get("state") in TERMINAL:
        raise ActivationError("No open activation to roll back")
    lease = _validated_lease(root)
    if lease is not None and lease["txn"] != txn:
        raise ActivationError("Rollback does not own the activation lease")
    return _rollback(root, journal, hook)


def recover(root: Path, *, clock: Callable[[], float] = time.time,
            hook: Callable[[str], None] = _noop) -> str:
    """Replay after a crash. Idempotent; returns idle|busy|aborted|rolled_back|acked|settled."""
    root = Path(root)
    journal = _load_journal(root)
    terminal = journal is not None and journal.get("state") in TERMINAL
    if terminal:
        lease = _validated_lease(root)
        if lease and lease.get("txn") == journal.get("txn"):
            (root / LEASE).unlink(missing_ok=True)  # crashed between journal and unlink
    if _lease_live(root, clock()):
        return "busy"  # its owner may still be working or awaiting acknowledgement
    if journal is not None and journal.get("state") == "awaiting_launch":
        if read_active(root)["current"] == journal["to"]:
            return "awaiting_launch"
        return _finish(root, journal, "aborted", hook)
    for stale in root.glob(".*.tmp"):  # leftovers of a crashed atomic write
        stale.unlink(missing_ok=True)
    if journal is None:
        return "idle"
    return journal["state"] if terminal else _settle(root, journal, hook)


def reclaim_service_lease(root: Path, *, clock: Callable[[], float] = time.time,
                          hook: Callable[[str], None] = _noop) -> str:
    """Settle the activation a dead boot supervisor left behind, before its lease expires (#10165).

    The lease rule stands: a live lease means a live owner, never judged by PID. A lease marked
    ``SERVICE_OWNED`` was taken inside the lifetime locks, which the kernel drops only when that
    process ends its supervision, so a caller holding them now is proof that its owner is gone.
    Any other live lease (a manual launch, an updater) carries no such proof and is left alone.
    The caller also proves no daemon still runs: one could be using the candidate.

    A switched candidate had its start and never acknowledged, so it is rolled back like any
    failed start. Returns idle|released|aborted|rolled_back; idempotent, safe to crash inside.
    """
    root = Path(root)
    if not _holds_lifetime_locks(root):
        raise ActivationError("Reclaiming a service activation requires the lifetime locks")
    lock_fd = _lock_takeover(root)  # nobody can replace the lease between judging and settling
    try:
        lease = _validated_lease(root)
        if lease is None or lease.get(SERVICE_OWNED) is not True or not _lease_live(root, clock()):
            return "idle"
        journal = pending_transaction(root)
        if journal is None or journal["txn"] != lease["txn"]:
            (root / LEASE).unlink(missing_ok=True)  # died before its journal, or after finishing it
            mg._sync_dir(root)
            return "released"
        if (journal["state"] in ("switched", "awaiting_launch")
                or read_active(root)["current"] == journal["to"]):
            return _rollback(root, journal, hook)
        return _finish(root, journal, "aborted", hook)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


def _settle(root: Path, journal: dict, hook) -> str:
    if read_active(root)["current"] == journal["to"]:
        # A deferred switch never started, so superseding it is not a failed launch: a
        # ``rolled_back`` mark would block the automatic retry of that build (#9351).
        outcome = "aborted" if journal.get("state") == "awaiting_launch" else "rolled_back"
        return _rollback(root, journal, hook, outcome)  # switched but never acknowledged
    return _finish(root, journal, "aborted", hook)


def staged_notice(root: Path, running_commit: str | None) -> str | None:
    """User-facing text when the current reference is not what is running."""
    current = read_active(Path(root))["current"]
    if current is None or current == running_commit:
        return None
    return "An update is staged but not yet running. Restart SmoothCast when you are ready."


def write_install_marker(root: Path, *, hook: Callable[[str], None] = _noop) -> None:
    """Record, explicitly, the activation sequence a manual install observed.

    A generation activated at or before this sequence predates the flat tree the
    installer just wrote and must not shadow it. No mtimes are involved. A
    transaction still open at install time is recorded too: rolling it back later
    restores a pre-install reference, which must stay shadowed.
    """
    root = Path(root)
    marker = {"active_seq": read_active(root)["seq"]}
    try:
        journal = _load_journal(root)
    except ActivationError:
        journal = None
    if journal is not None and journal.get("state") not in TERMINAL:
        marker["open_txn"] = journal.get("txn")
    _atomic_write(root / MARKER, marker, hook)


def generation_shadowed(root: Path) -> bool:
    """True when the installer marker says the flat install is newer than the
    activated generation (no activation happened since the install).

    No marker (legacy installs), a corrupt marker or unreadable state never
    shadow a generation: today's behaviour is kept.
    """
    try:
        marker = _read(Path(root) / MARKER, max_bytes=4096)
        if marker is None or type(marker.get("active_seq")) is not int:
            return False
        active = read_active(root)
    except ActivationError:
        return False
    if active["current"] is None and active["previous"] is None:
        return False
    if active["seq"] <= marker["active_seq"]:
        return True
    # The only reference change since the install undid a switch that was already
    # in flight then: the restored generation predates the install.
    open_txn = marker.get("open_txn")
    if not isinstance(open_txn, str) or active["seq"] != marker["active_seq"] + 1:
        return False
    try:
        journal = _load_journal(Path(root))
    except ActivationError:
        return False
    return (journal is not None and journal.get("txn") == open_txn
            and journal.get("state") == "rolled_back")


def reconcile_install(root: Path, *, clock: Callable[[], float] = time.time,
                      ttl: float = 60.0, hook: Callable[[str], None] = _noop) -> str:
    """After a manual (re)install, retire the stale generation reference.

    Runs under the activation lease and journal, so a crash at any point is
    replayed by ``recover``: ``releases/`` is never touched and the previous
    state is restorable until the single ``active.json`` replace. Returns
    ``flat`` (nothing to do), ``retired`` or ``busy`` (a live activation owns
    the lease; it is never stolen and the marker guard keeps the flat tree
    running). The marker is written whenever an activation reference exists.
    """
    root = Path(root)
    if not (root / ACTIVE).is_file():
        return "flat"
    try:
        active = read_active(root)
        if active["current"] is None and active["previous"] is None:
            write_install_marker(root, hook=hook)
            return "retired"
        now = clock()
        if not _finite_time(now) or not _finite_time(ttl) or ttl <= 0:
            raise ActivationError("Invalid activation clock")
        txn = secrets.token_hex(8)
        try:
            _take_lease(root, txn, now, ttl, hook)
        except ActivationError:
            write_install_marker(root, hook=hook)
            return "busy"
        try:
            prior = _load_journal(root)
            if prior is not None and prior.get("state") not in TERMINAL:
                _settle(root, prior, hook)
            active = read_active(root)
            anchor = active["current"] or active["previous"]
            if anchor is None:
                write_install_marker(root, hook=hook)
                return "retired"
            journal = {"txn": txn, "to": anchor, "from": active["current"],
                       "prev_before": active["previous"], "runtime": None,
                       "runtime_before": active["runtime"], "state": "planned",
                       "retired": True}
            _save(root, journal, "planned", hook)
            hook("before_switch")
            _atomic_write(root / ACTIVE, {"current": None, "previous": None,
                                          "seq": active["seq"] + 1, "runtime": None}, hook)
            hook("after_switch")
            write_install_marker(root, hook=hook)
            _finish(root, journal, "aborted", hook)  # known terminal state for status/retry
            return "retired"
        finally:
            lease = _read(root / LEASE)
            if lease and lease.get("txn") == txn:
                (root / LEASE).unlink(missing_ok=True)
    except ActivationError:
        return "busy"
