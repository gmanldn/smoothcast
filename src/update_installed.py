"""Update runner for an INSTALLED copy: check GitHub, stage ahead, install on click (#138/#579). GTK-free.

Same ``snapshot/check/apply`` contract as ``update_action.UpdateRunner`` so the front-page button
and the web room need no change. It never reads a source checkout. ``check()`` compares the
installed commit with the official develop tip and, when newer, stages it immediately (off the GUI
thread), so "available" means "ready" and the click only has to install. ``apply()`` writes the
restart intent when the live stream can survive, starts a detached helper that waits for this
process to exit, then quits the GUI. The helper installs and relaunches; the cast's workers are
separate processes and keep running.
"""
from __future__ import annotations

import os
import json
import re
import secrets
import stat
from datetime import datetime, timedelta, timezone
from contextlib import nullcontext
import subprocess
import sys
import threading
import time
from pathlib import Path

import update_plain_words


# The helper writes a single private receipt. Treat it as a diagnostic, never
# an installation verdict, and expose only fixed copy and validated metadata.
_OUTCOME_LABELS = {
    "checking": "Helper started checks; final outcome unavailable.",
    "qualification_refused": "Safety qualification refused the update.",
    "missing_stage": "Downloaded build was missing.",
    "health_refused": "Downloaded build failed its health check.",
    "revision_refused": "Revision or forward ancestry could not be verified.",
    "snapshot_failed": "Rollback copy could not be prepared.",
    "generation_prepare_failed": "New generation could not be prepared.",
    "ready": "Helper was ready; final outcome unavailable.",
    "readiness_failed": "Restart coordination failed.",
    "quit_timeout": "The previous process did not exit in time.",
    "primary_present": "Another primary was present or process state was unknown.",
    "installing": "Installation began; final outcome unavailable.",
    "relaunching": "Relaunch began; final outcome unavailable.",
    "install_failed": "Installation failed; check the running build.",
    "not_confirmed": "Relaunch was not confirmed; check the running build.",
    "confirmed": "Helper confirmed the restart.",
    "transaction_unavailable": "Another update held the installation lock.",
}


def _read_receipt(path: Path | None) -> dict | None:
    """Validated receipt fields from the private file, or ``None``.

    Bounded, symlink-refusing, owner-only and JSON-typed: the receipt is
    display evidence, never authority. A missing, oversized, malformed or
    untrusted file yields ``None`` rather than an exception or partial data.
    """
    if path is None:
        return None
    fd = None
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags | getattr(os, "O_BINARY", 0))
        metadata = os.fstat(fd)
        after = path.lstat()
        if (not stat.S_ISREG(metadata.st_mode) or not stat.S_ISREG(after.st_mode)
                or metadata.st_nlink != 1 or after.st_nlink != 1
                or not os.path.samestat(before, metadata)
                or not os.path.samestat(metadata, after)
                or metadata.st_size > 4096):
            return None
        if os.name != "nt" and (metadata.st_uid != os.getuid() or metadata.st_mode & 0o077):
            return None
        with os.fdopen(fd, "rb") as stream:
            fd = None
            raw = stream.read(4097)
        if len(raw) > 4096:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
            return None
        target, phase, at = data.get("target"), data.get("phase"), data.get("at")
        if not isinstance(target, str) or not re.fullmatch(r"[0-9a-f]{40}", target):
            return None
        if not isinstance(phase, str) or phase not in _OUTCOME_LABELS:
            return None
        if type(at) is not int or not 0 < at < 253402300799:
            return None
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return None
    finally:
        if fd is not None:
            os.close(fd)
    result = {"target": target, "phase": phase, "at": at}
    previous = data.get("from")
    if isinstance(previous, str) and re.fullmatch(r"[0-9a-f]{40}", previous):
        result["from"] = previous
    return result


def acknowledged_activation() -> tuple[str, float] | None:
    """(revision, epoch) of the last acknowledged activation, or ``None`` if unknown.

    Best-effort and read-only: a missing, locked or older store means "unknown",
    never an error for the update check.
    """
    try:
        import install_store
        state = install_store.installed_state()
        revision, stamp = state.get("installed_revision"), state.get("last_successful_activation_at")
        if not isinstance(revision, str) or not isinstance(stamp, str):
            return None
        return revision, datetime.fromisoformat(stamp).timestamp()
    except Exception:  # noqa: BLE001 - diagnostics only; an unreadable store hides nothing
        return None


