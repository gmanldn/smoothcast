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
    "cache_policy.py": 4, "cache_privacy.py": 2, "library_index.py": 1,
    # Meter FIFO, built only by _open_pipe(), which returns None without os.mkfifo;
    # ffmpeg then writes a plain file that the reader tails (#9836).
    "audio_monitor.py": 1,
    # os.geteuid root check for Homebrew's folders: read only after the frozen and
    # `sys.platform != "darwin"` checks have both passed; its one caller is cli.py (#10484).
    "frozen_runtime.py": 1,
    # The settings lock moved here from config_control.py: POSIX branch only, msvcrt beside it (#9342).
    "config_read.py": 1,
    # Prowlarr ownership (#10779): _posix_owners checks platform before pwd/getuid;
    # expected() selects the Windows SID checks on Windows. Both paths have regression tests.
    "file_owner.py": 2,
    "link_acquisition.py": 11,
    # os.geteuid root check in the Linux-only peer-sandbox prerequisites; unreachable on
    # Windows because unsupported_reason() returns first on any non-Linux platform (#7424). It moved from
    # link_provision.py to link_tools.user_id(); every caller asks for Linux first (#10788).
    "link_tools.py": 1, "room_checkpoint.py": 2, "startup_cleanup.py": 3,
    # Owner check on the update receipt runs only after `os.name != "nt"` (#1975).
    "update_installed.py": 1,
    # The one place the daemon's fcntl import lives: guarded, with the Windows branch next to it (#2007).
    "ipc_platform.py": 1,
    # prctl(PDEATHSIG) in a Linux-only preexec hook; never reached on Windows.
    "encoder_supervised.py": 1,
    # pwd real-name lookup for the #3421 welcome suggestion; guarded by os.name == 'posix'
    # and ImportError; no portable equivalent (#3578).
    "portal_host_welcome.py": 1,
    # reserve() raises on non-POSIX or missing O_NOFOLLOW or O_DIRECTORY before any owner check, open or
    # fcntl import.
    "service_lifecycle_fence.py": 2,
    # Owner and mode check runs only after `os.name != "nt"`.
    "service_rollout_journal.py": 1,
    # limit_memory() returns before `import resource` unless sys.platform is linux (#10331).
    "media_tools.py": 1,
    # account_home() reads pwd and os.getuid inside a try that catches the ImportError and
    # AttributeError Windows raises, and returns None (#10330).
    "paths.py": 2,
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
