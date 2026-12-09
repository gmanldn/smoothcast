"""Bounded advisory review of integrated candidates, using trusted local code."""
from collections import OrderedDict
from pathlib import Path
import subprocess
import sys

TIMEOUT = 8
MAX_SEEN = 128
_seen = OrderedDict()


def report(number, base, candidate, *, root=None):
    """Emit once per immutable pair; findings/errors never authorise or refuse a merge."""
    root = Path.cwd() if root is None else root
    key = (root, base, candidate)
    if key in _seen:
        _seen.move_to_end(key)
        return
    _seen[key] = None
    if len(_seen) > MAX_SEEN:
        _seen.popitem(last=False)
    prefix = f"PR #{number}: Granite review {base[:12]}..{candidate[:12]} (advisory)"
    scanner = Path(__file__).resolve().with_name("review_tripwires.py")
    try:
        result = subprocess.run(
            [sys.executable, "-E", "-s", "-B", str(scanner), "--root", str(root),
             "--base", base, "--head", candidate], cwd=root, capture_output=True,
            text=True, errors="replace", timeout=TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"{prefix}: INCOMPLETE ({type(exc).__name__})", flush=True)
        return
    if result.returncode:
        print(f"{prefix}: INCOMPLETE (exit {result.returncode})", flush=True)
        return
    findings = [line for line in result.stdout.splitlines() if line.startswith("REVIEW ")]
    expected = f"Review signals: {len(findings)}; absence is not proof of correctness."
    if not result.stdout.rstrip().endswith(expected):
        print(f"{prefix}: INCOMPLETE (missing or inconsistent summary)", flush=True)
        return
    print(f"{prefix}: {len(findings)} signal(s); not qualification", flush=True)
    for line in findings[:10]:
        print("  " + ascii(line[:300]), flush=True)
    if len(findings) > 10:
        print(f"  {len(findings) - 10} further signals; rerun scanner for detail", flush=True)
