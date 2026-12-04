"""Ratchet: no new unreviewed POSIX-only API in src/ (#265).

These names are missing or behave differently on Windows. Each baselined file
was reviewed and guards them (``os.name``/``platform`` checks or ``getattr``).
A new use must either be guarded and added here with a reason, or avoided.
"""
import collections
import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
PATTERN = re.compile(
    r"\b(os\.(getuid|geteuid|getgid|fchmod|fchown|killpg|fork|setsid|getpgid|getppid|chown|mkfifo"
    r"|O_NOFOLLOW|O_DIRECTORY)"
    r"|signal\.(SIGKILL|SIGUSR1|SIGUSR2|SIGHUP|SIGALRM|SIGSTOP|SIGCONT)"
    r"|import (fcntl|pwd|grp|termios|resource)|from (fcntl|pwd|grp|termios|resource) import)\b")

BASELINE = {
    "cache_policy.py": 4, "cache_privacy.py": 2, "config_control.py": 1, "library_index.py": 1,
    "link_acquisition.py": 11, "room_checkpoint.py": 2, "startup_cleanup.py": 3,
    # Owner check on the update receipt runs only after `os.name != "nt"` (#1975).
    "update_installed.py": 1,
    # The one place the daemon's fcntl import lives: guarded, with the Windows branch next to it (#2007).
    "ipc_platform.py": 1,
    # prctl(PDEATHSIG) in a Linux-only preexec hook; never reached on Windows.
    "encoder_supervised.py": 1,
    # /tmp fallback uid in owner_arbitration.socket_path: the Windows branch (ipc_platform) replaces it
    # in the follow-up that edits that leased file (#3260); drop this entry there.
    "owner_arbitration.py": 1,
}


def _counts():
    found = collections.Counter()
    for path in sorted(SRC.rglob("*.py")):
        n = len(PATTERN.findall(path.read_text(encoding="utf-8", errors="ignore")))
        if n:
            found[path.relative_to(SRC).as_posix()] = n
    return found


def test_no_new_posix_only_api_without_review():
    grown = {f: (n, BASELINE.get(f, 0)) for f, n in _counts().items() if n > BASELINE.get(f, 0)}
    assert not grown, f"new POSIX-only API (found, allowed): {grown}. Guard for Windows, then update BASELINE."


def test_baseline_has_no_stale_entries():
    now = _counts()
    stale = {f: n for f, n in BASELINE.items() if now.get(f, 0) < n}
    assert not stale, f"lower these counts or drop the file: {stale}"
