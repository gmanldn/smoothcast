"""Self-update core for an installed node: check every ~10 min, stage, then flip when safe (#626/#579).

Everything here is independent of any working directory: the installed revision comes from the
install's own marker, the latest from ``git ls-remote`` and the candidate from a fresh clone, so a
dirty or missing source checkout never blocks an update. Nothing in this module writes the live
install. ``stage_candidate`` only fills ``<stage_root>/<sha12>``; the flip itself is done by
``bounce.py`` through the existing cooperative handoff.

Trust rule (owner decision, 2026-11-28): a candidate is accepted when it is the exact SHA that
``ls-remote`` returned from the official HTTPS origin and the clone's HEAD equals it. A signature,
when present, is still checked and a *bad* one rejects; an unsigned one is accepted under this rule.
"""
from __future__ import annotations

import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

ORIGIN = "https://github.com/gmanldn/smoothcast.git"
BRANCH = "refs/heads/develop"
INTERVAL_S = 600.0
JITTER_S = 60.0
MAX_BACKOFF_S = 3600.0
QUIET_S = 120.0          # an upload/transfer file touched this recently means "in flight"
KEEP_STAGED = 2
_SHA = re.compile(r"[0-9a-f]{40}")
_TRANSFER_GLOBS = ("*.partial", ".*.upload.tmp")


class StageError(RuntimeError):
    pass


def next_delay(failures: int = 0, rng=random.random) -> float:
    """Seconds until the next check: 10 min plus jitter, doubling per consecutive failure (capped)."""
    base = min(INTERVAL_S * (2 ** min(max(failures, 0), 4)), MAX_BACKOFF_S)
    return base + rng() * JITTER_S


def _git(*args: str, cwd: Path | None = None, timeout: float = 30.0, run=subprocess.run) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", LC_ALL="C")
    cmd = ["git", *(("-C", str(cwd)) if cwd else ()), *args]
    done = run(cmd, capture_output=True, text=True, timeout=timeout, env=env,
               stdin=subprocess.DEVNULL, check=True)
    return done.stdout.strip()


def latest_tip(*, origin: str = ORIGIN, run=subprocess.run) -> str | None:
    """Exact develop tip from the official origin, or None (offline, odd answer, timeout)."""
    try:
        line = _git("ls-remote", "--exit-code", origin, BRANCH, timeout=10.0, run=run)
    except (OSError, subprocess.SubprocessError):
        return None
    tip, sep, ref = line.partition("\t")
    return tip if sep and ref == BRANCH and _SHA.fullmatch(tip) else None


def stage_candidate(stage_root: Path, tip: str, *, origin: str = ORIGIN, run=subprocess.run) -> Path:
    """Clone develop at exactly ``tip`` into ``stage_root/<sha12>`` (reused when already staged).

    Raises StageError on any mismatch; the live install and earlier stages are never touched.
    """
    if origin != ORIGIN or not _SHA.fullmatch(tip or ""):
        raise StageError("candidate is not an exact commit from the official origin")
    final = Path(stage_root) / tip[:12]
    try:
        if final.is_dir() and _git("rev-parse", "HEAD", cwd=final, timeout=10.0, run=run) == tip:
            return final
    except (OSError, subprocess.SubprocessError):
        shutil.rmtree(final, ignore_errors=True)
    Path(stage_root).mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=".stage-", dir=stage_root))
    try:
        work = scratch / "src"
        _git("clone", "--quiet", "--single-branch", "--branch", "develop", origin, str(work),
             timeout=300.0, run=run)
        if _git("rev-parse", "HEAD", cwd=work, timeout=10.0, run=run) != tip:
            raise StageError("develop advanced during download; will retry next cycle")
        _verify_signature_if_present(work, tip, run)
        _git("-c", "core.hooksPath=/dev/null", "reset", "--hard", tip, cwd=work, timeout=60.0, run=run)
        if final.exists():
            shutil.rmtree(final, ignore_errors=True)
        os.replace(work, final)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StageError(f"staging failed: {type(exc).__name__}") from exc
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    prune(stage_root)
    return final


