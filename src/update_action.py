"""One-click update: fetch, fast-forward, then restart (#711). GTK-free.

``UpdateRunner`` owns a small state machine shared by the GTK front page and the
web room. It never rewrites history: it fast-forwards a clean checkout that is on
the configured channel branch, optionally only to a signature-verified commit,
and refuses while playback is mid-handoff unless the caller confirms.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

CHANNELS = ("develop", "main")
STATES = ("idle", "checking", "current", "blocked", "available", "updating", "restarting", "failed")


def _git(repo: Path, args: list[str], timeout: int = 30) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


# A transient state that outlives its work (an exception, a dead worker, a quit that never
# happened) would disable every later click for good. These bounds turn it into "failed".
STATE_DEADLINES = {"checking": 180.0, "updating": 420.0, "restarting": 120.0}
STALE_MESSAGES = {
    "checking": "The update check did not finish. Check again.",
    "updating": "The update did not finish. Nothing was lost; check again.",
    "restarting": "SmoothCast did not restart after updating. Please reopen it.",
}

MSI_UPDATE_MESSAGE = "This installed copy updates by installing a newer SmoothCast installer."


def frozen_runner(channel: str):
    """An inert runner for a frozen (MSI/PyInstaller) build, else None. A nested ``.git`` or an
    unusual working directory must never re-enable the source updater (#533)."""
    import update_control
    if update_control.is_installed_build():
        return UnavailableRunner(channel, MSI_UPDATE_MESSAGE)
    return None


def spawn_relaunch(root: Path, delay: float = 3.0) -> bool:
    """Start a detached launcher that waits for this process to exit, then runs ``sc.py``."""
    script = Path(root) / "sc.py"
    if not script.is_file():
        return False
    try:
        subprocess.Popen(
            ["sh", "-c", f'sleep {float(delay):g}; exec "$0" "$1"', sys.executable, str(script)],
            cwd=root, start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


def spawn_bounce(source: Path, *, handoff: bool, delay: float = 0.0) -> bool:
    """Run the source checkout's ``bounce.py`` detached. It refreshes the installed copy and
    restarts it; with ``handoff`` it also quits the running primary cooperatively, so a
    qualified live stream is re-adopted instead of stopped (#626)."""
    script = Path(source) / "bounce.py"
    if not script.is_file():
        return False
    args = ["--local", "--restart"] if handoff else ["--local"]
    try:
        subprocess.Popen(
            ["sh", "-c", f'sleep {float(delay):g}; exec "$0" "$@"', sys.executable, str(script), *args],
            cwd=source, start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


class UnavailableRunner:
    """An installed updater that could not be initialised; never use Git here."""

    def __init__(self, channel: str, message: str) -> None:
        self.channel = channel
        self.message = message

    def snapshot(self) -> dict:
        return {"state": "blocked", "message": self.message, "behind": 0,
                "channel": self.channel, "can_update": False, "target_version": None,
                "candidate_label": None}

    def check(self) -> dict:
        return self.snapshot()

    def apply(self, *, confirmed: bool = False) -> dict:
        return {"ok": False, "message": self.message}


class UpdateRunner:
    def __init__(self, repo, *, channel: str = "develop", verify: bool = False,
                 busy=lambda: False, quit_app=lambda: None, relaunch=None, git=_git,
                 preserve=lambda: False, intent=None, bounce=None) -> None:
        self.repo = Path(repo)
        self.channel = channel if channel in CHANNELS else "develop"
        self.verify = verify
        self._busy, self._quit, self._git = busy, quit_app, git
        # preserve(): the live stream can survive a restart (qualified direct/HLS handoff).
        # intent: (write, clear) callables for the one-use restart intent (#626).
        self._preserve, self._intent = preserve, intent
        # bounce(handoff, delay): installed copy; ``repo`` is its recorded source checkout and
        # bounce.py there does the install refresh, cooperative quit and relaunch.
        self._bounce = bounce
        self._relaunch = relaunch or (lambda: spawn_relaunch(self.repo))
        self._lock = threading.Lock()
        self.state, self.message, self.behind = "idle", "Not checked yet.", 0
        self.target_version: str | None = None
        self.dirty_files: list[str] = []   # tracked edits behind a dirty-checkout block (#2889)
        self._since = time.monotonic()

    def snapshot(self) -> dict:
        with self._lock:
            return self.snapshot_unlocked()

    def _expire_locked(self) -> None:
        """Turn a transient state that outlived its deadline into "failed" (caller holds the lock)."""
        limit = STATE_DEADLINES.get(self.state)
        if limit is not None and time.monotonic() - getattr(self, "_since", 0.0) > limit:
            self.message = STALE_MESSAGES[self.state]
            self.state, self.target_version, self._since = "failed", None, time.monotonic()

    def _set(self, state: str, message: str, behind: int | None = None,
             target_version: str | None = None) -> None:
        with self._lock:
            self.state, self.message = state, message
            self._since = time.monotonic()
            self.target_version = target_version
            if behind is not None:
                self.behind = behind

    def _eligible(self) -> tuple[str, str] | None:
        """None when the checkout may be updated, else (state, plain-words reason).

        "current" is a benign non-source install; "blocked" is something the owner can fix.
        """
        import update_control
        if update_control.is_installed_build():  # defence in depth: never run git for a frozen build
            return "current", MSI_UPDATE_MESSAGE
        g = lambda *a: self._git(self.repo, list(a))  # noqa: E731
        self.dirty_files = []
        if self._git is _git and shutil.which("git") is None:
            return "failed", "Git is not installed or not on PATH, so SmoothCast cannot update itself. Install Git, then check again."
        if g("rev-parse", "--is-inside-work-tree") != "true":
            return "current", "This install is not a source checkout, so it updates through its installer."
        branch = g("rev-parse", "--abbrev-ref", "HEAD")
        if branch != self.channel:
            now = f" (it is on '{branch}')" if branch and branch != "HEAD" else " (it is on a detached commit)"
            return "blocked", (f"This checkout is not on the {self.channel} branch{now}, so it was not updated. "
                               f"Run 'git switch {self.channel}' in {self.repo}, then check again.")
        # Untracked files never block a fast-forward that does not touch them; if one collides the
        # merge itself refuses and reports it, so only tracked edits count as "local changes".
        dirty = g("status", "--porcelain")
        if dirty is None or any(not ln.startswith("??") for ln in dirty.splitlines() if ln.strip()):
            names = [ln.split(None, 1)[-1] for ln in (dirty or "").splitlines()
                     if ln.strip() and not ln.startswith("??")]
            shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            what = f" ({shown})" if shown else ""
            self.dirty_files = names
            return "blocked", ("This checkout has local changes, so it was left alone" + what +
                               f". Commit them, or run 'git stash' in {self.repo}, then check again.")
        return None

    def check(self) -> dict:
        try:
            return self._check()
        except Exception:  # noqa: BLE001 - never leave "checking" behind: it disables every later click
            self._set("failed", "The update check hit an unexpected error. Check again.")
            return self.snapshot()

    def _check(self) -> dict:
        with self._lock:
            self._expire_locked()
            if self.state in ("updating", "restarting"):
                return self.snapshot_unlocked()
            if self.state == "checking":
                return self.snapshot_unlocked()
            # Claim the check before releasing the lock. Otherwise two GTK/web
            # callers can both pass the guard and issue overlapping fetches.
            self.state, self.message, self.behind = "checking", "Checking for updates…", 0
            self._since = time.monotonic()
            self.target_version = None
        blocked = self._eligible()
        if blocked:
            self._set(blocked[0], blocked[1], 0)
            return self.snapshot()
        if self._git(self.repo, ["fetch", "--quiet", "origin", self.channel], ) is None:
            self._set("failed", "Could not reach the update server. Check your network.")
            return self.snapshot()
        count = self._git(self.repo, ["rev-list", "--count", f"HEAD..origin/{self.channel}"])
        if count is None or not count.isdigit():
            self._set("failed", "Could not confirm which build is latest. Check again before updating.")
            return self.snapshot()
        behind = int(count)
        ahead = self._git(self.repo, ["rev-list", "--count", f"origin/{self.channel}..HEAD"])
        if behind and ahead is not None and ahead.isdigit() and int(ahead):
            self._set("blocked", f"This checkout has {ahead} local commit{'' if ahead == '1' else 's'} that "
                      f"{self.channel} does not have, so it cannot fast-forward and was left alone. Push or move "
                      f"them to another branch, then check again.", 0)
            return self.snapshot()
        if behind:
            revision = self._git(self.repo, ["rev-parse", f"origin/{self.channel}"])
            source = (self._git(self.repo, ["show", f"{revision}:src/version.py"])
                      if revision and len(revision) in (40, 64) else None)
            candidate = None
            if source and revision:
                try:
                    import version
                    semantic = version.parse_version_text(source)
                    if semantic:
                        candidate = f"v{semantic}+g{revision[:12]}"
                except (ImportError, OSError, ValueError):
                    candidate = None
            self._set("available", f"{behind} newer change{'' if behind == 1 else 's'} ready to install.",
                      behind, candidate)
        else:
            self._set("current", "SmoothCast is up to date.", 0)
        return self.snapshot()

    def snapshot_unlocked(self) -> dict:
        self._expire_locked()
        return {"state": self.state, "message": self.message, "behind": self.behind,
                "channel": self.channel, "can_update": self.state == "available",
                "target_version": self.target_version, "candidate_label": None,
                "can_stash": self.state == "blocked" and bool(self.dirty_files),
                "dirty_files": list(self.dirty_files) if self.state == "blocked" else []}

    def stash_and_update(self, *, confirmed: bool = False, play_confirmed: bool = False) -> dict:
        """Dirty-checkout only (#2889): stash tracked edits, run the normal update, restore on failure.

        Offered only when the last check was blocked by tracked local changes; a wrong branch or
        diverged commits stay manual. Edits are stashed, never discarded.
        """
        with self._lock:
            self._expire_locked()
            files = list(self.dirty_files) if self.state == "blocked" else []
        if not files:
            return {"ok": False, "message": "There are no local changes to stash. Check for updates first."}
        if not confirmed:
            return {"ok": False, "needs_stash_confirmation": True, "files": files,
                    "message": "These local changes will be stashed (kept, not discarded) so SmoothCast can update: "
                               + ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")}
        try:
            return self._stash_and_update(files, play_confirmed)
        except Exception:  # noqa: BLE001 - never strand the user's edits in a stash silently
            self._restore_stash()
            self._set("failed", "The update hit an unexpected error. Your changes were restored; check again.")
            return {"ok": False, "message": self.message}

    def _stash_ref(self) -> str | None:
        return self._git(self.repo, ["rev-parse", "-q", "--verify", "refs/stash"])

    def _restore_stash(self) -> bool:
        if not getattr(self, "_stashed", False):
            return True
        ok = self._git(self.repo, ["stash", "pop", "--quiet"], 60) is not None
        self._stashed = not ok
        return ok

    def _stash_and_update(self, files: list[str], play_confirmed: bool) -> dict:
        before = self._stash_ref()
        message = "SmoothCast update: local changes stashed " + time.strftime("%Y-%m-%d %H:%M:%S")
        # Tracked changes only (the default): untracked files never block a fast-forward.
        if self._git(self.repo, ["stash", "push", "-m", message], 60) is None or self._stash_ref() in (None, before):
            self._set("blocked", "Your local changes could not be stashed, so nothing was changed. "
                      f"Run 'git stash' in {self.repo} yourself, then check again.", 0)
            return {"ok": False, "message": self.message}
        self._stashed = True
        snap = self.check()
        if snap["state"] != "available":
            restored = self._restore_stash()
            note = " Your changes were restored." if restored else (
                f" Your changes are saved in 'git stash' in {self.repo}.")
            self._set("blocked" if snap["state"] == "blocked" else snap["state"], snap["message"] + note, 0)
            return {"ok": False, "message": self.message}
        out = self.apply(confirmed=play_confirmed)
        if out.get("ok"):
            self._stashed = False
            return {"ok": True, "message": out["message"] + f" Your changes are kept in 'git stash' ({', '.join(files[:3])}).",
                    "stashed": files}
        restored = self._restore_stash()
        if out.get("needs_confirmation"):   # nothing applied yet: put state back so the user can retry
            self._set("blocked", "This checkout has local changes, so it was left alone (" + ", ".join(files[:5]) + ").", 0)
            self.dirty_files = files
        else:
            self._set("failed", out["message"] + (" Your changes were restored." if restored else
                      f" Your changes are saved in 'git stash' in {self.repo}."), 0)
        out["message"] = self.message
        return out

    def apply(self, *, confirmed: bool = False) -> dict:
        return {"ok": False, "message": self.message}


class UpdateRunner:
    def __init__(self, repo, *, channel: str = "develop", verify: bool = False,
                 busy=lambda: False, quit_app=lambda: None, relaunch=None, git=_git,
                 preserve=lambda: False, intent=None, bounce=None) -> None:
        self.repo = Path(repo)
        self.channel = channel if channel in CHANNELS else "develop"
        self.verify = verify
        self._busy, self._quit, self._git = busy, quit_app, git
        # preserve(): the live stream can survive a restart (qualified direct/HLS handoff).
        # intent: (write, clear) callables for the one-use restart intent (#626).
        self._preserve, self._intent = preserve, intent
        # bounce(handoff, delay): installed copy; ``repo`` is its recorded source checkout and
        # bounce.py there does the install refresh, cooperative quit and relaunch.
        self._bounce = bounce
        self._relaunch = relaunch or (lambda: spawn_relaunch(self.repo))
        self._lock = threading.Lock()
        self.state, self.message, self.behind = "idle", "Not checked yet.", 0
        self.target_version: str | None = None
        self.dirty_files: list[str] = []   # tracked edits behind a dirty-checkout block (#2889)
        self._since = time.monotonic()

    def snapshot(self) -> dict:
        with self._lock:
            return self.snapshot_unlocked()

    def _expire_locked(self) -> None:
        """Turn a transient state that outlived its deadline into "failed" (caller holds the lock)."""
        limit = STATE_DEADLINES.get(self.state)
        if limit is not None and time.monotonic() - getattr(self, "_since", 0.0) > limit:
            self.message = STALE_MESSAGES[self.state]
            self.state, self.target_version, self._since = "failed", None, time.monotonic()

    def _set(self, state: str, message: str, behind: int | None = None,
             target_version: str | None = None) -> None:
        with self._lock:
            self.state, self.message = state, message
            self._since = time.monotonic()
            self.target_version = target_version
            if behind is not None:
                self.behind = behind

    def _eligible(self) -> tuple[str, str] | None:
        """None when the checkout may be updated, else (state, plain-words reason).

        "current" is a benign non-source install; "blocked" is something the owner can fix.
        """
        import update_control
        if update_control.is_installed_build():  # defence in depth: never run git for a frozen build
            return "current", MSI_UPDATE_MESSAGE
        g = lambda *a: self._git(self.repo, list(a))  # noqa: E731
        self.dirty_files = []
        if self._git is _git and shutil.which("git") is None:
            return "failed", "Git is not installed or not on PATH, so SmoothCast cannot update itself. Install Git, then check again."
        if g("rev-parse", "--is-inside-work-tree") != "true":
            return "current", "This install is not a source checkout, so it updates through its installer."
        branch = g("rev-parse", "--abbrev-ref", "HEAD")
        if branch != self.channel:
            now = f" (it is on '{branch}')" if branch and branch != "HEAD" else " (it is on a detached commit)"
            return "blocked", (f"This checkout is not on the {self.channel} branch{now}, so it was not updated. "
                               f"Run 'git switch {self.channel}' in {self.repo}, then check again.")
        # Untracked files never block a fast-forward that does not touch them; if one collides the
        # merge itself refuses and reports it, so only tracked edits count as "local changes".
        dirty = g("status", "--porcelain")
        if dirty is None or any(not ln.startswith("??") for ln in dirty.splitlines() if ln.strip()):
            names = [ln.split(None, 1)[-1] for ln in (dirty or "").splitlines()
                     if ln.strip() and not ln.startswith("??")]
            shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            what = f" ({shown})" if shown else ""
            self.dirty_files = names
            return "blocked", ("This checkout has local changes, so it was left alone" + what +
                               f". Commit them, or run 'git stash' in {self.repo}, then check again.")
        return None

    def check(self) -> dict:
        try:
            return self._check()
        except Exception:  # noqa: BLE001 - never leave "checking" behind: it disables every later click
            self._set("failed", "The update check hit an unexpected error. Check again.")
            return self.snapshot()

    def _check(self) -> dict:
        with self._lock:
            self._expire_locked()
            if self.state in ("updating", "restarting"):
                return self.snapshot_unlocked()
            if self.state == "checking":
                return self.snapshot_unlocked()
            # Claim the check before releasing the lock. Otherwise two GTK/web
            # callers can both pass the guard and issue overlapping fetches.
            self.state, self.message, self.behind = "checking", "Checking for updates…", 0
            self._since = time.monotonic()
            self.target_version = None
        blocked = self._eligible()
        if blocked:
            self._set(blocked[0], blocked[1], 0)
            return self.snapshot()
        if self._git(self.repo, ["fetch", "--quiet", "origin", self.channel], ) is None:
            self._set("failed", "Could not reach the update server. Check your network.")
            return self.snapshot()
        count = self._git(self.repo, ["rev-list", "--count", f"HEAD..origin/{self.channel}"])
        if count is None or not count.isdigit():
            self._set("failed", "Could not confirm which build is latest. Check again before updating.")
            return self.snapshot()
        behind = int(count)
        ahead = self._git(self.repo, ["rev-list", "--count", f"origin/{self.channel}..HEAD"])
        if behind and ahead is not None and ahead.isdigit() and int(ahead):
            self._set("blocked", f"This checkout has {ahead} local commit{'' if ahead == '1' else 's'} that "
                      f"{self.channel} does not have, so it cannot fast-forward and was left alone. Push or move "
                      f"them to another branch, then check again.", 0)
            return self.snapshot()
        if behind:
            revision = self._git(self.repo, ["rev-parse", f"origin/{self.channel}"])
            source = (self._git(self.repo, ["show", f"{revision}:src/version.py"])
                      if revision and len(revision) in (40, 64) else None)
            candidate = None
            if source and revision:
                try:
                    import version
                    semantic = version.parse_version_text(source)
                    if semantic:
                        candidate = f"v{semantic}+g{revision[:12]}"
                except (ImportError, OSError, ValueError):
                    candidate = None
            self._set("available", f"{behind} newer change{'' if behind == 1 else 's'} ready to install.",
                      behind, candidate)
        else:
            self._set("current", "SmoothCast is up to date.", 0)
        return self.snapshot()

    def snapshot_unlocked(self) -> dict:
        self._expire_locked()
        return {"state": self.state, "message": self.message, "behind": self.behind,
                "channel": self.channel, "can_update": self.state == "available",
                "target_version": self.target_version, "candidate_label": None,
                "can_stash": self.state == "blocked" and bool(self.dirty_files),
                "dirty_files": list(self.dirty_files) if self.state == "blocked" else []}

    def stash_and_update(self, *, confirmed: bool = False, play_confirmed: bool = False) -> dict:
        """Dirty-checkout only (#2889): stash tracked edits, run the normal update, restore on failure.

        Offered only when the last check was blocked by tracked local changes; a wrong branch or
        diverged commits stay manual. Edits are stashed, never discarded.
        """
        with self._lock:
            self._expire_locked()
            files = list(self.dirty_files) if self.state == "blocked" else []
        if not files:
            return {"ok": False, "message": "There are no local changes to stash. Check for updates first."}
        if not confirmed:
            return {"ok": False, "needs_stash_confirmation": True, "files": files,
                    "message": "These local changes will be stashed (kept, not discarded) so SmoothCast can update: "
                               + ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")}
        try:
            return self._stash_and_update(files, play_confirmed)
        except Exception:  # noqa: BLE001 - never strand the user's edits in a stash silently
            self._restore_stash()
            self._set("failed", "The update hit an unexpected error. Your changes were restored; check again.")
            return {"ok": False, "message": self.message}

    def _stash_ref(self) -> str | None:
        return self._git(self.repo, ["rev-parse", "-q", "--verify", "refs/stash"])

    def _restore_stash(self) -> bool:
        if not getattr(self, "_stashed", False):
            return True
        ok = self._git(self.repo, ["stash", "pop", "--quiet"], 60) is not None
        self._stashed = not ok
        return ok

    def _stash_and_update(self, files: list[str], play_confirmed: bool) -> dict:
        before = self._stash_ref()
        message = "SmoothCast update: local changes stashed " + time.strftime("%Y-%m-%d %H:%M:%S")
        # Tracked changes only (the default): untracked files never block a fast-forward.
        if self._git(self.repo, ["stash", "push", "-m", message], 60) is None or self._stash_ref() in (None, before):
            self._set("blocked", "Your local changes could not be stashed, so nothing was changed. "
                      f"Run 'git stash' in {self.repo} yourself, then check again.", 0)
            return {"ok": False, "message": self.message}
        self._stashed = True
        snap = self.check()
        if snap["state"] != "available":
            restored = self._restore_stash()
            note = " Your changes were restored." if restored else (
                f" Your changes are saved in 'git stash' in {self.repo}.")
            self._set("blocked" if snap["state"] == "blocked" else snap["state"], snap["message"] + note, 0)
            return {"ok": False, "message": self.message}
        out = self.apply(confirmed=play_confirmed)
        if out.get("ok"):
            self._stashed = False
            return {"ok": True, "message": out["message"] + f" Your changes are kept in 'git stash' ({', '.join(files[:3])}).",
                    "stashed": files}
        restored = self._restore_stash()
        if out.get("needs_confirmation"):   # nothing applied yet: put state back so the user can retry
            self._set("blocked", "This checkout has local changes, so it was left alone (" + ", ".join(files[:5]) + ").", 0)
            self.dirty_files = files
        else:
            self._set("failed", out["message"] + (" Your changes were restored." if restored else
                      f" Your changes are saved in 'git stash' in {self.repo}."), 0)
        out["message"] = self.message
        return out

    def _check_after_stash(self) -> dict:
        saved = self.dirty_files
        snap = self.check()
        if snap["state"] == "blocked":
            self.dirty_files = saved if not saved else []
        return snap

    def apply(self, *, confirmed: bool = False) -> dict:
        try:
            return self._apply(confirmed)
        except Exception:  # noqa: BLE001 - never leave "updating"/"restarting" behind
            self._set("failed", "The update hit an unexpected error. Nothing was lost; check again.")
            return {"ok": False, "message": self.message}

    def _apply(self, confirmed: bool) -> dict:
        with self._lock:
            self._expire_locked()
            if self.state != "available":
                return {"ok": False, "message": "No update is ready. Check for updates first."}
            keep = False
            if self._busy():
                keep = bool(self._intent or self._bounce) and bool(self._preserve())
                if keep:
                    pass
                elif self._bounce:
                    return {"ok": False, "message": "Playback can't be kept through an update. "
                            "Stop it, then update."}
                elif not confirmed:
                    return {"ok": False, "needs_confirmation": True,
                            "message": "Something is playing. Updating restarts SmoothCast and interrupts it."}
            self.state, self.message = "updating", "Installing the update…"
            self._since = time.monotonic()
        if self.verify:
            import update_control
            head = self._git(self.repo, ["rev-parse", f"origin/{self.channel}"])
            if not head or not update_control._signature_ok(self.repo, head, 15):
                self._set("failed", "The update is not signed by a trusted key, so it was not installed.")
                return {"ok": False, "message": self.message}
        if self._git(self.repo, ["merge", "--ff-only", f"origin/{self.channel}"], 60) is None:
            self._set("failed", "The update could not be applied cleanly (a local file or commit is in the way). Nothing was changed; resolve it in the checkout, then check again.")
            return {"ok": False, "message": self.message}
        if keep and not self._bounce:
            try:
                self._intent[0]()
            except Exception:  # noqa: BLE001 - no intent means the stream would stop; fall back to asking
                keep = False
        self._set("restarting", "Updated. Restarting controls; playback continues…" if keep
                  else "Updated. Restarting SmoothCast…", 0)
        started = (self._bounce(keep, 0.0 if keep else 5.0) if self._bounce else self._relaunch())
        if not started:
            if keep and not self._bounce:
                self._intent[1]()
            self._set("failed", "Updated, but SmoothCast could not restart itself. Please reopen it.")
            return {"ok": False, "message": self.message}
        if not (keep and self._bounce):   # bounce.py quits the primary itself on a handoff
            self._quit()
        return {"ok": True, "message": self.message}
