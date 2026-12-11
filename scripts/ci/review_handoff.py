"""Bounded advisory review of integrated candidates, using trusted local code."""
from collections import OrderedDict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

TIMEOUT = 8
IMPACT_TIMEOUT = 3
MAX_SEEN = 128
MAX_IMPACT_BODY = 256 * 1024
_seen = OrderedDict()
_impact_seen = OrderedDict()
SHA = re.compile(r"[0-9a-f]{40}")
IMPACT_BLOCK = re.compile(r"(?m)^```sc-test-impact-v1[ \t]*\r?$")
IMPACT_CLOSE = re.compile(r"(?m)^```[ \t]*\r?$")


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


def report_test_impact(number, source_head, body, *, root=None):
    """Audit one source PR declaration; findings never authorise or refuse a merge."""
    root = Path.cwd() if root is None else Path(root)
    raw = None
    if isinstance(body, str) and len(body.encode("utf-8", "replace")) > MAX_IMPACT_BODY:
        state = "oversized"
    else:
        openings = list(IMPACT_BLOCK.finditer(body)) if isinstance(body, str) else []
        if not openings:
            state = "missing"
        elif len(openings) != 1:
            state = "ambiguous"
        else:
            start = openings[0].end()
            closing = IMPACT_CLOSE.search(body, start)
            if closing is None:
                state = "malformed"
            else:
                state = "found"
                raw = body[start:closing.start()]

    digest_input = raw if raw is not None else f"<{state}>"
    digest = hashlib.sha256(digest_input.encode("utf-8", "replace")).hexdigest()
    key = (root.resolve(), source_head, digest)
    if key in _impact_seen:
        _impact_seen.move_to_end(key)
        return
    prefix = f"PR #{number}: test-impact audit {source_head[:12]}"

    def remember():
        _impact_seen[key] = None
        if len(_impact_seen) > MAX_SEEN:
            _impact_seen.popitem(last=False)

    if state == "missing":
        remember()
        print(f"{prefix}: NO_DECLARATION (audit only; no admission decision)", flush=True)
        return
    if state != "found":
        remember()
        print(f"{prefix}: INCOMPLETE ({state} declaration block)", flush=True)
        return
    if not SHA.fullmatch(source_head):
        remember()
        print(f"{prefix}: INCOMPLETE (invalid source identity)", flush=True)
        return
    try:
        declaration = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        remember()
        print(f"{prefix}: DEFICIENT (invalid declaration JSON)", flush=True)
        return
    if not isinstance(declaration, dict):
        remember()
        print(f"{prefix}: DEFICIENT (declaration must be an object)", flush=True)
        return
    base = declaration.get("base")
    if not isinstance(base, str) or not SHA.fullmatch(base):
        remember()
        print(f"{prefix}: DEFICIENT (full declaration base required)", flush=True)
        return
    if declaration.get("head") != source_head:
        remember()
        print(f"{prefix}: STALE (declaration head does not match current PR head)", flush=True)
        return

    validator = Path(__file__).resolve().with_name("test_impact_gate.py")
    try:
        result = subprocess.run(
            [sys.executable, "-E", "-s", "-B", str(validator), "--root", str(root),
             "--base", base, "--head", source_head], cwd=root, input=raw,
            capture_output=True, text=True, errors="replace", timeout=IMPACT_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"{prefix}: INCOMPLETE ({type(exc).__name__}; retry next sweep)", flush=True)
        return

    if result.returncode == 0:
        summary = "Test-impact declaration VALID; self-reported evidence is not qualification."
        output_lines = result.stdout.splitlines()
        if summary not in output_lines:
            print(f"{prefix}: INCOMPLETE (validator summary missing or inconsistent; retry next sweep)",
                  flush=True)
            return
        incomplete = [line for line in output_lines if line.startswith("INCOMPLETE-TEST-AUDIT:")]
        if incomplete:
            print(f"{prefix}: INCOMPLETE (test-node audit; retry next sweep)", flush=True)
            for line in incomplete:
                print("  " + ascii(line[:300]), flush=True)
            return
        remember()
        print(f"{prefix}: VALID (declaration only; evidence is self-reported)", flush=True)
        for line in output_lines:
            if line.startswith("UNVERIFIED or nonpassing:") or line.startswith("REVIEW-"):
                print("  " + ascii(line[:300]), flush=True)
        return

    error = result.stderr.strip().splitlines()
    detail = ascii(error[0][:250]) if error else f"validator exit {result.returncode}"
    if result.returncode == 1 and "git " not in detail:
        remember()
        print(f"{prefix}: DEFICIENT ({detail})", flush=True)
    else:
        print(f"{prefix}: INCOMPLETE ({detail}; retry next sweep)", flush=True)
