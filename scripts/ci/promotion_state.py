#!/usr/bin/env python3
"""Promotion reservation and failure latch: a pure, injectable state machine.

States: IDLE -> RESERVED (admitted snapshot pinned) -> IDLE (released after
promotion), or RESERVED -> LATCHED (first required failure).  LATCHED never
leaves except through an explicitly authorised recovery attempt that is
released after a full qualification and promotion.  There is no timer, expiry
or develop-change unblock.  Every transition is idempotent on replay.

Public API (names are stable; other promotion modules consume them):

    PromotionState(store, clock=time.time, publish=None, ticket=None)
      store     FileStore(path) or any object with read() -> str|None and
                write(text); writes are atomic (temp file, fsync, rename).
      publish   callable(status_dict); called with the new status BEFORE a
                reservation or recovery admission is persisted, so a failure
                to publish admits nothing.  Called best-effort after a latch.
      ticket    callable(spec_dict, existing_number|None) -> number; creates or
                updates the single CI_BLOCKED P0 ticket.  Failures never undo
                the latch; tick()/sync_blocker() retry them.
    .status() -> dict   state, message, sha, version, run_url, queue,
                        latest_develop, blocker, recovery (read-only view)
    .request(sha, version, run_url=None) -> Admission(admitted, queued, state)
    .enqueue(key, kind="promotion")      queue optional jobs sharing capacity
    .observe_develop(sha, version)       record newer develop; never unlatches
    .set_run(run_url)                    attach the run link once known
    .record_failure(sha, kind, lane, test_ids=(), run_url=None, evidence=(),
                    owner=None)          kind in FAILURE_KINDS; first failure
                                         latches, later ones are diagnostics
    .sync_blocker() / .tick()            retry ticket/status publication only
    .set_ticket(number)                  record a ticket made out of band
    .begin_recovery(sha, version, authorised_by, mode, run_url=None)
                                         mode "fix" or "infra_retry" (same sha)
                                         ci-evidence requires verified receipt + ancestry
    .release(sha) -> Release(state, resolved_ticket)
                                         success: free the reservation (or the
                                         recovery) and report the ticket to
                                         resolve
    main(argv)                           CLI over a JSON state file
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

IDLE, RESERVED, LATCHED = "IDLE", "RESERVED", "LATCHED"
SCHEMA = 1
MESSAGE = ("Promotion testing in progress. Wait for promotion CI. "
           "Fast checks and merges to develop remain open.")
BLOCKER_TITLE = "CI_BLOCKED"
FAILURE_KINDS = ("test_failure", "build_failure", "timeout", "cancelled",
                 "missing_evidence")
RECOVERY_MODES = ("fix", "infra_retry")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


class StateError(RuntimeError):
    """Invalid input, corrupt state or a refused transition (fail closed)."""


@dataclass(frozen=True)
class Admission:
    admitted: bool
    queued: bool
    state: str


@dataclass(frozen=True)
class Release:
    state: str
    resolved_ticket: Optional[int] = None


class FileStore:
    def __init__(self, path):
        self.path = Path(path)

    def read(self) -> Optional[str]:
        try:
            return self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def write(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".promotion-state-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self.path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)


def _empty() -> dict:
    return {"schema": SCHEMA, "state": IDLE, "snapshot": None,
            "latest_develop": None, "queue": [], "blocker": None,
            "recovery": None}


def _check(sha: str, version: Optional[str] = None) -> None:
    if not isinstance(sha, str) or not _SHA.match(sha):
        raise StateError("sha must be a lowercase 40-character commit id")
    if version is not None and not (isinstance(version, str) and _VERSION.match(version)):
        raise StateError("version must be MAJOR.MINOR.PATCH")


def _key(failure: dict) -> tuple:
    return (failure["kind"], failure["lane"], failure.get("run_url"),
            tuple(failure.get("test_ids") or ()))


class PromotionState:
    def __init__(self, store, clock: Callable[[], float] = time.time,
                 publish: Optional[Callable[[dict], None]] = None,
                 ticket: Optional[Callable[[dict, Optional[int]], int]] = None):
        self._store, self._clock = store, clock
        self._publish, self._ticket = publish, ticket

    # -- persistence -------------------------------------------------------
    def _load(self) -> dict:
        text = self._store.read()
        if text is None:
            return _empty()
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise StateError(f"corrupt promotion state: {exc}") from exc
        if (not isinstance(data, dict) or data.get("schema") != SCHEMA
                or data.get("state") not in (IDLE, RESERVED, LATCHED)):
            raise StateError("unrecognised promotion state; refusing to reset")
        for field in _empty():
            if field not in data:
                raise StateError(f"promotion state missing {field}")
        return data

    def _save(self, data: dict) -> None:
        self._store.write(json.dumps(data, indent=2, sort_keys=True) + "\n")

    @staticmethod
    def _view(data: dict) -> dict:
        snap = data["snapshot"] or {}
        rec = data["recovery"]
        active = rec or (snap if data["state"] == RESERVED else None) or {}
        blocker = data["blocker"]
        if data["state"] == LATCHED and not rec:
            message = (f"Promotion blocked ({BLOCKER_TITLE}"
                       + (f" #{blocker['ticket']}" if blocker and blocker["ticket"] else "")
                       + "). New promotion cycles are held. Fast checks and "
                         "merges to develop remain open.")
        elif active:
            message = MESSAGE
        else:
            message = None
        pin = active or snap
        return {"state": data["state"], "message": message,
                "sha": pin.get("sha"), "version": pin.get("version"),
                "run_url": pin.get("run_url"), "queue": list(data["queue"]),
                "latest_develop": data["latest_develop"],
                "blocker": blocker, "recovery": rec}

    def status(self) -> dict:
        return self._view(self._load())

    def _emit(self, data: dict, *, strict: bool) -> None:
        if not self._publish:
            return
        try:
            self._publish(self._view(data))
        except Exception:
            if strict:
                raise

    # -- queue -------------------------------------------------------------
    def _enqueue(self, data: dict, key: str, kind: str) -> None:
        if all(q["key"] != key for q in data["queue"]):
            data["queue"].append({"key": key, "kind": kind, "at": self._clock()})

    def _queue_promotion(self, data: dict, sha: str, version: str) -> None:
        """One pending promotion is enough; the next full snapshot covers its ancestors.

        A delayed tick must not replace a newer observed version. Optional work
        stays in FIFO order, and neither the admitted pin nor the latch changes.
        Legacy unversioned promotion entries are superseded by a versioned tick.
        """
        latest = data["latest_develop"]
        if latest:
            incoming = tuple(map(int, version.split(".")))
            remembered = tuple(map(int, latest["version"].split(".")))
            if incoming < remembered:
                sha, version = latest["sha"], latest["version"]
            elif incoming == remembered and sha != latest["sha"]:
                raise StateError("ambiguous promotion snapshot at the same version")
        data["latest_develop"] = {"sha": sha, "version": version}
        queue = data["queue"]
        pending = next((q for q in queue if q["kind"] == "promotion"
                        and q["key"] == sha), None)
        data["queue"] = [q for q in queue if q["kind"] != "promotion"]
        if pending is None:
            pending = {"key": sha, "kind": "promotion", "at": self._clock()}
        pending["version"] = version
        data["queue"].insert(0, pending)

    def enqueue(self, key: str, kind: str = "promotion") -> None:
        data = self._load()
        self._enqueue(data, key, kind)
        self._save(data)

    def observe_develop(self, sha: str, version: str) -> None:
        _check(sha, version)
        data = self._load()
        data["latest_develop"] = {"sha": sha, "version": version}
        self._save(data)

    # -- admission ---------------------------------------------------------
    def request(self, sha: str, version: str, run_url: Optional[str] = None) -> Admission:
        _check(sha, version)
        data = self._load()
        snap = data["snapshot"]
        if data["state"] == RESERVED:
            if snap["sha"] == sha:
                if snap["version"] != version:
                    raise StateError("admitted sha already pinned to another version")
                if snap.get("run_url") != run_url:
                    raise StateError("reservation belongs to another workflow run")
                return Admission(True, False, RESERVED)
        elif data["state"] == IDLE:
            data["state"] = RESERVED
            data["snapshot"] = {"sha": sha, "version": version, "run_url": run_url,
                                "admitted_at": self._clock()}
            data["queue"] = [q for q in data["queue"] if q["key"] != sha]
            self._emit(data, strict=True)  # visible before any lane starts
            self._save(data)
            return Admission(True, False, RESERVED)
        if data["state"] == LATCHED and data["recovery"] \
                and data["recovery"]["sha"] == sha:
            recovery = data["recovery"]
            if recovery["version"] != version:
                raise StateError("recovery sha already pinned to another version")
            if recovery.get("run_url") != run_url:
                raise StateError("recovery belongs to another workflow run")
            return Admission(True, False, LATCHED)
        self._queue_promotion(data, sha, version)
        self._save(data)
        return Admission(False, True, data["state"])

    def set_run(self, run_url: str) -> None:
        data = self._load()
        target = data["recovery"] or (data["snapshot"] if data["state"] == RESERVED else None)
        if target is None:
            raise StateError("no admitted run")
        if not isinstance(run_url, str) or not run_url.strip():
            raise StateError("run identity must be nonempty")
        if target.get("run_url") not in (None, run_url):
            raise StateError("cannot replace an admitted workflow run")
        if target.get("run_url") != run_url:
            target["run_url"] = run_url
            self._save(data)
            self._emit(data, strict=False)

    # -- latch -------------------------------------------------------------
    def record_failure(self, sha: str, kind: str, lane: str, test_ids: Sequence[str] = (),
                       run_url: Optional[str] = None, evidence: Sequence[str] = (),
                       owner: Optional[str] = None) -> None:
        _check(sha)
        if kind not in FAILURE_KINDS:
            raise StateError(f"kind must be one of {FAILURE_KINDS}")
        data = self._load()
        rec = data["recovery"]
        failure = {"kind": kind, "lane": lane, "sha": sha, "test_ids": list(test_ids),
                   "run_url": run_url, "evidence": list(evidence), "at": self._clock()}
        if data["state"] == IDLE:
            raise StateError("no admitted run to fail")
        if data["state"] == RESERVED:
            if data["snapshot"]["sha"] != sha:
                raise StateError("failure is not for the admitted sha")
            data["state"] = LATCHED
            data["blocker"] = {
                "ticket": None, "ticket_dirty": True, "attempts": 1,
                "sha": sha, "version": data["snapshot"]["version"],
                "run_url": run_url or data["snapshot"].get("run_url"),
                "owner": owner, "failure": failure, "diagnostics": []}
        else:
            blocker = data["blocker"]
            if rec and rec["sha"] == sha:
                # A failed recovery returns to the hold on the same ticket.
                data["recovery"] = None
                blocker["attempts"] += 1
                blocker.update(sha=sha, version=rec["version"], failure=failure,
                               run_url=run_url or rec.get("run_url"),
                               diagnostics=[], ticket_dirty=True)
                if owner:
                    blocker["owner"] = owner
            elif sha in (blocker["sha"], (rec or {}).get("sha")):
                keys = {_key(blocker["failure"])} | {_key(d) for d in blocker["diagnostics"]}
                if _key(failure) in keys:
                    return
                blocker["diagnostics"].append(failure)
                blocker["ticket_dirty"] = True
            else:
                raise StateError("failure is not for the blocked or recovery sha")
        self._save(data)
        self._sync(data)

    # -- ticket / status publication ---------------------------------------
    def _spec(self, data: dict) -> dict:
        b = data["blocker"]
        f = b["failure"]
        return {"title": BLOCKER_TITLE, "priority": "P0", "sha": b["sha"],
                "version": b["version"], "run_url": b["run_url"], "lane": f["lane"],
                "kind": f["kind"], "test_ids": f["test_ids"],
                "evidence": f["evidence"] + [e for d in b["diagnostics"] for e in d["evidence"]],
                "diagnostics": b["diagnostics"], "attempts": b["attempts"],
                "owner": b["owner"]}

    def _sync(self, data: dict, force: bool = False) -> None:
        b = data["blocker"]
        if b and self._ticket and (force or b["ticket"] is None or b["ticket_dirty"]):
            try:
                b["ticket"] = int(self._ticket(self._spec(data), b["ticket"]))
                b["ticket_dirty"] = False
                self._save(data)
            except Exception:  # noqa: BLE001 - any publisher failure must leave the latch intact
                pass  # latch stays; tick() retries publication only
        self._emit(data, strict=False)

    def sync_blocker(self) -> None:
        """Update the existing CI_BLOCKED ticket and republish the status."""
        data = self._load()
        if data["state"] == LATCHED:
            self._sync(data, force=True)

    def tick(self) -> None:
        """Scheduled/restart tick: finish pending publication only; never
        changes state."""
        data = self._load()
        if data["state"] == LATCHED:
            self._sync(data)

    def set_ticket(self, number: int) -> None:
        data = self._load()
        if data["state"] != LATCHED:
            raise StateError("no blocker to attach a ticket to")
        data["blocker"].update(ticket=int(number), ticket_dirty=False)
        self._save(data)
        self._emit(data, strict=False)

    # -- recovery ----------------------------------------------------------
    def begin_recovery(self, sha: str, version: str, authorised_by: str, mode: str,
                       run_url: Optional[str] = None, *, receipt=None,
                       develop=None, ancestor=None) -> Admission:
        """Trusted owner path, or independently verified CI evidence.

        Callers must authenticate owner approval and verify receipts against
        actual hosted results. The evidence identity is reserved for the
        trusted adapter; an authoriser string alone cannot use that path.
        """
        _check(sha, version)
        if not authorised_by or mode not in RECOVERY_MODES:
            raise StateError("recovery needs an authoriser and mode fix|infra_retry")
        automatic = authorised_by == "ci-evidence"
        if automatic and (receipt is None or develop is None or ancestor is None):
            raise StateError("verified recovery receipt and ancestry required")
        data = self._load()
        if data["state"] != LATCHED:
            raise StateError("recovery applies only to a latched hold")
        rec = data["recovery"]
        evidence_run = receipt.evidence_run if automatic else None
        if rec:
            if ((rec["sha"], rec["version"], rec["mode"], rec["authorised_by"],
                 rec.get("evidence_run")) == (sha, version, mode, authorised_by, evidence_run)
                    and (run_url is None or rec.get("run_url") == run_url)):
                return Admission(True, False, LATCHED)
            raise StateError("one recovery attempt at a time")
        blocker = data["blocker"]
        if mode == "fix" and sha == blocker["sha"]:
            raise StateError("a fix must use a later snapshot")
        if mode == "infra_retry":
            if sha != blocker["sha"] or version != blocker["version"]:
                raise StateError("an infrastructure retry reuses the blocked sha and version")
            if blocker.get("infra_retry_sha") == sha:
                raise StateError("same-SHA infrastructure retry already consumed")
            if blocker["failure"]["kind"] not in ("timeout", "cancelled", "missing_evidence"):
                raise StateError("failure is not eligible for an infrastructure retry")
        if automatic:
            if __package__:
                from .promotion_recovery_policy import refusal
            else:
                from promotion_recovery_policy import refusal
            reason = refusal(blocker, sha, mode, develop, ancestor, receipt)
            if reason:
                raise StateError(reason)
        if mode == "infra_retry":
            # Persist the consumed budget with the reservation. It survives a
            # failed retry and a restart; a different failed SHA gets its own.
            blocker["infra_retry_sha"] = sha
        data["recovery"] = {"sha": sha, "version": version, "mode": mode,
                            "authorised_by": authorised_by, "run_url": run_url,
                            "admitted_at": self._clock()}
        if automatic:
            data["recovery"]["evidence_run"] = evidence_run
        self._emit(data, strict=True)
        self._save(data)
        return Admission(True, False, LATCHED)

    # -- success -----------------------------------------------------------
    def release(self, sha: str) -> Release:
        _check(sha)
        data = self._load()
        if data["state"] == IDLE:
            return Release(IDLE)
        resolved = None
        if data["state"] == RESERVED and data["snapshot"]["sha"] == sha:
            pass
        elif data["state"] == LATCHED and data["recovery"] and data["recovery"]["sha"] == sha:
            resolved = data["blocker"]["ticket"]
        else:
            raise StateError("release does not match the admitted or recovery sha")
        pin = data["recovery"] or data["snapshot"]
        qualified = tuple(map(int, pin["version"].split(".")))
        data["queue"] = [q for q in data["queue"] if q["kind"] != "promotion"
                         or (q.get("version") and tuple(map(int, q["version"].split("."))) > qualified)]
        data.update(state=IDLE, snapshot=None, blocker=None, recovery=None)
        self._save(data)
        self._emit(data, strict=False)
        return Release(IDLE, resolved)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state", type=Path, required=True)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("admit", "fail", "recover", "release", "attach-ticket", "status", "tick"):
        p = sub.add_parser(name)
        if name in ("admit", "fail", "recover", "release"):
            p.add_argument("--sha", required=True)
        if name in ("admit", "recover"):
            p.add_argument("--version", required=True)
            p.add_argument("--run-url")
        if name == "fail":
            p.add_argument("--kind", required=True, choices=FAILURE_KINDS)
            p.add_argument("--lane", required=True)
            p.add_argument("--test-id", action="append", default=[])
            p.add_argument("--evidence", action="append", default=[])
            p.add_argument("--run-url")
            p.add_argument("--owner")
        if name == "recover":
            p.add_argument("--authorised-by", required=True)
            p.add_argument("--mode", required=True, choices=RECOVERY_MODES)
        if name == "attach-ticket":
            p.add_argument("--number", type=int, required=True)
    a = parser.parse_args(argv)
    m = PromotionState(FileStore(a.state))
    held = False
    try:
        if a.cmd == "admit":
            held = not m.request(a.sha, a.version, a.run_url).admitted
        elif a.cmd == "fail":
            m.record_failure(a.sha, a.kind, a.lane, a.test_id, a.run_url, a.evidence, a.owner)
        elif a.cmd == "recover":
            m.begin_recovery(a.sha, a.version, a.authorised_by, a.mode, a.run_url)
        elif a.cmd == "release":
            m.release(a.sha)
        elif a.cmd == "attach-ticket":
            m.set_ticket(a.number)
        elif a.cmd == "tick":
            m.tick()
    except StateError as exc:
        print(f"promotion-state: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(m.status(), indent=2, sort_keys=True))
    return 3 if held else 0


if __name__ == "__main__":
    raise SystemExit(main())
