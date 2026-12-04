#!/usr/bin/env python3
"""Certify many merged commits with ONE bounded test run (#2314).

    python3 scripts/ci/batch_certify.py run --base REF [--tip REF] [--shards N]
    python3 scripts/ci/batch_certify.py status SHA

Takes the commits merged since ``--base``, unions every test their changes can
reach (impact_select, full depth, fail-closed), drops tests whose (test blob +
dependency blobs) key already passed (result_cache), and runs the rest once in a
few shards under the host-wide process budget. Verdict per commit goes to a
durable ledger (``<git common dir>/sc-certify-ledger.json``): ``certified`` with
the exact tip SHA the tests ran at, ``failed`` for the commit a bisect blames,
``blocked-by-<sha>`` after it, ``unverified`` when the budget or time ran out,
``deferred`` for work a cheap ship check handed over. A quarantined test (live
tests/quarantine.json entry) is reported but does not fail a commit. Nothing is
skipped without the impact map; nothing red is cached.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import impact_select as imp  # noqa: E402
import process_budget  # noqa: E402
import regression_attribution as attrib  # noqa: E402
import result_cache as rc  # noqa: E402

ROOT = imp.ROOT
DEFAULT_SHARDS = 3
_NODE = re.compile(r"^(?:FAILED|ERROR|SUBFAILED\S*)\s.*?(\S+\.py(?:::\S+)?)")


class Incomplete(RuntimeError):
    """A shard hit the process budget or time limit: the batch is UNVERIFIED, never green."""


def shard(tests: list[str], n: int) -> list[list[str]]:
    n = max(1, min(n, len(tests)))
    return [tests[i::n] for i in range(n)] if tests else []


def failing_ids(output: str, chunk: list[str]) -> list[str]:
    ids = sorted({m.group(1) for line in output.splitlines() if (m := _NODE.match(line))})
    return ids


def pytest_runner(root: Path = ROOT, shards: int = DEFAULT_SHARDS, timeout: float = 600.0,
                  wait: float = 600.0, files_per_run: int = 8):
    """Sharded pytest runner. ``timeout`` bounds each pytest process's execution only; the
    host-permit queue wait (``wait``) is separate and never spends test budget. Files run in
    small groups so each pass is reported through ``run.on_pass`` the moment it is known."""
    def run_shard(files: list[str]) -> str | None:
        pending = [files[k:k + files_per_run] for k in range(0, len(files), files_per_run)]
        while pending:
            group = pending.pop(0)
            cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *group]
            res = process_budget.run_bounded(cmd, cwd=root, wait=wait, timeout=timeout, permit=run.permit)
            if res.status in ("timeout", "budget-wait"):
                return f"{res.status}: {res.output[-200:]}"
            if res.status == "ok" and res.returncode == 0:
                if run.on_pass:
                    run.on_pass(group)
                continue
            failed = failing_ids(res.output, group)
            # Interrupted collection, internal errors, no tests and ambiguous
            # failures cannot establish a pass or a bisectable test failure.
            if res.returncode != 1 or not failed:
                return f"pytest incomplete (exit {res.returncode}): {res.output[-200:]}"
            if any(f.split("::")[0] not in group for f in failed):
                return "pytest failure outside selected group"
            run.failures.extend(failed)
            # A red invocation may have stopped early. Re-run only files
            # lacking a verdict, individually, and cache confirmed passes.
            bad = {f.split("::")[0] for f in failed}
            pending[:0] = [[t] for t in group if t not in bad]
        return None

    def run(tests: list[str]) -> list[str]:
        run.failures = []
        # Size to the permits this host can actually grant (1 slot -> 1 shard), take them once,
        # and hold them for the whole batch so shards never queue behind each other.
        width = max(1, min(shards, process_budget.default_slots()))
        chunks = shard(tests, width)
        if not chunks:
            return []
        try:
            run.permit = process_budget.acquire(None, wait, weight=len(chunks))
        except process_budget.BudgetWaitExceeded as exc:
            raise Incomplete(f"budget-wait: {exc}") from exc
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(chunks)) as pool:
                reasons = [r for r in pool.map(run_shard, chunks) if r]
        finally:
            run.permit.release()
            run.permit = None
        if reasons:  # progress was already checkpointed; the verdict is never green
            raise Incomplete(reasons[0])
        return sorted(set(run.failures))
    run.on_pass = None
    run.permit = None
    run.failures = []
    run.checkpoint = True
    return run


def worktree_fails_at(root: Path = ROOT, runner_for: Callable[[Path], Callable[[list[str]], list[str]]] | None = None
                      ) -> Callable[[str, list[str]], bool]:
    """Predicate for first_bad: do the failing tests still fail in a detached worktree at *sha*?"""
    def fails(sha: str, failing: list[str]) -> bool:
        files = sorted({f.split("::")[0] for f in failing})
        with tempfile.TemporaryDirectory(prefix="sc-bisect-") as tmp:
            wt = Path(tmp) / "wt"
            subprocess.run(["git", "worktree", "add", "--detach", str(wt), sha], cwd=root,
                           capture_output=True, check=True, timeout=120)
            try:
                run = (runner_for or (lambda p: pytest_runner(p, 1)))(wt)
                return bool(run([f for f in files if (wt / f).exists()]))
            finally:
                subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=root,
                               capture_output=True, check=False, timeout=120)
    return fails


def ledger_path(root: Path = ROOT) -> Path | None:
    cache = imp.default_cache_path(root)
    return cache.with_name("sc-certify-ledger.json") if cache else None


def _load(path: Path | None, *, strict: bool = False) -> dict:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or any(not isinstance(v, dict) for v in data.values()):
            raise ValueError("invalid verification ledger shape")
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        if strict:
            raise
        return {}


def _store(path: Path | None, updates: dict[str, dict]) -> None:
    if path is None:
        return
    # Worktrees share this ledger. Serialize only the short read/merge/write,
    # never the expensive test run. The kernel releases the lock on crash.
    path.parent.mkdir(parents=True, exist_ok=True)
    with process_budget.acquire(slots=1, wait=10, root=path.with_name(path.name + ".lock")):
        data = _load(path, strict=True)
        for sha, entry in updates.items():
            previous = data.get(sha, {})
            if entry["verdict"] == previous.get("verdict") == "deferred":
                entry = {**entry, "tests": sorted(set(entry["tests"]) | set(previous["tests"]))}
            data[sha] = entry
        # Named temporary file avoids same-PID collisions between threads.
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=path.name + ".",
                                         suffix=".tmp", delete=False, encoding="utf-8") as handle:
            tmp = Path(handle.name)
            try:
                json.dump(data, handle, indent=1, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                handle.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def record_deferral(sha: str, tests: list[str], ledger: Path | None = None, files: list[str] | None = None,
                    *, issue: int | None = None, unverified: list[str] | None = None) -> None:
    """Durable note that a cheap ship check left *tests* for the batch certifier.

    A second deferral for the same *sha* (impact-deferred importers, then files a ship
    could not run) is merged, never overwritten. *unverified* names the ship-selected files
    that were reported UNVERIFIED (#3539); *issue* lets a later red point at its ticket.
    """
    path = ledger or ledger_path()
    old = _load(path).get(sha)
    old = old if isinstance(old, dict) and old.get("verdict") == "deferred" else {}
    entry = {"verdict": "deferred", "tests": sorted(set(old.get("tests", [])) | set(tests)),
             "files": sorted(set(old.get("files", [])) | set(files or [])), "ts": old.get("ts") or int(time.time())}
    if issue or old.get("issue"):
        entry["issue"] = issue or old.get("issue")
    if unverified or old.get("unverified"):
        entry["unverified"] = sorted(set(old.get("unverified", [])) | set(unverified or []))
    _store(path, {sha: entry})


def board_lines(ledger: Path | None, now: float | None = None) -> list[str]:
    """Board summary: pending deferrals (consume is manual) and unresolved red results."""
    data = _load(ledger)
    now = time.time() if now is None else now
    pending = {k: v for k, v in data.items() if isinstance(v, dict) and v.get("verdict") == "deferred"}
    red = {k: v for k, v in data.items() if isinstance(v, dict)
           and (v.get("verdict") in ("suspect", "failed") or str(v.get("verdict", "")).startswith("blocked-by-"))}
    lines = []
    if pending:
        oldest = max(0.0, now - min(v.get("ts", now) for v in pending.values())) / 3600
        unverified = sum(1 for v in pending.values() if v.get("unverified"))
        lines.append(f"batch certification: {len(pending)} pending deferral(s), {unverified} with ship-UNVERIFIED "
                     f"files, oldest {oldest:.1f}h; nothing consumes them automatically: "
                     "python3 scripts/ci/batch_certify.py consume")
    else:
        lines.append("batch certification: no pending deferrals")
    for sha, v in sorted(red.items(), key=lambda kv: kv[1].get("ts", 0), reverse=True)[:8]:
        where = f" #{v['issue']}" if v.get("issue") else ""
        tests = ", ".join(v.get("tests", [])[:3]) if isinstance(v.get("tests"), list) else ""
        lines.append(f"  {v['verdict'].upper()} {sha[:12]}{where}: {tests}")
    return lines


def pending_deferrals(ledger: Path | None) -> dict[str, dict]:
    return {k: v for k, v in _load(ledger).items() if isinstance(v, dict) and v.get("verdict") == "deferred"}


def stale_deferrals(ledger: Path | None, max_age: float) -> list[str]:
    now = time.time()
    return sorted(k for k, v in pending_deferrals(ledger).items() if now - v.get("ts", 0) > max_age)


def consume(*, repo: Path = ROOT, tip: str, ledger: Path | None, runner=None,
            cache: rc.ResultCache | None = None, fails_at=None) -> dict[str, dict]:
    """Certify every pending deferral in ONE batch at *tip* (the checkout in *repo*)."""
    pending = pending_deferrals(ledger)
    if not pending:
        return {}
    shas = sorted(pending, key=lambda k: pending[k].get("ts", 0))
    changed = {k: pending[k].get("files") or [] for k in shas}
    # A deferral with no recorded files cannot be mapped: fail closed to the whole suite.
    for k in shas:
        if not changed[k]:
            changed[k] = ["pyproject.toml"]
    out = certify(shas, changed, tip=tip, repo=repo, runner=runner, ledger=ledger, cache=cache,
                  fails_at=fails_at, owed={k: pending[k].get("unverified", []) for k in shas})
    keep = {s: {**v, **{k: pending[s][k] for k in ("issue", "unverified") if k in pending[s]}}
            for s, v in out.items() if s in pending}
    if keep:
        _store(ledger, keep)
    return {**out, **keep}


def certify(commits: list[str], changed: dict[str, list[str]], *, tip: str, repo: Path = ROOT,
            runner: Callable[[list[str]], list[str]] | None = None, ledger: Path | None = None,
            cache: rc.ResultCache | None = None, fails_at: Callable[[str, list[str]], bool] | None = None,
            quarantine: Path = attrib.QUARANTINE, stamp_only: set[str] = frozenset(),
            owed: dict[str, list[str]] | None = None) -> dict[str, dict]:
    """Oldest-first *commits*; returns and records ``sha -> verdict`` entries.

    *owed* adds test files a commit must run whatever the selection says (files its ship
    left UNVERIFIED, #3539) that still exist at *tip*.
    """
    idx = imp.build_index(repo, imp.default_cache_path(repo) if repo == ROOT else None)
    cache = cache if cache is not None else rc.ResultCache(None)
    per: dict[str, list[str]] = {}
    # A batch typically contains many generated version stamps and repeat
    # edits to the same modules. Selection is a pure function of the
    # changed path set and stamp flag at this fixed index/snapshot.
    selections: dict[tuple[tuple[str, ...], bool], imp.Selection] = {}
    for sha in commits:
        paths = tuple(sorted(set(changed.get(sha, []))))
        key = (paths, sha in stamp_only)
        if key not in selections:
            selections[key] = imp.select(list(paths), repo, stamp_only=key[1], idx=idx)
        extra = [t for t in (owed or {}).get(sha, []) if (Path(repo) / t).is_file()]
        per[sha] = sorted(set(selections[key].tests) | set(extra))
    union = sorted({t for ts in per.values() for t in ts})
    todo = [t for t in union if not cache.hit(t, idx)]
    runner = runner or pytest_runner(repo)
    if getattr(runner, "checkpoint", False):
        lock = threading.Lock()

        def save_pass(files: list[str]) -> None:
            with lock:
                for t in files:
                    cache.record(t, idx, True)
                cache.save()
        runner.on_pass = save_pass
    now = int(time.time())
    base = {"tip": tip, "ts": now, "ran": len(todo), "cached": len(union) - len(todo),
            "selection_groups": len(selections)}
    try:
        failing = runner(todo) if todo else []
    except Incomplete as exc:
        out = {s: {**base, "verdict": "unverified", "reason": str(exc)[:200]} for s in commits}
        _store(ledger, out)
        return out
    bad_files = {f.split("::")[0] for f in failing}
    for t in todo:
        if t in bad_files:
            cache.record(t, idx, False)
        elif not getattr(runner, "checkpoint", False):
            # Injected runners use the complete-result contract. The real
            # runner checkpoints only independently successful invocations.
            cache.record(t, idx, True)
    cache.save()
    new = attrib.new_failures(failing, quarantine)
    quarantined = [f for f in failing if f not in new]
    out: dict[str, dict] = {}
    if not new:
        out = {s: {**base, "verdict": "certified", "tests": len(per[s]), "quarantined": quarantined}
               for s in commits}
    else:
        culprit = attrib.first_bad(commits, lambda s: fails_at(s, new)) if fails_at else None
        seen = False
        for s in commits:
            if culprit is None:  # cannot attribute: suspect exactly the commits that reach a failing file
                hit = bad_files & set(per[s])
                out[s] = ({**base, "verdict": "suspect", "tests": sorted(new)} if hit
                          else {**base, "verdict": "certified", "tests": len(per[s]), "quarantined": quarantined})
            elif s == culprit:
                seen = True
                out[s] = {**base, "verdict": "failed", "tests": sorted(new)}
            else:
                out[s] = ({**base, "verdict": f"blocked-by-{culprit}"} if seen
                          else {**base, "verdict": "certified", "tests": len(per[s]), "quarantined": quarantined})
    _store(ledger, out)
    return out


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=120, check=True).stdout


def _show(spec: str) -> str | None:
    res = subprocess.run(["git", "show", spec], cwd=ROOT, capture_output=True, text=True, timeout=120)
    return res.stdout if res.returncode == 0 else None


def _consume_cli(args) -> int:
    ledger = ledger_path()
    if pending_deferrals(ledger):
        subprocess.run(["git", "fetch", "-q", "origin", "develop"], cwd=ROOT, timeout=300, check=False)
        tip = _git("rev-parse", "origin/develop").strip()
        with tempfile.TemporaryDirectory(prefix="sc-consume-") as tmp:
            wt = Path(tmp) / "wt"
            subprocess.run(["git", "worktree", "add", "--detach", str(wt), tip], cwd=ROOT,
                           capture_output=True, check=True, timeout=120)
            try:
                cache_path = imp.default_cache_path()
                cache = rc.ResultCache(cache_path.with_name("sc-result-cache.json") if cache_path else None)
                out = consume(repo=wt, tip=tip, ledger=ledger, cache=cache,
                              runner=pytest_runner(wt, args.shards, args.timeout, args.wait))
            finally:
                subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=ROOT,
                               capture_output=True, check=False, timeout=120)
        for sha, v in out.items():
            print(f"{sha[:12]} {v['verdict']}")
    still = stale_deferrals(ledger, args.max_age)
    if still:
        print(f"STALE deferrals (> {args.max_age:g}s): {', '.join(k[:12] for k in still)}", file=sys.stderr)
    return 1 if still else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--base", required=True)
    run.add_argument("--tip", default="HEAD")
    run.add_argument("--shards", type=int, default=DEFAULT_SHARDS)
    run.add_argument("--timeout", type=float, default=600.0, help="execution seconds per pytest process")
    run.add_argument("--wait", type=float, default=600.0, help="permit queue seconds (not test budget)")
    con = sub.add_parser("consume", help="certify every pending ship deferral at origin/develop")
    con.add_argument("--shards", type=int, default=DEFAULT_SHARDS)
    con.add_argument("--timeout", type=float, default=600.0)
    con.add_argument("--wait", type=float, default=600.0)
    con.add_argument("--max-age", type=float, default=7200.0, help="seconds before a deferral counts as stale")
    st = sub.add_parser("status")
    st.add_argument("sha")
    args = parser.parse_args(argv)
    if args.cmd == "status":
        records = _load(ledger_path())
        matches = [args.sha] if args.sha in records else [k for k in records if k.startswith(args.sha)]
        if not args.sha or len(matches) != 1:
            print("ambiguous SHA prefix; use full SHA" if len(matches) > 1 else "no verdict")
            return 1
        entry = records[matches[0]]
        print(json.dumps({"sha": matches[0], **entry}))
        return 0 if entry["verdict"] == "certified" else 1
    if args.cmd == "consume":
        return _consume_cli(args)
    tip = _git("rev-parse", args.tip).strip()
    if tip != _git("rev-parse", "HEAD").strip() or _git("status", "--porcelain").strip():
        print("UNVERIFIED: batch requires a clean checkout of the exact requested tip", file=sys.stderr)
        return 1
    commits = _git("rev-list", "--reverse", "--no-merges", f"{args.base}..{tip}").split()
    changed = {c: _git("diff-tree", "--no-commit-id", "--name-only", "-r", c).split() for c in commits}
    for c in commits:  # a provably config-only pyproject.toml edit is not a suite-wide change
        if "pyproject.toml" in changed[c]:
            changed[c] = imp.narrow_pyproject(changed[c], _show(f"{c}^:pyproject.toml"), _show(f"{c}:pyproject.toml"))
    stamps = {c for c in commits if imp.version_stamp_only(_git("show", "-U0", "--format=", c))}
    cache_path = imp.default_cache_path()
    cache = rc.ResultCache(cache_path.with_name("sc-result-cache.json") if cache_path else None)
    out = certify(commits, changed, tip=tip, runner=pytest_runner(ROOT, args.shards, args.timeout, args.wait), ledger=ledger_path(),
                  cache=cache, fails_at=worktree_fails_at(), stamp_only=stamps)
    for sha, v in out.items():
        print(f"{sha[:12]} {v['verdict']}")
    return 0 if all(v["verdict"] == "certified" for v in out.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
