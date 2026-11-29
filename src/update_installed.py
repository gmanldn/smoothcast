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
import subprocess
import sys
import threading
from pathlib import Path


class InstalledRunner:
    def __init__(self, root, *, stage_root, installed_rev, latest, stage, spawn_apply, busy=lambda: False,
                 preserve=lambda: False, intent=None, quit_app=lambda: None, channel: str = "develop",
                 qualified=lambda _sha: True, preflight=lambda _sha: True) -> None:
        self.root, self.stage_root, self.channel = Path(root), Path(stage_root), channel
        self._rev, self._latest, self._stage = installed_rev, latest, stage
        self._spawn, self._busy, self._preserve = spawn_apply, busy, preserve
        self._intent, self._quit, self._qualified = intent, quit_app, qualified
        self._preflight = preflight
        self._lock = threading.Lock()
        self.state, self.message, self.behind, self.tip = "idle", "Not checked yet.", 0, None

    def snapshot(self) -> dict:
        with self._lock:
            return self._snap()

    def _snap(self) -> dict:
        return {"state": self.state, "message": self.message, "behind": self.behind,
                "channel": self.channel, "can_update": self.state == "available"}

    def _set(self, state: str, message: str, behind: int | None = None, tip: str | None = None) -> None:
        with self._lock:
            self.state, self.message = state, message
            if behind is not None:
                self.behind = behind
            if tip is not None or state != "available":
                self.tip = tip

    def check(self) -> dict:
        with self._lock:
            if self.state in ("checking", "updating", "restarting"):
                return self._snap()
            self.state, self.message, self.behind, self.tip = "checking", "Checking for updates…", 0, None
        try:
            running = self._rev(self.root)
            tip = self._latest()
        except Exception:  # noqa: BLE001 - allow retry after discovery failure
            self._set("failed", "Could not check for updates. Try again.", 0)
            return self.snapshot()
        if tip is None:
            self._set("failed", "Could not reach GitHub. Check your network.", 0)
            return self.snapshot()
        if tip == running:
            self._set("current", "SmoothCast is up to date.", 0)
            return self.snapshot()
        try:
            self._stage(self.stage_root, tip)
        except Exception as exc:  # noqa: BLE001 - any staging failure leaves the install untouched
            self._set("failed", f"A newer build exists but could not be prepared: {exc}", 0)
            return self.snapshot()
        try:
            qualified = bool(self._qualified(tip))
        except Exception:  # noqa: BLE001 - an unavailable verdict must not advertise a ready update
            qualified = False
        if not qualified:
            self._set("waiting", "A newer build is downloaded; waiting for its safety check.", 1, tip)
            return self.snapshot()
        self._set("available", "A newer build is downloaded and ready; installing takes a moment.", 1, tip)
        return self.snapshot()

    def apply(self, *, confirmed: bool = False) -> dict:
        with self._lock:
            if self.state != "available" or not self.tip:
                if self.state == "waiting":
                    return {"ok": False, "message": "The update is waiting for its safety check."}
                return {"ok": False, "message": "No update is ready. Check for updates first."}
            tip = self.tip
            keep = False
            if self._busy():
                keep = bool(self._intent) and bool(self._preserve())
                if not keep and not confirmed:
                    return {"ok": False, "needs_confirmation": True,
                            "message": "Something is playing. Updating restarts SmoothCast and interrupts it."}
            self.state, self.message = "updating", "Verifying the update…"
        try:
            qualified = bool(self._qualified(tip))
        except Exception:  # noqa: BLE001 - fail closed when the verdict cannot be refreshed
            qualified = False
        if not qualified:
            self._set("waiting", "The update is waiting for its safety check.", 1, tip)
            return {"ok": False, "message": self.message}
        try:
            ready = bool(self._preflight(tip))
        except Exception:  # noqa: BLE001 - never quit for an unverifiable stage
            ready = False
        if not ready:
            self._set("failed", "The staged update could not be verified. Check again.", 0)
            return {"ok": False, "message": self.message}
        # Playback may have started while the network/probe checks ran.
        if self._busy():
            keep = bool(self._intent) and bool(self._preserve())
            if not keep and not confirmed:
                self._set("available", "Playback started; confirm before restarting.", 1, tip)
                return {"ok": False, "needs_confirmation": True,
                        "message": "Something is playing. Updating restarts SmoothCast and interrupts it."}
        else:
            keep = False
        if keep:
            try:
                self._intent[0]()
            except Exception:  # noqa: BLE001 - no intent means the stream would stop; ask instead
                self._set("available", "Could not preserve playback; confirm to update anyway.", tip=tip)
                return {"ok": False, "needs_confirmation": True,
                        "message": "Playback could not be kept through the update. Update anyway?"}
        if not self._spawn(tip, os.getpid()):
            if keep:
                self._intent[1]()
            self._set("failed", "The update could not be started. Nothing was changed.", 0)
            return {"ok": False, "message": self.message}
        self._set("restarting", "Installing. Restarting controls; playback continues…" if keep
                  else "Installing. Restarting SmoothCast…", 0)
        self._quit()
        return {"ok": True, "message": self.message}


def spawn_apply(root: Path, tip: str, pid: int) -> bool:
    """Start the detached helper in the installed copy; it waits for ``pid`` to exit before touching files."""
    script = Path(root) / "setup" / "auto_update.py"
    if not script.is_file():
        return False
    detach = ({"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True})
    try:
        subprocess.Popen([sys.executable, str(script), "--installed", str(root), "--apply", tip,
                          "--wait-pid", str(pid)], cwd=str(root), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detach)
    except OSError:
        return False
    return True
