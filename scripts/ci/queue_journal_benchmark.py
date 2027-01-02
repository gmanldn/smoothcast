#!/usr/bin/env python3
"""Time queue moves from command to acknowledgement with the durable journal on (#9375).

    python3 scripts/ci/queue_journal_benchmark.py                 # print the numbers
    python3 scripts/ci/queue_journal_benchmark.py --check         # p95 budgets and 30% p50 ratchet
    python3 scripts/ci/queue_journal_benchmark.py --write         # record the baseline
    python3 scripts/ci/queue_journal_benchmark.py --summary       # JSON, for a scoreboard

The journal lives in a temporary directory inside the checkout (or
``SMOOTHCAST_BENCHMARK_DIR``): ``/tmp`` is often RAM, where a sync costs nothing.
No portal, daemon or receiver is involved. The budgets are stated for the hosted Ubuntu runner.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import platform
import random
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
# SMOOTHCAST_BENCHMARK_SRC names another source tree, to compare before with after.
sys.path.insert(0, os.environ.get("SMOOTHCAST_BENCHMARK_SRC") or str(ROOT / "src"))
import room_service

BASELINE = ROOT / "docs" / "queue-journal-baseline.json"
SCHEMA = 1
MOVES, QUEUE_ITEMS = 2000, 20
BUDGET_P95_MS = {"1": 15.0, "8": 25.0}
MIN_EDITS_PER_COMMIT = 4.0  # eight writers
WORSENING = 0.30
ROUNDS = 3


def default_runner() -> str:
    hosted = "github-hosted" if os.environ.get("GITHUB_ACTIONS") else "local"
    return os.environ.get("SMOOTHCAST_BENCHMARK_RUNNER") or hosted


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, int(len(ordered) * fraction + 0.999999) - 1)]


def plain_syncs(folder: Path, commits: int) -> list[float]:
    """Milliseconds for the disk work of each commit, without the journal: the yardstick for this disk now."""
    line, mark, scratch, took = b"x" * 200 + b"\n", folder / "plain-mark", folder / "plain-mark.new", []
    with (folder / "plain-log").open("ab", buffering=0) as log:
        for _ in range(commits):
            start = time.perf_counter()
            log.write(line)
            os.fsync(log.fileno())
            with scratch.open("wb", buffering=0) as new:
                new.write(line)
                os.fsync(new.fileno())
            os.replace(scratch, mark)
            if os.name != "nt":  # Windows cannot sync the folder itself
                held = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(held)
                finally:
                    os.close(held)
            took.append((time.perf_counter() - start) * 1000)
    return took


def measure(writers: int, moves: int = MOVES) -> dict:
    with tempfile.TemporaryDirectory(prefix=".sc-queue-journal-",
                                     dir=os.environ.get("SMOOTHCAST_BENCHMARK_DIR") or ROOT) as folder:
        room = room_service.RoomService()
        room.start_journal(Path(folder) / "room-journal.log")
        items = [f"/films/{n:02}.mp4" for n in range(QUEUE_ITEMS)]
        for item in items:
            assert room.command({"kind": "add", "key": f"seed:{item}", "item": item})["ok"]
        latencies: list[float] = []
        failures: list[str] = []
        fsyncs = [0]
        real = os.fsync

        def counted(fd):
            fsyncs[0] += 1
            real(fd)

        def writer(number: int) -> None:
            pick = random.Random(number)
            for step in range(moves // writers):
                command = {"kind": "move", "key": f"{number}:{step}", "item": pick.choice(items),
                           "index": pick.randrange(QUEUE_ITEMS)}
                start = time.perf_counter()
                result = room.command(command)
                latencies.append((time.perf_counter() - start) * 1000)
                if not result["ok"]:
                    failures.append(result["reason"])

        half = max(1, moves // writers // 2)  # about as many commits as the edits below will need
        plain = plain_syncs(Path(folder), half)
        before = getattr(room.queue.journal, "commits", None)
        os.fsync = counted
        try:
            threads = [threading.Thread(target=writer, args=(n,)) for n in range(writers)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            os.fsync = real
        plain += plain_syncs(Path(folder), half)
    if failures or len(latencies) != moves // writers * writers:
        raise RuntimeError(f"benchmark edits failed: {failures[:3]} ({len(latencies)} acknowledged)")
    row = {"p50_ms": round(percentile(latencies, 0.50), 2),
           "p95_ms": round(percentile(latencies, 0.95), 2),
           "p99_ms": round(percentile(latencies, 0.99), 2),
           "disk_p50_ms": round(percentile(plain, 0.50), 2), "disk_p95_ms": round(percentile(plain, 0.95), 2),
           "edits": len(latencies), "fsync_calls": fsyncs[0]}
    if before is not None:
        commits = room.queue.journal.commits - before
        row["commits"] = commits
        row["edits_per_commit"] = round(len(latencies) / commits, 2)
    return row


def run(runner: str, moves: int = MOVES) -> dict:
    return {"schema": SCHEMA, "date": datetime.date.today().isoformat(), "runner": runner,
            "profile": {"machine": platform.machine(), "python": platform.python_version()},
            "writers": {name: measure(int(name), moves) for name in BUDGET_P95_MS}}


def evaluate(report: dict, baseline: dict | None = None, *, slack: float = 1.0) -> list[str]:
    """Why *report* misses a budget or regressed; the p50 ratchet compares like runners only."""
    problems = []
    for name, row in report["writers"].items():
        if row["p95_ms"] > BUDGET_P95_MS[name] * slack:
            problems.append(f"{name} writer(s): p95 {row['p95_ms']} ms is over "
                            f"{BUDGET_P95_MS[name] * slack:g} ms")
        old = (baseline or {}).get("writers", {}).get(name)
        if old and report["runner"] == baseline["runner"] and row["p50_ms"] > old["p50_ms"] * (1 + WORSENING):
            problems.append(f"{name} writer(s): p50 regressed {old['p50_ms']} -> {row['p50_ms']} ms")
    eight = report["writers"].get("8", {})
    if eight.get("edits_per_commit", MIN_EDITS_PER_COMMIT) < MIN_EDITS_PER_COMMIT:
        problems.append(f"8 writers: only {eight['edits_per_commit']} edits per group commit")
    return problems


def gate(runner: str, baseline: dict, *, slack: float = 1.0, measure=run) -> tuple[dict, list[str]]:
    """The last report and why it fails. Only a relative p50 regression is measured again, at most twice:
    a shared runner's disk can be slow for one run, slower code is slow in all of them.
    A missed budget or too few edits per commit fails at once."""
    for _ in range(ROUNDS):
        report = measure(runner)
        problems = evaluate(report, baseline, slack=slack)
        if not problems or evaluate(report, slack=slack):
            break
    return report, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group()
    for name in ("check", "write", "summary"):
        action.add_argument(f"--{name}", action="store_true")
    parser.add_argument("--runner", default=default_runner())
    args = parser.parse_args(argv)
    problems: list[str] = []
    if args.check:
        report, problems = gate(args.runner, json.loads(BASELINE.read_text("utf-8")))
    else:
        report = run(args.runner)
    if args.summary:
        print(json.dumps({"queue_edit_p95_ms": report["writers"]["8"]["p95_ms"],
                          "runner": args.runner}))
        return 0
    print(json.dumps(report, indent=2))
    if args.write:
        BASELINE.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