def manual_attempt_report(path: Path | None, running: str | None = None,
                          activation: tuple[str, float] | None = None) -> dict | None:
    """Validated receipt plus fixed copy; ``None`` when absent, untrusted or superseded.

    ``running`` is the build the caller has already verified; it only refines the
    fixed label and never leaks file paths, logs or exception text. ``activation``
    is the last acknowledged ``(revision, epoch)``: when the running build was
    activated after the attempt and is not its target, the install has moved on
    and the old outcome is no longer news (#2368). A fallback relaunch of the
    build that was running when the attempt began (recorded as ``from``) does not
    count as moving on, and a receipt without ``from`` is never hidden: a failure
    stays visible unless it is provably superseded (#2417).
    """
    receipt = _read_receipt(path)
    if receipt is None:
        return None
    target, phase, at = receipt["target"], receipt["phase"], receipt["at"]
    previous = receipt.get("from")
    if (running is not None and running != target and previous is not None and running != previous
            and activation is not None and activation[0] == running and activation[1] > at):
        return None
    # Avoid platform-dependent C timestamp limits (notably Windows).
    when = (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=at)).strftime(
        "%d %b %Y %H:%M UTC")
    label = _OUTCOME_LABELS[phase]
    if running == target:
        if phase == "confirmed":
            label = "Helper confirmed the restart; requested build is running."
        elif phase == "not_confirmed":
            label = "Requested build is running now; helper did not confirm the restart."
        else:
            label += " Requested build is running now."
    elif phase == "confirmed":
        label = "Helper previously confirmed this build; current build differs."
    return {"target": target, "phase": phase, "at": at, "when": when,
            "message": f"Last manual update (g{target[:12]}, {when}): {label}"}


def manual_attempt_message(path: Path | None, running: str | None,
                           activation: tuple[str, float] | None = None) -> str | None:
    """Bounded, read-only receipt parsing on the existing background check."""
    report = manual_attempt_report(path, running, activation)
    return report["message"] if report else None


def default_outcome_path() -> Path:
    """The private state receipt the detached helper writes and the GUI reads."""
    import paths
    return paths.state_dir() / "last-manual-update.json"


