"""Dispatch cold-start checks through the installed remote updater (#1695)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

# Boot budget (#3003): the cold-start update check may delay a launch by at most
# this long. Expiry never kills the updater (its stage/switch steps are
# transactional and a large download must be able to finish); it is left running
# detached, exactly like the timer-driven updater, and the installed build starts.
DEFAULT_BUDGET_S = 20.0
BUDGET_ENV = "SMOOTHCAST_BOOT_UPDATE_BUDGET_S"
STATUS_NAME = "boot-update-status.json"
MAX_REASON_CHARS = 200

# Launcher-injected state that must never reach the installed updater. The
# invoking checkout contributes its import path (`PYTHONPATH`/`PYTHONHOME`/
# `VIRTUAL_ENV`) and a launch-source hint; the launcher also passes one-use
# activation/handoff markers and an announced develop tip. Dropping all of
# them keeps installed candidate selection and update success independent of
# whatever checkout (or injected environment) started this process: the
# installed updater resolves and qualifies its own candidate from the official
# remote. `GIT_*` is filtered separately so a surrounding repository's
# configuration can never leak in.
_DROPPED_ENV = frozenset({
    "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV",
    "SMOOTHCAST_LAUNCH_SOURCE", "SMOOTHCAST_HANDOFF", "SMOOTHCAST_UPDATE_APPLIED",
    "SMOOTHCAST_LATEST_DEVELOP_TIP", "SMOOTHCAST_ACTIVATION_READY",
})


def _installed_env(setup: Path, source: Path) -> dict:
    """Minimal environment for the installed updater: no invoking-checkout state."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") and key not in _DROPPED_ENV}
    env["PYTHONPATH"] = os.pathsep.join((str(setup), str(source)))
    return env


def budget_seconds(environ=None) -> float:
    """Boot budget in seconds: ``DEFAULT_BUDGET_S`` unless a sane 1..600 s override is set."""
    raw = (os.environ if environ is None else environ).get(BUDGET_ENV)
    try:
        value = float(raw) if raw else DEFAULT_BUDGET_S
    except ValueError:
        return DEFAULT_BUDGET_S
    return value if 1.0 <= value <= 600.0 else DEFAULT_BUDGET_S


def status_path() -> Path | None:
    try:
        # This launcher runs in the system interpreter, before src is on
        # sys.path. Load the canonical path helper without importing app code.
        spec = importlib.util.spec_from_file_location(
            "_smoothcast_boot_paths", Path(__file__).resolve().parents[1] / "src" / "paths.py")
        if spec is None or spec.loader is None:
            return None
        paths = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(paths)
        return paths.cache_dir() / STATUS_NAME
    except Exception:  # noqa: BLE001 - status is advisory and must never block a launch
        return None


def record_status(state: str, reason: str = "") -> None:
    """Best-effort, atomic, size-bounded record of the last boot check for the UI."""
    path = status_path()
    if path is None:
        return
    payload = {"state": state, "reason": " ".join(str(reason).split())[:MAX_REASON_CHARS],
               "at": int(time.time())}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".boot-status-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(name, path)
        except BaseException:
            try:
                os.unlink(name)
            except OSError:
                pass
            raise
    except (OSError, ValueError):
        pass


def _self_repair(installed: Path, python: Path | None, env: dict) -> str | None:
    """Restore a broken updater from the same verified installed revision; never raises."""
    if python is None:
        return None
    try:
        import updater_repair

        reason = updater_repair.repair(installed)
    except Exception as exc:  # noqa: BLE001 - repair is best effort and must never block a launch
        detail = exc.name if isinstance(exc, ModuleNotFoundError) else type(exc).__name__
        reason = f"installed updater repair unavailable ({detail or type(exc).__name__})"
    if reason:
        print(f"SmoothCast: {reason}", file=sys.stderr, flush=True)
        record_status("repaired" if "repaired from" in reason else "kept", reason)
    return reason


def _spawn(argv: list, env: dict, *, installed: Path):
    """Start the installed updater in its own session so it can outlive a budget expiry."""
    return subprocess.Popen(argv, env=env, cwd=str(installed),
                            stdin=subprocess.DEVNULL, start_new_session=True)


def _keep_current(reason: str) -> int:
    """Fail safe: report why no update ran, point at the fix, keep the running build."""
    record_status("kept", reason)
    print(f"SmoothCast: {reason}; keeping the installed build. Update later from the "
          "official release (rerun the SmoothCast installer or `sc.py --update`); "
          "no local checkout is used.", file=sys.stderr, flush=True)
    return 0


def refresh(installed: Path, target: str, running) -> int:
    """Run the installed updater; never let the invoking checkout source an update."""
    os.environ.pop("SMOOTHCAST_LAUNCH_SOURCE", None)
    if target != "linux" or not Path("/proc/self/cmdline").is_file():
        return 0
    try:
        if running():
            return 0
        installed = Path(installed).resolve()
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        return _keep_current(f"update precheck failed ({type(exc).__name__})")
    setup, source = installed / "setup", installed / "src"
    updater = setup / "auto_update.py"
    python = next((path for path in (installed / ".venv/bin/python",
                                     installed / ".venv/bin/python3")
                   if path.is_file()), None)
    env = _installed_env(setup, source)
    _self_repair(installed, python, env)
    try:
        unavailable = updater.is_symlink() or not updater.is_file() or python is None
    except (OSError, ValueError):
        unavailable = True
    if unavailable:
        return _keep_current("installed remote updater unavailable")

    try:
        proc = _spawn([str(python), str(updater), "--run", "--installed", str(installed)],
                      env, installed=installed)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return _keep_current(f"remote update check unavailable ({type(exc).__name__})")
    budget = budget_seconds()
    try:
        returncode = proc.wait(timeout=budget)
    except subprocess.TimeoutExpired:
        return _keep_current(f"update check still running after {budget:g} s; it continues in "
                             "the background")
    except (OSError, subprocess.SubprocessError) as exc:
        return _keep_current(f"remote update check unavailable ({type(exc).__name__})")
    if returncode:
        return _keep_current(f"remote updater exited {returncode}")
    record_status("ok")
    return 0
