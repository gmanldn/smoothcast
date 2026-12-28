#!/usr/bin/env python3
"""Render ``docs/SCOREBOARD.md``: eight outcome numbers in place of ticket counts (#9221).

The page is a pure function of committed files, so ``--check`` only goes red when
a source changed without a re-render; it never depends on today's date.

Sources:

* ``data/devices/*.yaml``: one record per physical receiver (``qualify_device.py``).
* ``data/scoreboard/{renderers,corpus,clean_install}.json``:
  ``{"measured": "YYYY-MM-DD", "value": "text"}``, written by the ticket that
  produces the number. Absent means "not measured".
* ``docs/start-latency-baseline.json`` (#9212) and ``docs/queue-journal-baseline.json``
  (#9375): the figures their ratchets compare against, with the runner they came from.
* ``data/scoreboard/open_p0.json``: the open P0 snapshot taken by ``--refresh``.
* ``data/mesh_basics.yml``: how many of the mesh promises are proven (#9315).
"""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import render_mesh_basics as mesh_basics

REPO = "gmanldn/smoothcast"
PAGE = "docs/SCOREBOARD.md"
DEVICES = "data/devices"
SNAPSHOTS = "data/scoreboard"
P0_SOURCE = f"{SNAPSHOTS}/open_p0.json"
NOT_MEASURED = "not measured"
RECEIVERS = "Physical receivers with a record"
OPEN_P0 = "Open P0 issues"
FIRST_SEGMENT = "docs/start-latency-baseline.json"
QUEUE_EDIT = "docs/queue-journal-baseline.json"
MESH = "data/mesh_basics.yml"
MESH_PROVEN = "Mesh promises proven"
# row label, snapshot file, issues that will produce it
PENDING = (
    ("Software renderers passing", "renderers.json", "#9204, #9205"),
    ("Corpus files with a non-refusal, conforming outcome", "corpus.json", "#9202, #9203"),
    ("Clean-install checks passing per platform", "clean_install.json", "#9228"),
)


def _load(path: Path) -> dict | None:
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    date.fromisoformat(data["measured"])  # a snapshot without a real date is an error
    return data


def _receivers(root: Path) -> tuple[str, str, str]:
    records = sorted((root / DEVICES).glob("*.yaml"))
    if not records:
        return NOT_MEASURED, NOT_MEASURED, f"`{DEVICES}/` (no records yet)"
    dates = []
    for record in records:
        found = re.search(r"^date: ['\"]?(\d{4}-\d{2}-\d{2})", record.read_text("utf-8"), re.M)
        if not found:
            raise ValueError(f"{record.name}: record has no date")
        dates.append(found[1])
    return str(len(records)), max(dates), f"`{DEVICES}/`"


def _mesh_promises(root: Path) -> tuple[str, str, str]:
    path = root / MESH
    if not path.is_file():
        return NOT_MEASURED, NOT_MEASURED, f"`{MESH}`"
    doc = mesh_basics.load(path)
    counts = mesh_basics.summary(doc)
    measured = date.fromisoformat(doc["measured"]).isoformat()
    return f"{counts['proven']} of {counts['promises']}", measured, f"`{MESH}`"


def _runner(name: str) -> str:
    """Budgets are set for the hosted runner, so a figure from any other computer says so."""
    return "hosted runner" if name.startswith("github-") else "one local computer; hosted figure owed"


def _baseline(root: Path, source: str, producer: str, words) -> tuple[str, str, str]:
    path = root / source
    if not path.is_file():
        return NOT_MEASURED, NOT_MEASURED, f"`{source}` (from {producer})"
    data = json.loads(path.read_text(encoding="utf-8"))
    return f"{words(data)} ({_runner(data['runner'])})", date.fromisoformat(data["date"]).isoformat(), f"`{source}`"


def _first_segment(data: dict) -> str:
    cases = data["medians_s"].values()
    return f"{median(cases):.1f}, slowest of {len(cases)} cases {max(cases):.1f}"


def _queue_edit(data: dict) -> str:
    return " and ".join(f"{data['writers'][n]['p95_ms']:.0f} ms with {n} {who}"
                        for n, who in (("1", "person"), ("8", "people")))


def rows(root: Path) -> list[tuple[str, str, str, str]]:
    """(measure, value, date measured, source) for each of the eight numbers."""
    table = [(RECEIVERS, *_receivers(root))]
    for label, name, producer in PENDING:
        source = f"{SNAPSHOTS}/{name}"
        data = _load(root / source)
        table.append((label, str(data["value"]), data["measured"], f"`{source}`") if data else
                     (label, NOT_MEASURED, NOT_MEASURED, f"`{source}` (from {producer})"))
    table.insert(3, ("Median seconds to first segment", *_baseline(root, FIRST_SEGMENT, "#9212", _first_segment)))
    table.insert(4, ("Queue edit saved, 95 of 100 within", *_baseline(root, QUEUE_EDIT, "#9375", _queue_edit)))
    data = _load(root / P0_SOURCE)
    if data is None:
        table.append((OPEN_P0, NOT_MEASURED, NOT_MEASURED, f"`{P0_SOURCE}`"))
    else:
        value = str(data["open"])
        if data["open"]:
            age = date.fromisoformat(data["measured"]) - date.fromisoformat(data["oldest_created"])
            value += f", oldest {age.days} days"
        table.append((OPEN_P0, value, data["measured"], f"`{P0_SOURCE}`"))
    table.append((MESH_PROVEN, *_mesh_promises(root)))
    return table


def render(root: Path) -> str:
    lines = [
        "# Outcome scoreboard",
        "",
        "Eight numbers that say whether SmoothCast works. Generated by",
        "`python3 scripts/ci/render_scoreboard.py`; do not edit by hand.",
        '"not measured" means there is no source yet, not zero.',
        "",
        "| Measure | Value | Date measured | Source |",
        "| --- | --- | --- | --- |",
    ]
    lines += ["| " + " | ".join(cell.replace("|", "/").replace("\n", " ") for cell in row) + " |"
              for row in rows(root)]
    return "\n".join(lines) + "\n"


def open_p0_issues(repo: str) -> list[str]:
    """Creation dates of the open issues labelled P0, through the REST API."""
    done = subprocess.run(
        ["gh", "api", "--paginate", f"repos/{repo}/issues?state=open&labels=P0&per_page=100",
         "--jq", ".[] | select(.pull_request | not) | .created_at"],
        capture_output=True, text=True, timeout=120, check=True)
    return done.stdout.split()


def refresh(root: Path, created: list[str], today: date) -> None:
    snapshot = {"measured": today.isoformat(), "open": len(created),
                "oldest_created": min(created)[:10] if created else None}
    path = root / P0_SOURCE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="fail if the committed page is stale")
    mode.add_argument("--refresh", action="store_true",
                      help="take a new open P0 snapshot from GitHub, then render")
    args = parser.parse_args(argv)
    if args.refresh:
        refresh(root, open_p0_issues(REPO), date.today())
    page, target = render(root), root / PAGE
    if not args.check:
        target.write_text(page, encoding="utf-8")
        print(f"wrote {PAGE}")
        return 0
    if target.is_file() and target.read_text(encoding="utf-8") == page:
        print(f"{PAGE} is current")
        return 0
    print(f"{PAGE} is stale; run python3 scripts/ci/render_scoreboard.py", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