def _verify_signature_if_present(work: Path, tip: str, run) -> None:
    """Unsigned is accepted by the pinned-SHA rule; a signature that is present and BAD is not."""
    status = _git("log", "-1", "--format=%G?", tip, cwd=work, timeout=10.0, run=run)
    if status in ("B", "R"):    # B bad signature, R revoked key
        raise StageError("candidate has a bad signature; refusing")


def prune(stage_root: Path, keep: int = KEEP_STAGED) -> None:
    """Keep the newest ``keep`` staged builds (bounded disk use)."""
    try:
        dirs = sorted((p for p in Path(stage_root).iterdir() if p.is_dir() and not p.name.startswith(".")),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for old in dirs[keep:]:
        shutil.rmtree(old, ignore_errors=True)


def transfers_busy(roots, *, now: float | None = None, quiet_s: float = QUIET_S) -> bool | None:
    """True when an upload/transfer file was touched within ``quiet_s``; None when unreadable (treat as busy)."""
    now = time.time() if now is None else now
    try:
        for root in roots:
            root = Path(root)
            if not root.is_dir():
                continue
            for pattern in _TRANSFER_GLOBS:
                for path in root.glob(pattern):
                    if now - path.stat().st_mtime < quiet_s:
                        return True
    except OSError:
        return None
    return False


def decide_flip(*, installed: bool, enabled: bool, running_commit: str | None, staged_commit: str | None,
                primaries: int, playback: bool, handoff_ok: bool,
                transfers: bool | None) -> tuple[str, str]:
    """Pure gate: (action, message). Actions: none | wait | start | flip. Unknown facts fail closed."""
    if not installed:
        return "none", "Not an installed build; it updates through its checkout."
    if not enabled:
        return "none", "Automatic updates are off."
    if not staged_commit:
        return "none", "No newer build is staged."
    if staged_commit == running_commit:
        return "none", "Already running the staged build."
    if transfers is not False:
        return "wait", "Update staged; waiting for uploads or mesh transfers to finish."
    if primaries == 0:
        return ("wait", "Update staged; playback state is unknown.") if playback else (
            "start", f"Installing {staged_commit[:12]}; nothing is running.")
    if primaries != 1:
        return "wait", "Update staged; more than one SmoothCast is running."
    if playback and not handoff_ok:
        return "wait", "Update staged; waiting for the playback session to finish."
    return "flip", f"Switching to {staged_commit[:12]}; playback is preserved."


# ---- one automatic cycle -------------------------------------------------------------------

def run_once(installed: Path, *, stage_root: Path, facts, flip, apply, enabled: bool = True,
             tip_fn=latest_tip, stage_fn=stage_candidate, log=print) -> str:
    """Check, stage and (only when the gate allows) switch. Returns the action taken.

    ``facts(installed)`` -> dict(running_commit, primaries, playback, handoff_ok, transfers);
    ``flip(stage, tip)`` hands the running primary off and installs; ``apply(stage, tip)`` installs
    when nothing is running. Every failure is a quiet "none": the running node is never touched.
    """
    if (Path(installed) / ".git").exists():
        log("SmoothCast update: this is a source checkout, not an installed node; skipped.")
        return "none"
    f = facts(Path(installed))
    tip = tip_fn()
    if tip is None:
        return "none"                      # offline: nothing to do, try again next cycle
    if tip == f.get("running_commit"):
        return "none"
    try:
        stage = stage_fn(Path(stage_root), tip)
    except StageError as exc:
        log(f"SmoothCast update: {exc}")
        return "none"
    action, message = decide_flip(
        installed=True, enabled=enabled, staged_commit=tip, running_commit=f.get("running_commit"),
        primaries=f.get("primaries", 1), playback=bool(f.get("playback", True)),
        handoff_ok=bool(f.get("handoff_ok", False)), transfers=f.get("transfers"))
    log(f"SmoothCast update: {message}")
    if action == "flip":
        return "flip" if flip(stage, tip) else "wait"
    if action == "start":
        return "start" if apply(stage, tip) else "wait"
    return action
