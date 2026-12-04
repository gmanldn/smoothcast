#!/usr/bin/env python3
"""Attribute new develop test failures to a merge SHA and list the quarantine (#2314).

    python3 scripts/ci/regression_attribution.py quarantine   # visible owner/ticket/expiry table

`new_failures` drops failures excused by a live tests/quarantine.json entry;
`first_bad` bisects an ordered list of develop merge SHAs (oldest first, newest
assumed red) with a caller-supplied ``fails(sha)`` predicate and names the first
red one, so a new failure is blamed on its merge, never on whoever ships next.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

QUARANTINE = Path(__file__).resolve().parents[2] / "tests" / "quarantine.json"


def _load(path: Path) -> dict:
    try:
        entries = json.loads(path.read_text())["entries"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return entries if isinstance(entries, dict) else {}


def _status(entry, today: str) -> str:
    if not (isinstance(entry, dict) and str(entry.get("owner", "")).strip() and entry.get("ticket")):
        return "invalid"
    return "live" if str(entry.get("expires", "")) >= today else "expired"


def quarantine_rows(path: Path = QUARANTINE, today: datetime.date | None = None) -> list[dict]:
    day = (today or datetime.date.today()).isoformat()
    return [{"id": i, "status": _status(e, day),
             "owner": str(e.get("owner", "")) if isinstance(e, dict) else "",
             "ticket": e.get("ticket") if isinstance(e, dict) else None,
             "expires": str(e.get("expires", "")) if isinstance(e, dict) else ""}
            for i, e in sorted(_load(path).items())]


def new_failures(failing: list[str], path: Path = QUARANTINE, today: datetime.date | None = None) -> list[str]:
    live = {r["id"] for r in quarantine_rows(path, today) if r["status"] == "live"}
    return [i for i in failing if i not in live]


def first_bad(shas: list[str], fails: Callable[[str], bool]) -> str | None:
    """Oldest-first ``shas``; the first sha at which ``fails`` turns true, or None if the newest passes."""
    if not shas or not fails(shas[-1]):
        return None
    lo, hi = 0, len(shas) - 1  # shas[hi] is known bad
    while lo < hi:
        mid = (lo + hi) // 2
        if fails(shas[mid]):
            hi = mid
        else:
            lo = mid + 1
    return shas[hi]


# --- Ship-time baseline attribution (#3449) ---------------------------------
# A selected test that fails at a shipment's head is baseline red only when it
# fails the same way at the exact base commit the head was rebased on. Passing,
# skipped or absent at base means a new regression; anything unproven blocks.

BASE_PERMIT_WAIT = 600.0  # decisive probe: wait for a host permit instead of guessing
BASE_RUN_TIMEOUT = 300.0
BASE_CACHE_SHAS = 30
_RED = ("FAILED", "ERROR", "SUBFAILED")
_NODE_TOKEN = re.compile(r"(\S+::\S+)")
_NOT_FOUND = re.compile(r"ERROR: not found: (\S+)")
_NOISE = (re.compile(r"0x[0-9a-fA-F]+"), re.compile(r"/tmp/\S*"), re.compile(r"\d+\.\d+s\b"))


def _normalise(message: str, roots: tuple[str, ...] = ()) -> str:
    for root in roots:
        if root:
            message = message.replace(root, "<root>")
    for pattern in _NOISE:
        message = pattern.sub("<x>", message)
    return " ".join(message.split())


_SECTION = re.compile(r"^_{3,} (.+?) _{3,}$")


def _error_lines(output: str, roots: tuple[str, ...]) -> dict[str, list[str]]:
    """Traceback section title (``test_x``, ``Cls.test_x[p]``) -> its ``E`` lines, normalised."""
    sections: dict[str, list[str]] = {}
    current = None
    for line in output.splitlines():
        head = _SECTION.match(line)
        if head:
            current = sections.setdefault(head.group(1).strip(), [])
        elif line.startswith("=" * 5):
            current = None
        elif current is not None and line.startswith("E ") and len(current) < 40:
            current.append(_normalise(line[1:], roots))
    return sections


def red_signatures(output: str, roots: tuple[str, ...] = ()) -> dict[str, tuple[str, ...]]:
    """``node id -> failure signature``.

    The ``E`` lines of the test's traceback section carry the asserted values
    (``65 > 60``), so a worsened ratchet differs from its baseline. pytest trims
    the short summary to the terminal width, often dropping the message
    entirely; it is the fallback only when a test has no traceback section.
    """
    errors = _error_lines(output, roots)
    found: dict[str, set[str]] = {}
    for line in output.splitlines():
        if not line.startswith(_RED):
            continue
        match = _NODE_TOKEN.search(line)
        if not match:
            continue
        node = match.group(1)
        kind = line[:match.start()].strip()
        title = node.split("::", 1)[1].replace("::", ".")
        traced = [e for t, lines in errors.items() if t == title or t.startswith(title + " ")
                  for e in lines]
        if traced:
            found.setdefault(node, set()).update(f"{kind.split('(')[0]} {e}" for e in traced)
        else:
            rest = line[match.end():]
            reason = rest.split(" - ", 1)[1] if " - " in rest else ""
            found.setdefault(node, set()).add(_normalise(f"{kind} {reason}", roots))
    return {node: tuple(sorted(lines)) for node, lines in found.items()}


def _passed_ids(output: str) -> set[str]:
    return {m.group(1) for line in output.splitlines()
            if line.startswith(("PASSED", "SKIPPED", "XFAIL", "XPASS"))
            and (m := _NODE_TOKEN.search(line))}


_FLAT_DICT = re.compile(r"\{([^{}]*)\}")


def _entries(body: str) -> list[str]:
    """Top-level ``, ``-separated entries of a dict/set repr body (commas in (), [] kept)."""
    out, depth, start = [], 0, 0
    for i, ch in enumerate(body):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(body[start:i].strip())
            start = i + 1
    out.append(body[start:].strip())
    return [e for e in out if e]


def _dicts_match(a: str, b: str) -> bool:
    """Same text apart from the iteration order of flat ``{...}`` reprs (#3492).

    Ratchet messages print dicts built from ``glob()``, whose order differs between
    checkouts. Full reprs must hold the same entries; a repr pytest elided with
    ``...`` may show a different subset, so only keys visible on both sides must agree.
    """
    da, db = _FLAT_DICT.findall(a), _FLAT_DICT.findall(b)
    if len(da) != len(db) or _FLAT_DICT.sub("{}", a) != _FLAT_DICT.sub("{}", b):
        return False
    for x, y in zip(da, db):
        ex, ey = _entries(x), _entries(y)
        if "..." not in ex and "..." not in ey:
            if sorted(ex) != sorted(ey):
                return False
            continue
        kx = {e.split(": ", 1)[0]: e for e in ex if e != "..."}
        ky = {e.split(": ", 1)[0]: e for e in ey if e != "..."}
        if len(ex) != len(ey) or any(kx[k] != ky[k] for k in kx.keys() & ky.keys()):
            return False
    return True


def _line_matches(head: str, base: str) -> bool:
    # pytest trims the summary to the terminal width with "..."; compare what both kept.
    a, b = head.removesuffix("...").rstrip(), base.removesuffix("...").rstrip()
    if a == b or _dicts_match(head, base):
        return True
    cut = min(len(a), len(b))
    return (head.endswith("...") or base.endswith("...")) and a[:cut] == b[:cut]


def same_failure(head: tuple[str, ...], base: tuple[str, ...]) -> bool:
    return len(head) == len(base) and all(_line_matches(h, b) for h, b in zip(head, base))


_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def _no_higher(head_value: str, base_value: str) -> bool:
    """Same shape apart from numbers, and no head number above its base number."""
    if _NUMBER.sub("#", head_value) != _NUMBER.sub("#", base_value):
        return False
    return all(float(h) <= float(b) for h, b in
               zip(_NUMBER.findall(head_value), _NUMBER.findall(base_value)))


def _line_improves(head: str, base: str) -> bool | None:
    """True: head's flat dicts are base's minus some entries (counts no higher);
    None: no worse, but unprovable from this line (pytest elided a dict); False: otherwise."""
    dh, db = _FLAT_DICT.findall(head), _FLAT_DICT.findall(base)
    if not dh or len(dh) != len(db) or _FLAT_DICT.sub("{}", head) != _FLAT_DICT.sub("{}", base):
        return False
    proved = False
    for x, y in zip(dh, db):
        eh, eb = _entries(x), _entries(y)
        kh = {e.split(": ", 1)[0]: e.split(": ", 1)[-1] for e in eh if e != "..."}
        kb = {e.split(": ", 1)[0]: e.split(": ", 1)[-1] for e in eb if e != "..."}
        if "..." in eh or "..." in eb:
            if len(eh) > len(eb) or any(not _no_higher(kh[k], kb[k]) for k in kh.keys() & kb.keys()):
                return False
            continue
        if not kh.keys() <= kb.keys() or any(not _no_higher(kh[k], kb[k]) for k in kh):
            return False
        proved = proved or kh.keys() < kb.keys() or any(kh[k] != kb[k] for k in kh)
    return True if proved else None


def improved_failure(head: tuple[str, ...], base: tuple[str, ...]) -> bool:
    """Head fails the same ratchet strictly less than base: a partial fix, not a regression.

    Every line must be the same message whose flat ``{...}`` entries are a subset of base's
    with no count higher, and at least one fully printed dict must prove the improvement.
    A new key, a higher count or any other text change is not an improvement (#3492).
    """
    if not head or len(head) != len(base):
        return False
    results = [None if _line_matches(h, b) else _line_improves(h, b) for h, b in zip(head, base)]
    return all(r is not False for r in results) and any(r is True for r in results)


def _cache_load(path: Path | None) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def cached_base(path: Path | None, base: str, ids: list[str]) -> dict[str, dict]:
    """Definitive outcomes already established at exactly *base* (failed/passed/absent)."""
    entry = _cache_load(path).get(base)
    tests = entry.get("tests") if isinstance(entry, dict) else None
    if not isinstance(tests, dict):
        return {}
    return {i: tests[i] for i in ids if isinstance(tests.get(i), dict)
            and tests[i].get("status") in ("failed", "passed", "absent")}


def store_base(path: Path | None, base: str, outcomes: dict[str, dict]) -> None:
    """Best effort, flock-serialised; only definitive outcomes, keyed by the exact base SHA."""
    keep = {i: o for i, o in outcomes.items() if o.get("status") in ("failed", "passed", "absent")}
    if path is None or not keep:
        return
    import process_budget
    try:
        with process_budget.acquire(slots=1, wait=10, root=path.with_name(path.name + ".lock")):
            data = _cache_load(path)
            entry = data.get(base) if isinstance(data.get(base), dict) else {}
            tests = entry.get("tests") if isinstance(entry.get("tests"), dict) else {}
            data[base] = {"ts": int(time.time()), "tests": {**tests, **keep}}
            for old in sorted(data, key=lambda k: data[k].get("ts", 0)
                              if isinstance(data[k], dict) else 0)[:-BASE_CACHE_SHAS]:
                data.pop(old, None)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
            os.replace(tmp, path)
    except (OSError, ValueError, process_budget.BudgetWaitExceeded):
        pass


def outcomes_from_run(ids: list[str], returncode: int | None, output: str,
                      roots: tuple[str, ...] = ()) -> dict[str, dict]:
    """Per-id base outcome from one pytest run; unmentioned ids are unknown with a reason."""
    red = red_signatures(output, roots)
    green = _passed_ids(output)
    absent = {m.group(1) for m in _NOT_FOUND.finditer(output)}
    result: dict[str, dict] = {}
    for test in ids:
        if test in red:
            result[test] = {"status": "failed", "signature": list(red[test])}
        elif test in green:
            result[test] = {"status": "passed"}
        elif any(a == test or a.endswith("/" + test) for a in absent):
            result[test] = {"status": "absent"}
        else:
            result[test] = {"status": "unknown",
                            "reason": f"base run exit {returncode} did not report this test"}
    return result


def _default_runner(cmd: list[str], cwd: Path) -> tuple[int | None, str, str]:
    import process_budget
    result = process_budget.run_bounded(cmd, cwd=cwd, wait=BASE_PERMIT_WAIT, timeout=BASE_RUN_TIMEOUT)
    if result.status == "budget-wait":
        return None, "", f"no host test permit within {BASE_PERMIT_WAIT:.0f}s"
    if result.status == "timeout":
        return None, "", f"base run exceeded {BASE_RUN_TIMEOUT:.0f}s"
    if result.returncode is None:
        return None, "", "base run gave no definitive result"
    return result.returncode, result.output, ""


def run_at_base(ids: list[str], base: str, repo: Path, runner=None) -> dict[str, dict]:
    """Run *ids* once in a temporary detached worktree at exactly *base*."""
    import tempfile
    runner = runner or _default_runner
    unknown = lambda why: {i: {"status": "unknown", "reason": why} for i in ids}  # noqa: E731
    files = sorted({i.split("::", 1)[0] for i in ids})
    missing = {f for f in files if subprocess.run(
        ["git", "cat-file", "-e", f"{base}:{f}"], cwd=repo, capture_output=True).returncode}
    result = {i: {"status": "absent"} for i in ids if i.split("::", 1)[0] in missing}
    todo = [i for i in ids if i not in result]
    if not todo:
        return result
    with tempfile.TemporaryDirectory(prefix="sc-base-") as tmp:
        tree = Path(tmp) / "tree"
        added = subprocess.run(["git", "worktree", "add", "--detach", "-q", str(tree), base],
                               cwd=repo, capture_output=True, text=True)
        if added.returncode:
            return {**result, **unknown(f"cannot create a base worktree at {base[:12]}: "
                                        + (added.stderr.strip()[:160] or "git failed"))}
        try:
            for _attempt in range(2):  # one retry when a node id does not exist at base
                cmd = [sys.executable, "-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider", *todo]
                code, output, why = runner(cmd, tree)
                if code is None:
                    return {**result, **{i: {"status": "unknown", "reason": why} for i in todo}}
                found = outcomes_from_run(todo, code, output, (str(tree),))
                result.update({i: o for i, o in found.items() if o["status"] != "unknown"})
                todo = [i for i, o in found.items() if o["status"] == "unknown"]
                if not todo or not any(o["status"] == "absent" for o in found.values()):
                    break
            result.update({i: found[i] for i in todo})
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=repo, capture_output=True)
    return result


def attribute(ids: list[str], head_output: str, base: str, repo: Path, *,
              cache: Path | None = None, runner=None, head_root: str = "") -> dict[str, dict]:
    """Classify each failing id: ``baseline`` / ``new`` / ``unknown``, each with a reason.

    Exact-SHA cached outcomes are used first; only the rest run at *base*.
    """
    head = red_signatures(head_output, (head_root,) if head_root else ())
    if not re.fullmatch(r"[0-9a-f]{40}", base or ""):
        return {i: {"verdict": "unknown", "reason": "exact base commit not established"} for i in ids}
    known = cached_base(cache, base, ids)
    source = {i: "cache" for i in known}
    rest = [i for i in ids if i not in known]
    if rest:
        probed = run_at_base(rest, base, repo, runner)
        store_base(cache, base, probed)
        known.update(probed)
        source.update({i: "probe" for i in probed})
    verdicts: dict[str, dict] = {}
    for test in ids:
        outcome = known.get(test, {"status": "unknown", "reason": "no base result"})
        status = outcome.get("status")
        if status == "failed":
            base_sig = tuple(outcome.get("signature") or ())
            if same_failure(head.get(test, ()), base_sig):
                verdicts[test] = {"verdict": "baseline", "reason": f"fails identically at {base[:12]} "
                                  f"({source.get(test, 'probe')})"}
            elif improved_failure(head.get(test, ()), base_sig):
                verdicts[test] = {"verdict": "baseline", "improved": True, "reason": (
                    f"baseline-improved: fewer or lower ratchet entries than at {base[:12]} "
                    f"({source.get(test, 'probe')}): head {list(head.get(test, ()))}")[:400]}
            else:
                verdicts[test] = {"verdict": "new", "reason": (
                    f"also red at {base[:12]} but the failure changed: head {list(head.get(test, ()))} "
                    f"vs base {list(base_sig)}")[:400]}
        elif status == "passed":
            verdicts[test] = {"verdict": "new", "reason": f"passes at base {base[:12]}"}
        elif status == "absent":
            verdicts[test] = {"verdict": "new", "reason": f"does not exist at base {base[:12]}"}
        else:
            verdicts[test] = {"verdict": "unknown", "reason": str(outcome.get("reason") or "no base result")}
    return verdicts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["quarantine"])
    parser.parse_args(argv)
    rows = quarantine_rows()
    for r in rows:
        print(f"{r['status']:8} {r['expires']:10} #{r['ticket']} {r['owner']}  {r['id']}")
    print(f"{len(rows)} quarantined test(s)")
    return 1 if any(r["status"] != "live" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