def main(argv: list[str] | None = None, *, path: Path | None = None) -> int:
    """Read-only CLI: the last bounded manual update outcome after the GUI exited.

    GTK-free and side-effect-free; it never changes installation state and never
    prints raw receipt bytes, paths, logs or exception text. Exit 0 when a valid
    receipt exists, 1 when none is recorded, 2 for an unknown argument.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = False
    for arg in args:
        if arg == "--json":
            as_json = True
        else:
            print("usage: smoothcast --update-status [--json]", file=sys.stderr)
            return 2
    report = manual_attempt_report(path if path is not None else default_outcome_path())
    if report is None:
        print("{}" if as_json else "No manual update outcome is recorded.")
        return 1
    if as_json:
        print(json.dumps({"target": report["target"], "phase": report["phase"],
                          "at": report["at"], "message": report["message"]}, sort_keys=True))
    else:
        print(report["message"])
    return 0


_START_FAILURE_CODES = {
    "transaction_unavailable": "app.update_transaction_busy",
    "qualification_refused": "app.update_qualification_refused",
    "missing_stage": "app.update_stage_missing",
    "health_refused": "app.update_health_refused",
    "revision_refused": "app.update_revision_refused",
    "snapshot_failed": "app.update_prepare_failed",
    "generation_prepare_failed": "app.update_prepare_failed",
    "readiness_failed": "app.update_readiness_failed",
}


def _report_start_failure(path, tip, before, started):
    """Only a new receipt for this attempt may explain a failed helper startup."""
    receipt = _read_receipt(path)
    phase = None
    if (receipt is not None and receipt != before and receipt["target"] == tip
            and started <= receipt["at"] <= int(time.time())
            and receipt["phase"] in _START_FAILURE_CODES):
        phase = receipt["phase"]
    code = _START_FAILURE_CODES.get(phase, "app.update_helper_failed")
    try:
        import error_log
    except ImportError:  # diagnostics unavailable must not block safe refusal
        return phase
    # log_throttled never raises, so a failing logger cannot block the refusal either.
    error_log.log_throttled("update.helper_start:" + code,
                            "Manual update helper did not acknowledge readiness",
                            code=code, interval=0.0)
    return phase


class PreflightRefused(RuntimeError):
    """A fixed, safe explanation from the installed candidate verifier."""

    MESSAGES = {
        "revision": "Candidate integrity or forward ancestry could not be verified.",
        "health": "Candidate runtime health check failed.",
    }

    def __init__(self, reason: str):
        super().__init__(self.MESSAGES[reason])


# The exact refusal is kept as ``failure_reason`` for the details panel (#5677).
NOT_VERIFIED = ("The new version did not pass its checks on this computer, so it was not installed. "
                "Check again.")


class InstalledRunner:
    def __init__(self, root, *, stage_root, installed_rev, latest, stage, spawn_apply, busy=lambda: False,
                 preserve=lambda: False, intent=None, quit_app=lambda: None, channel: str = "develop",
                 qualified=lambda _sha: True, preflight=lambda _sha: True, transaction=nullcontext,
                 outcome_path=None, activation=acknowledged_activation, applied_revision=lambda: None,
                 classify_scope=None) -> None:
        self.root, self.stage_root, self.channel = Path(root), Path(stage_root), channel
        self._rev, self._latest, self._stage = installed_rev, latest, stage
        self._spawn, self._busy, self._preserve = spawn_apply, busy, preserve
        self._intent, self._quit, self._qualified = intent, quit_app, qualified
        self._preflight = preflight
        self._classify_scope = classify_scope
        self._scope = None
        self._transaction = transaction
        self._lock = threading.Lock()
        self.state, self.message, self.behind, self.tip = "idle", "Not checked yet.", 0, None
        self.running_revision: str | None = None
        self.latest_revision: str | None = None
        self.target_version: str | None = None
        self.candidate_label: str | None = None
        self.candidate_panes: dict | None = None
        self._outcome_path = Path(outcome_path) if outcome_path is not None else None
        self._last_attempt: str | None = None
        self._activation = activation
        self._applied_revision = applied_revision
        # #5677: what the page keeps showing during an automatic recheck, and the
        # verified candidate a failed discovery must not throw away.
        self._held: dict | None = None
        self._resume: tuple | None = None
        self._held_tip: str | None = None
        self._discovery_failed = False
        self._failed_step: str | None = None
        self._failure_reason: str | None = None

    @property
    def shown_tip(self) -> str | None:
        """The candidate the snapshot is describing, including during a recheck."""
        return self._held_tip if self.state == "checking" and self._held is not None else self.tip

    def _reconcile_applied(self) -> bool:
        # Do not hold the state lock during receipt reads; a concurrent
        # check/apply may have changed the candidate in the meantime.
        with self._lock:
            if self.state not in ("available", "waiting") or self.tip is None:
                return False
            tip = self.tip
        try:
            applied = self._applied_revision()
        except Exception:  # noqa: BLE001 - no proof, keep the existing state
            return False
        with self._lock:
            if applied != tip or self.tip != tip or self.state not in ("available", "waiting"):
                return False
            self.state, self.message, self.behind, self.tip = "current", "Update applied without restarting.", 0, None
            self.running_revision = tip
            self.target_version = self.candidate_label = self._last_attempt = self.candidate_panes = None
            self._scope = None
            return True

    def snapshot(self) -> dict:
        self._reconcile_applied()
        with self._lock:
            return self._snap()

    def _snap(self) -> dict:
        if self.state == "checking" and self._held is not None:
            return dict(self._held)  # an automatic recheck has no answer yet
        message = self.message
        if self._last_attempt and self.state in ("available", "waiting", "current", "failed", "blocked"):
            message += " " + self._last_attempt
        return {"state": self.state, "message": message, "behind": self.behind,
                "channel": self.channel, "can_update": self.state == "available" and not self._discovery_failed,
                "target_version": self.target_version, "candidate_label": self.candidate_label,
                "candidate_panes": self.candidate_panes if self.state == "available" else None,
                "running_revision": self.running_revision, "latest_revision": self.latest_revision,
                "restart_scope": self._scope if self.state == "available" else None,
                # ``behind`` is only a newer/not-newer flag here, never a count.
                "behind_known": False, "rechecking": False,
                "discovery_failed": self._discovery_failed,
                "failed_step": self._failed_step if self.state == "failed" else None,
                "failure_reason": self._failure_reason if self.state == "failed" else None}

    def _set(self, state: str, message: str, behind: int | None = None, tip: str | None = None,
             target_version: str | None = None, candidate_label: str | None = None,
             restart_scope: str | None = None, *, step: str | None = None,
             reason: str | None = None, panes: dict | None = None) -> None:
        with self._lock:
            self.state, self.message = state, message
            self._held = self._resume = self._held_tip = None
            self._failed_step, self._failure_reason = step, reason
            self._scope = restart_scope if state == "available" else None
            # A deferred apply of the same candidate must retain its badge.
            if not (target_version is None and tip is not None and tip == self.tip
                    and state in ("available", "waiting")):
                self.target_version = target_version
                self.candidate_label = candidate_label
                self.candidate_panes = panes
            if behind is not None:
                self.behind = behind
            if tip is not None or state != "available":
                self.tip = tip

    def check(self) -> dict:
        with self._lock:
            if self.state in ("checking", "updating", "restarting"):
                return self._snap()
            if self.channel != "develop":
                self.state, self.message = "blocked", (
                    "Installed updates on this channel use the release installer. "
                    "No develop update was downloaded.")
                self.behind, self.tip, self.target_version = 0, None, None
                self.running_revision = self.latest_revision = self.candidate_label = self.candidate_panes = None
                return self._snap()
            self._hold()
            self.state, self.message, self.behind, self.tip = "checking", "Checking for updates…", 0, None
            self._last_attempt = None
            self.target_version = self.candidate_label = self.candidate_panes = None
            self.running_revision = self.latest_revision = None
        try:
            with self._transaction():
                return self._check_owned()
        except OSError:
            return self._discovery_failure("Another update is in progress. Check again shortly.")
        except Exception:  # noqa: BLE001 - release the checking reservation on transaction failure
            return self._discovery_failure("Update check could not finish. Check again shortly.")

    def _hold(self) -> None:
        """With the lock held: keep the settled answer on screen while it is rechecked."""
        self._held = self._resume = self._held_tip = None
        if self.state not in ("available", "waiting", "current"):
            self._discovery_failed = False
            return
        self._held = {**self._snap(), "can_update": False, "rechecking": True}
        self._discovery_failed = False
        if self.state != "current" and self.tip:
            self._held_tip = self.tip
            self._resume = (self.state, self.message, self.behind, self.tip, self.target_version,
                            self.candidate_label, self._scope, self.running_revision,
                            self.latest_revision, self._last_attempt)

    def _discovery_failure(self, message: str) -> dict:
        """The check itself failed. A verified waiting candidate stays as it was (#5677)."""
        with self._lock:
            resume, self._held, self._resume, self._held_tip = self._resume, None, None, None
            if resume is not None and self.state == "checking":
                (self.state, self.message, self.behind, self.tip, self.target_version,
                 self.candidate_label, self._scope, self.running_revision,
                 self.latest_revision, self._last_attempt) = resume
                # The advisory no-restart verdict was not proven again, so it is
                # withdrawn: unknown scope is treated as needing a restart.
                self._scope, self._discovery_failed = None, True
                return self._snap()
        self._set("failed", message, 0, step="check")
        return self.snapshot()

    def _keep_while_busy(self, tip: str, running: str) -> bool:
        """Keep the answer about a build already proved against this running build (#10730).

        Proving it again costs the film processor time, and nothing can restart until
        the room is idle. The first idle check, and ``apply``, prove it in full."""
        with self._lock:
            held, resume = self._held, self._resume
            if (held is None or resume is None or resume[0] != "available" or held["discovery_failed"]
                    or self._held_tip != tip or resume[7] != running):
                return False
        try:
            if self._busy() is False:
                return False
        except Exception as exc:  # noqa: BLE001 - an unreadable room cannot restart either
            import update_admission
            update_admission.log_failure("update_busy_probe", exc)
        _state, message, behind, _tip, version, label, scope, *_rest = resume
        self._set("available", message, behind, tip, version, label,
                  restart_scope=scope, panes=held["candidate_panes"])
        return True

    def _check_owned(self) -> dict:
        try:
            running = self._rev(self.root)
            if not isinstance(running, str) or not re.fullmatch(r"[0-9a-f]{40}", running):
                self._set("failed", "Could not verify the running build. Check again.", 0, step="check")
                return self.snapshot()
            with self._lock:
                self.running_revision = running
            report = (manual_attempt_report(self._outcome_path, running, self._activation())
                      if self._outcome_path is not None else None)
            with self._lock:
                # A successful older manual restart is history, not a reason
                # why the current candidate is refusing verification.
                # Nor is an attempt whose requested build is the one running (#5677).
                self._last_attempt = (report["message"] if report and report["phase"] != "confirmed"
                                      and report["target"] != running else None)
            tip = self._latest()
        except Exception:  # noqa: BLE001 - allow retry after discovery failure
            return self._discovery_failure("Could not check for updates. SmoothCast will try again.")
        if tip is None:
            return self._discovery_failure(update_plain_words.CHECK_UNREACHABLE)
        if not isinstance(tip, str) or not re.fullmatch(r"[0-9a-f]{40}", tip):
            return self._discovery_failure("The update server gave an answer SmoothCast could not use. "
                                           "It will check again.")
        with self._lock:
            self.latest_revision = tip
        if tip == running:
            self._set("current", "SmoothCast is up to date.", 0)
            return self.snapshot()
        if self._keep_while_busy(tip, running):
            return self.snapshot()
        try:
            staged = self._stage(self.stage_root, tip)
        except Exception as exc:  # noqa: BLE001 - any staging failure leaves the install untouched
            # Plain words for the page; the cause goes to the log and the details panel (#5677).
            reason = update_plain_words.technical_reason(exc)
            import error_log
            error_log.log_throttled("update.stage_failed", f"Update staging failed ({reason})",
                                    code="app.update_prepare_failed")  # never raises
            self._set("failed", update_plain_words.stage_failure(exc), 1, step="prepare", reason=reason)
            return self.snapshot()
        target_version = None
        try:
            import version
            semantic = version.read_checkout_version(Path(staged) / "src" / "version.py")
            if semantic:
                target_version = f"v{semantic}+g{tip[:12]}"
        except (ImportError, OSError, TypeError, ValueError):
            target_version = None
        # Compute the "Next" identity here, off the GTK thread, so the header
        # badge never reads staged state on the main loop.
        try:
            import update_facts
            candidate_label = update_facts.candidate_label_for(self.stage_root, tip)
        except Exception:  # noqa: BLE001 - a label is display-only; never fail the check
            candidate_label = None
        try:
            panes = update_facts.candidate_panes_for(self.stage_root, tip)
        except Exception:  # noqa: BLE001 - display-only; never fail the check
            panes = None
        try:
            qualified = bool(self._qualified(tip))
        except Exception:  # noqa: BLE001 - an unavailable verdict must not advertise a ready update
            qualified = False
        if not qualified:
            self._set("waiting", "A newer build is downloaded; waiting for its safety check.",
                      1, tip, target_version, candidate_label)
            return self.snapshot()
        # The background check owns the install transaction. Do not present
        # Upgrade as actionable until the exact stage passes local checks too.
        # Apply and the detached helper still recheck against later changes.
        try:
            ready = bool(self._preflight(tip))
        except PreflightRefused as exc:
            self._set("failed", NOT_VERIFIED, 1, tip, target_version, candidate_label,
                      step="verify", reason=str(exc))
            return self.snapshot()
        except Exception:  # noqa: BLE001 - an unverifiable candidate is not ready
            ready = False
        if not ready:
            self._set("failed", NOT_VERIFIED, 1, tip, target_version, candidate_label, step="verify")
            return self.snapshot()
        # Advisory UI scope is computed only after exact candidate preflight.
        # A stale baseline or missing proof must never promise no restart.
        scope = None
        if self._classify_scope is not None:
            try:
                verdict = self._classify_scope(tip)
                if (isinstance(verdict, dict) and verdict.get("scope_for") == tip
                        and verdict.get("scope_against") == running
                        and running is not None and self._rev(self.root) == running):
                    value = verdict.get("scope")
                    reason = verdict.get("reason")
                    if value == "none" and reason in ("identical", "non_loaded_only"):
                        scope = "none"
                    elif value == "core" and reason == "loaded_path_changed":
                        scope = "core"
            except Exception:  # noqa: BLE001 - advisory proof is unavailable
                import error_log
                error_log.log_throttled("update.scope_classify",
                                        "Advisory update scope classification failed; assuming restart may be needed.",
                                        code="app.update_scope_failed")
        self._set("available", "A newer build is downloaded and ready; installing takes a moment.",
                  1, tip, target_version, candidate_label, restart_scope=scope, panes=panes)
        return self.snapshot()

    def _playback_safety(self) -> tuple[bool, bool] | None:
        """Unknown playback state cannot authorise shutdown, even if confirmed."""
        try:
            answer = self._busy()
            if not isinstance(answer, bool):  # only an explicit idle/busy answer is evidence
                return None
            playing = answer
            return playing, playing and bool(self._intent) and bool(self._preserve())
        except Exception:  # noqa: BLE001 - unknown live state must defer activation
            return None

    def apply(self, *, confirmed: bool = False) -> dict:
        if self._reconcile_applied():
            return {"ok": True, "restarted": False, "message": "Update already applied without restarting."}
        with self._lock:
            if self.channel != "develop":
                return {"ok": False, "message": "This channel updates through its release installer."}
            if self.state != "available" or not self.tip:
                if self.state == "waiting":
                    return {"ok": False, "message": "The update is waiting for its safety check."}
                return {"ok": False, "message": "No update is ready. Check for updates first."}
            if self._discovery_failed:
                return {"ok": False, "restarted": False,
                        "message": "Check for updates again before installing the downloaded build."}
            tip = self.tip
            self.state, self.message = "updating", "Verifying the update…"
        playback = self._playback_safety()
        if playback is None:
            self._set("available", "Playback state could not be verified. Retry shortly.", 1, tip)
            return {"ok": False, "message": self.message}
        playing, keep = playback
        if playing and not keep and not confirmed:
            self._set("available", "Confirm before interrupting playback.", 1, tip)
            return {"ok": False, "needs_confirmation": True,
                    "message": "Something is playing. Updating restarts SmoothCast and interrupts it."}
        try:
            if self._rev(self.root) == tip:
                self._set("current", "The requested build is already running. No restart needed.", 0)
                return {"ok": False, "message": self.message}
        except Exception:  # noqa: BLE001 - unknown running identity must not trigger restart
            self._set("failed", "Could not verify the running build. Check again.", 0)
            return {"ok": False, "message": self.message}
        try:
            qualified = bool(self._qualified(tip))
        except Exception:  # noqa: BLE001 - fail closed when the verdict cannot be refreshed
            qualified = False
        if not qualified:
            self._set("waiting", "The update is waiting for its safety check.", 1, tip)
            return {"ok": False, "message": self.message}
        try:
            ready = bool(self._preflight(tip))
        except PreflightRefused as exc:
            self._set("failed", NOT_VERIFIED, 0, step="verify", reason=str(exc))
            return {"ok": False, "message": self.message}
        except Exception:  # noqa: BLE001 - never quit for an unverifiable stage
            ready = False
        if not ready:
            self._set("failed", "The staged update could not be verified. Check again.", 0)
            return {"ok": False, "message": self.message}
        # Playback may have started while the network/probe checks ran.
        playback = self._playback_safety()
        if playback is None:
            self._set("available", "Playback state could not be verified. Retry shortly.", 1, tip)
            return {"ok": False, "message": self.message}
        playing, keep = playback
        if playing and not keep and not confirmed:
            self._set("available", "Playback started; confirm before restarting.", 1, tip)
            return {"ok": False, "needs_confirmation": True,
                    "message": "Something is playing. Updating restarts SmoothCast and interrupts it."}
        # The helper must own the cross-process lock and pass its own checks
        # before we write a restart intent or request GUI shutdown.
        previous_receipt = _read_receipt(self._outcome_path)
        started = int(time.time())
        try:
            spawned = self._spawn(tip, os.getpid())
        except Exception:  # noqa: BLE001 - helper startup failure must allow retry
            spawned = False
        if not spawned:
            phase = _report_start_failure(self._outcome_path, tip, previous_receipt, started)
            if phase == "transaction_unavailable":
                self._set("available", "Another update is finishing. Retry shortly; nothing was changed.", 1, tip)
            elif phase is not None:
                self._set("failed", _OUTCOME_LABELS[phase] + " Nothing was changed.", 0)
            else:
                self._set("failed", "The update helper did not acknowledge readiness. Nothing was changed. "
                          "Check update diagnostics and retry.", 0)
            return {"ok": False, "message": self.message}
        # A stream may start while the helper is acquiring its lock/probing.
        playback = self._playback_safety()
        if playback is None:
            cancelled = _cancel_apply(spawned)
            message = ("Playback state could not be verified. Retry shortly." if cancelled else
                       "Playback state is unknown and helper cleanup failed. Check again before restarting.")
            self._set("available" if cancelled else "failed", message, 1, tip)
            return {"ok": False, "message": self.message}
        playing, keep = playback
        if playing and not keep and not confirmed:
            cancelled = _cancel_apply(spawned)
            message = ("Playback started; retry when idle." if cancelled else
                       "Playback started; the update helper is stopping. Retry shortly.")
            self._set("available", message, 1, tip)
            return {"ok": False, "message": self.message}
        if keep:
            try:
                self._intent[0]()
            except Exception:  # noqa: BLE001 - leave GUI running; helper times out
                cancelled = _cancel_apply(spawned)
                message = ("Could not preserve playback; retry when idle." if cancelled else
                           "Could not preserve playback; the update helper is stopping. Retry shortly.")
                self._set("available", message, tip=tip)
                return {"ok": False, "needs_confirmation": True,
                        "message": "Playback could not be kept through the update. Update anyway?"}
        self._set("restarting", "Installing. Restarting controls; playback continues…" if keep
                  else "Installing. Restarting SmoothCast…", 0)
        try:
            self._quit()
        except Exception:  # noqa: BLE001 - failed shutdown must not leave an armed installer
            cancelled = _cancel_apply(spawned)
            cleared = True
            if keep:
                try:
                    self._intent[1]()
                except Exception:  # noqa: BLE001 - report failed cleanup rather than claim success
                    cleared = False
            message = ("Could not restart SmoothCast. Check again to retry." if cancelled and cleared else
                       "Could not restart SmoothCast or finish update cleanup. Check again before restarting.")
            self._set("failed", message, 0)
            return {"ok": False, "message": message}
        return {"ok": True, "restarted": True, "message": self.message}


def _cancel_apply(handle) -> bool:
    """Release a ready helper when this GUI decides to remain open."""
    cancel = getattr(handle, "cancel", None)
    if not callable(cancel):
        return True  # legacy injected spawn fakes do not own a real child
    try:
        cancel()
    except Exception:  # noqa: BLE001 - cancellation failure must not close the current GUI
        return False
    return True


APPLY_UNIT_PREFIX = "smoothcast-update-apply"
SCOPED_READY_TIMEOUT = 180.0


def _user_manager_group() -> str | None:
    """This process's cgroup path, so we only escape a session-managed scope."""
    try:
        for line in Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines():
            _hierarchy, _sep, path = line.partition(":")
            if path:
                return path
    except OSError:
        return None
    return None


def _is_linux() -> bool:
    return sys.platform.startswith("linux")


def _has_systemd_run() -> bool:
    import shutil
    return shutil.which("systemd-run") is not None


def _scoped_command(unit: str, command: list[str], *, root: Path, env: dict) -> list[str] | None:
    """Run the helper in its own transient unit so the app's exit cannot kill it.

    The desktop launcher starts the app inside a ``systemd-run --scope`` unit
    (setup/launch.py). Stopping that scope kills every process in its control
    group, including a helper spawned with only ``start_new_session`` — which is
    why pressing Upgrade stopped the app and never brought it back (#1879). Its
    own ``--unit`` gives the helper a separate control group and the user
    manager's environment, exactly as the update timer relaunches the app.
    """
    if not _is_linux() or not _has_systemd_run():
        return None
    group = _user_manager_group()
    if group is None or not group.startswith("/user.slice/"):
        return None
    # Type=notify stays activating until the helper itself has acquired its
    # transaction lock and completed its existing preflight. Merely starting
    # Python is not permission for the running GUI to exit.
    return ["systemd-run", "--user", "--collect", "--quiet", f"--unit={unit}",
            "--property=Type=notify", "--property=NotifyAccess=main",
            f"--property=TimeoutStartSec={int(SCOPED_READY_TIMEOUT)}s",
            "--property=UnsetEnvironment=PYTHONHOME",
            f"--working-directory={root}",
            f"--setenv=PYTHONPATH={env.get('PYTHONPATH', '')}", "--",
            *command, "--ready-notify"]


def _unit_active(unit: str, *, run=subprocess.run, sleep=None) -> bool:
    if sleep is None:
        import time as _time
        sleep = _time.sleep
    try:
        done = run(["systemctl", "--user", "show", "--property=ActiveState",
                    "--value", unit],
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and done.stdout.strip() == b"active"


def _stop_unit(unit: str, *, run=subprocess.run) -> None:
    try:
        done = run(["systemctl", "--user", "stop", unit], stdin=subprocess.DEVNULL,
                   capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError("could not stop update helper unit") from exc
    if done.returncode:
        raise OSError("update helper unit stop was not confirmed")


def _spawn_scoped(root: Path, command: list[str], env: dict, *, unit: str) -> ApplyHandle | bool | None:
    """None = not applicable; False = failed, never fall back into the GUI scope."""
    import time
    scoped = _scoped_command(unit, command, root=root, env=env)
    if scoped is None:
        group = _user_manager_group()
        return False if group and group.startswith("/user.slice/") else None
    try:
        child = subprocess.Popen(scoped, cwd=str(root), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True, env=env)
    except OSError:
        return False
    deadline = time.monotonic() + SCOPED_READY_TIMEOUT
    while time.monotonic() < deadline:
        result = child.poll()
        if result is not None and result != 0:
            break
        if _unit_active(unit):
            return ApplyHandle(unit=unit)
        time.sleep(0.1)
    # Once a scoped launch was attempted, a direct fallback could race an
    # already-started helper or be killed along with the GUI's cgroup.
    try:
        _stop_unit(unit)
    except OSError:
        pass
    return False


class ApplyHandle:
    """Own the detached helper until the GUI either quits or cancels it."""

    def __init__(self, process=None, *, unit: str | None = None) -> None:
        self.process = process
        self.unit = unit

    def cancel(self) -> None:
        if self.unit is not None:
            _stop_unit(self.unit)
            return
        if self.process is None or self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)


def spawn_apply(root: Path, tip: str, pid: int, *,
                code_root: Path | None = None) -> bool | ApplyHandle:
    """Run the loaded generation's helper against the stable installation."""
    root = Path(root).resolve()
    source = Path(code_root).resolve() if code_root is not None else root
    if source != root and source.parent != root / "releases":
        return False
    script = source / "setup" / "auto_update.py"
    if not script.is_file():
        return False
    if not _is_linux():
        return False  # installed updater CLI is Linux-only
    command = [sys.executable, str(script), "--installed", str(root), "--apply", tip,
               "--wait-pid", str(pid)]
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join((str(source / 'setup'), str(source / 'src')))
    env.pop('PYTHONHOME', None)
    scoped = _spawn_scoped(root, command, env,
                           unit=f"{APPLY_UNIT_PREFIX}-{os.getpid()}-{secrets.token_hex(6)}")
    if scoped is not None:
        return scoped
    import select
    reader, writer = os.pipe()
    child = None
    try:
        try:
            child = subprocess.Popen(
                [*command, "--ready-fd", str(writer)],
                cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=(writer,), env=env)
        finally:
            os.close(writer)
        readable, _, _ = select.select([reader], [], [], 180.0)
        if readable and os.read(reader, 1) == b"R" and child.poll() is None:
            return ApplyHandle(child)
        if child is not None:
            _cancel_apply(ApplyHandle(child))
        return False
    except OSError:
        if child is not None:
            _cancel_apply(ApplyHandle(child))
        return False
    finally:
        os.close(reader)
