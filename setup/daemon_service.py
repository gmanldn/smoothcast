"""Linux service entry: own a foreground daemon for its entire lifetime.

No service registration, checkout refresh or desktop activation here. The
future systemd unit must coordinate update ownership before being enabled.
"""
from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

import managed_startup


def supervise(command, *, cwd, env, opener, quiet, root, pending=None):
    """Run only our child, requiring its endpoint and any activation receipt."""
    import daemon_launch

    if daemon_launch.core_running():
        print("SmoothCast service: another daemon owns this profile.", file=sys.stderr)
        return daemon_launch.ALREADY_RUNNING
    child = None
    stopping = False

    def stop(_number, _frame):
        nonlocal stopping
        stopping = True
        if child is not None and child.poll() is None:
            try:
                child.terminate()
            except ProcessLookupError:
                pass

    with ExitStack() as stack:
        for number in (signal.SIGTERM, signal.SIGINT):
            previous = signal.signal(number, stop)
            stack.callback(signal.signal, number, previous)
        child_env = daemon_launch.launch_environment(env)
        for key in ("PYTHONPATH", "PYTHONHOME", managed_startup.READY_ENV):
            child_env.pop(key, None)
        child_env["SMOOTHCAST_LAUNCH"] = "daemon"
        child_env["SMOOTHCAST_NO_BROWSER"] = "1"
        ready = None
        if stopping:
            return 0
        if pending is not None:
            txn, commit = pending
            managed_startup.adopt_pending(root, txn, commit)
            directory = stack.enter_context(tempfile.TemporaryDirectory(
                prefix="smoothcast-service-activation-"))
            ready = Path(directory) / "ready"
            child_env[managed_startup.READY_ENV] = str(ready)
        if stopping:
            return 0
        try:
            # Inherit journal stdout/stderr and the service cgroup. No detach.
            child = subprocess.Popen(command, cwd=str(cwd), env=child_env,
                                     stdin=subprocess.DEVNULL)
            if stopping:
                stop(None, None)
            endpoint = daemon_launch.wait_endpoint(
                timeout=daemon_launch.READY_TIMEOUT_S, expect_pid=child.pid,
                alive=lambda: not stopping and child.poll() is None)
            if stopping:
                return 0
            if endpoint is None or endpoint.get("pid") != child.pid or child.poll() is not None:
                code = child.poll()
                print("SmoothCast service: own daemon did not publish readiness.", file=sys.stderr)
                return code if isinstance(code, int) and code > 0 else 1
            if pending is not None:
                if not managed_startup.await_acknowledgement(
                        root, txn, commit, ready,
                        alive=lambda: not stopping and child.poll() is None):
                    print("SmoothCast service: activation not acknowledged.", file=sys.stderr)
                    return 0 if stopping else 1
            if stopping:
                return 0
            daemon_launch.announce(endpoint, open_browser=False)
            result = child.wait()
            return 0 if stopping else (result if result >= 0 else 128 - result)
        finally:
            if child is not None and child.poll() is None:
                try:
                    child.terminate()
                except ProcessLookupError:
                    pass
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    try:
                        child.kill()
                    except ProcessLookupError:
                        pass
                    child.wait(timeout=5)


def main():
    if not sys.platform.startswith("linux") or sys.argv[1:]:
        print("SmoothCast service: Linux foreground entry accepts no arguments.", file=sys.stderr)
        return 2
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        print("SmoothCast service: refusing real startup from tests.", file=sys.stderr)
        return 2
    import launch

    try:
        return launch.launch_daemon(["--boot"], foreground=True)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"SmoothCast service refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
