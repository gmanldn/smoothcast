#!/usr/bin/env python3
"""p50/p95 per ship/finish phase and the top time sinks (#2343).

Reads the local ring written by ``scripts/ci/ship_telemetry.py`` and, with
``--prs N``, adds PR open-to-merge latency from GitHub (the only history that
exists before the ring is populated).

    python3 scripts/ci/ship_report.py [--ring PATH] [--prs 100] [--json]
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ship_telemetry  # noqa: E402


def pct(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * fraction))], 2)


def load(path: Path) -> list[dict]:
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("phases"), dict):
                rows.append(row)
    except OSError:
        pass
    return rows


def summarize(rows: list[dict], pr_seconds: list[float] | None = None) -> dict:
    samples: dict[str, list[float]] = collections.defaultdict(list)
    refusals: collections.Counter = collections.Counter()
    retries = 0
    for row in rows:
        key = row.get("cmd", "?")
        samples[f"{key}.total"].append(float(row.get("total") or 0))
        for name, secs in row["phases"].items():
            samples[f"{key}.{name}"].append(float(secs))
        retries += int(row.get("retries") or 0)
        if row.get("exit"):
            refusals[str(row.get("refusal") or f"exit {row['exit']}")] += 1
    if pr_seconds:
        samples["pr.open_to_merge"] = list(pr_seconds)
    phases = {k: {"n": len(v), "p50": pct(v, 0.5), "p95": pct(v, 0.95), "sum": round(sum(v), 1)}
              for k, v in samples.items()}
    sinks = sorted((k for k in phases if not k.endswith(".total") and k != "pr.open_to_merge"),
                   key=lambda k: -phases[k]["sum"])[:3]
    return {"runs": len(rows), "retries": retries, "phases": phases, "top_sinks": sinks,
            "refusals": refusals.most_common(5)}


def render(summary: dict) -> str:
    lines = [f"{summary['runs']} ship/finish runs; {summary['retries']} PATCH reallocation retries",
             f"{'phase':<24}{'n':>5}{'p50 s':>10}{'p95 s':>10}{'total s':>10}"]
    for name, stat in sorted(summary["phases"].items()):
        lines.append(f"{name:<24}{stat['n']:>5}{stat['p50']:>10}{stat['p95']:>10}{stat['sum']:>10}")
    lines.append("top time sinks: " + (", ".join(summary["top_sinks"]) or "none recorded"))
    for text, count in summary["refusals"]:
        lines.append(f"  refused x{count}: {text}")
    return "\n".join(lines)


def pr_latencies(limit: int) -> list[float]:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import agent_flow_report as flow
    out = []
    for pr in flow.fetch(limit):
        try:
            out.append((flow._time(pr["mergedAt"]) - flow._time(pr["createdAt"])).total_seconds())
        except (KeyError, TypeError, ValueError):
            continue
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ring", type=Path, default=None)
    parser.add_argument("--prs", type=int, default=0, help="also use N merged PRs' open-to-merge time")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    ring = args.ring or ship_telemetry.ring_path()
    rows = load(ring) if ring else []
    summary = summarize(rows, pr_latencies(args.prs) if args.prs else None)
    print(json.dumps(summary, indent=2) if args.json else render(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
