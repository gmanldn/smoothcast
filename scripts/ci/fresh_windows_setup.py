"""Set SmoothCast up on a Windows computer without it, start it, and open its page.

For a disposable hosted runner only: it installs MSYS2 in MSYS2_ROOT, which must not exist yet.
"""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "setup"), str(ROOT / "src")]


def main() -> int:
    if os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true":
        print("This check installs software: it runs only on a hosted Windows runner.", file=sys.stderr)
        return 2
    if Path(os.environ["MSYS2_ROOT"]).exists() or (ROOT / ".venv").exists():
        print("MSYS2_ROOT and .venv must not exist yet, or nothing is proved.", file=sys.stderr)
        return 2
    subprocess.run([sys.executable, str(ROOT / "setup/bootstrap.py"), "--target", "windows", "--in-place", "--yes",
                    "--no-shortcuts"], check=True, cwd=ROOT)
    import daemon_launch
    env = {**os.environ, "SMOOTHCAST_PORTABLE_LATEST": "0", "SMOOTHCAST_NO_BROWSER": "1",
           "SMOOTHCAST_PORTAL_BIND": "127.0.0.1", "SMOOTHCAST_PORTAL_PORT": "50666"}
    launch = [sys.executable, str(ROOT / "sc.py"), "--portable"]
    try:
        subprocess.run(launch, check=True, cwd=ROOT, env=env, timeout=300)
        first = daemon_launch.read_endpoint()
        assert first, "the service is not running after a successful start"
        with urllib.request.urlopen(first["url"], timeout=30) as page:
            assert page.status == 200 and b"SmoothCast" in page.read()
        subprocess.run(launch, check=True, cwd=ROOT, env=env, timeout=300)
        again = daemon_launch.read_endpoint()
        assert again and again["pid"] == first["pid"], "a second start did not attach to the running copy"
        print("Fresh Windows setup: installed, started, page served, second start attached.")
        return 0
    finally:
        log = daemon_launch.log_path()
        if log.is_file():
            print(log.read_text(encoding="utf-8", errors="replace")[-4000:])
        left = daemon_launch.read_endpoint()
        if left:
            os.kill(left["pid"], signal.SIGTERM)


if __name__ == "__main__":
    raise SystemExit(main())
