#!/usr/bin/env python3
"""Render docs/PARITY.md from data/parity.yml and check the evidence (#9324).

The data file lists what people expect from a media player and library, what
VLC, Jellyfin and Plex do, and what SmoothCast does today.  A SmoothCast
``yes`` must name a test that exists and is not unconditionally skipped; every
other SmoothCast status must name a tracking issue.

    python3 scripts/ci/render_parity.py           # rewrite docs/PARITY.md
    python3 scripts/ci/render_parity.py --check   # fail when it is stale or invalid
    python3 scripts/ci/render_parity.py --summary # counts as JSON, for a scoreboard
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "data" / "parity.yml"
PAGE = REPO / "docs" / "PARITY.md"
RIVALS = ("vlc", "jellyfin", "plex")
RIVAL_NAMES = {"vlc": "VLC", "jellyfin": "Jellyfin", "plex": "Plex"}
RIVAL_STATUSES = ("yes", "partial", "no")
OWN_STATUSES = ("yes", "partial", "module-only", "no")
MARK = {"yes": "Yes", "partial": "Partly", "module-only": "Built, not reachable", "no": "No"}
RECALLED = "recalled"
ISSUES = "https://github.com/gmanldn/smoothcast/issues/"


def load(path: Path = DATA) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def rows(doc: dict):
    for group in doc.get("groups") or []:
        for row in group.get("rows") or []:
            yield group.get("name"), row


def _skip_only(node: ast.AST) -> bool:
    """True for a bare ``pytest.mark.skip`` (with or without a reason)."""
    target = node.func if isinstance(node, ast.Call) else node
    return isinstance(target, ast.Attribute) and target.attr == "skip"


def evidence_problem(evidence: object, repo: Path = REPO) -> str | None:
    """Why this evidence cannot count, or None when it names a real, runnable test."""
    if not isinstance(evidence, str) or "::" not in evidence:
        return "evidence must look like tests/test_x.py::test_name"
    name, _, test = evidence.partition("::")
    path = (repo / name).resolve()
    if (repo / "tests").resolve() not in path.parents:
        return f"{name} is not under tests/"
    if not path.is_file():
        return f"{name} does not exist"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == test:
            if any(_skip_only(item) for item in node.decorator_list):
                return f"{evidence} is skipped"
            return None
    return f"{name} has no test named {test}"


def problems(doc: dict, repo: Path = REPO) -> list[str]:
    out: list[str] = []
    sources = doc.get("sources") or {}
    if not doc.get("date"):
        out.append("the file states no date")
    seen: set[str] = set()
    for group, row in rows(doc):
        feature = row.get("feature")
        where = f"{group} / {feature}"
        if not feature or feature in seen:
            out.append(f"{where}: feature name is missing or repeated")
        seen.add(feature)
        for rival in RIVALS:
            cell = row.get(rival) or {}
            if cell.get("status") not in RIVAL_STATUSES:
                out.append(f"{where}: {rival} status must be one of {', '.join(RIVAL_STATUSES)}")
            source = cell.get("source")
            if source not in sources:
                out.append(f"{where}: {rival} names no known source")
            elif source != RECALLED and sources[source].get("rival") != rival:
                out.append(f"{where}: {rival} cites a page about {sources[source].get('rival')}")
        own = row.get("smoothcast") or {}
        status = own.get("status")
        if status not in OWN_STATUSES:
            out.append(f"{where}: SmoothCast status must be one of {', '.join(OWN_STATUSES)}")
        elif status == "yes":
            reason = evidence_problem(own.get("evidence"), repo)
            if reason:
                out.append(f"{where}: {reason}")
        elif not isinstance(own.get("issue"), int) or own["issue"] <= 0:
            out.append(f"{where}: a {status} row needs a tracking issue number")
    return out


def summary(doc: dict) -> dict:
    counts = {name: {status: 0 for status in RIVAL_STATUSES} for name in RIVALS}
    counts["smoothcast"] = {status: 0 for status in OWN_STATUSES}
    total = rechecked = 0
    for _group, row in rows(doc):
        total += 1
        for rival in RIVALS:
            cell = row[rival]
            counts[rival][cell["status"]] += 1
            rechecked += cell["source"] != RECALLED
        counts["smoothcast"][row["smoothcast"]["status"]] += 1
    return {"date": doc["date"], "rows": total, "counts": counts,
            "rival_cells": total * len(RIVALS), "rival_cells_checked": rechecked}


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _rival(cell: dict, order: list[str]) -> str:
    text = MARK[cell["status"]]
    source = cell["source"]
    text += " †" if source == RECALLED else f" [{order.index(source) + 1}]"
    if cell.get("note"):
        text += f" ({cell['note']})"
    return _cell(text)


def _own(cell: dict) -> str:
    text = f"**{MARK[cell['status']]}**"
    if cell.get("note"):
        text += f": {cell['note']}"
    if cell.get("evidence"):
        text += f" · `{cell['evidence']}`"
    if cell.get("issue"):
        text += f" · [#{cell['issue']}]({ISSUES}{cell['issue']})"
    return _cell(text)


def render(doc: dict) -> str:
    info = summary(doc)
    counts = info["counts"]
    order = [key for key in doc["sources"] if key != RECALLED]
    lines = [
        "# How SmoothCast compares with VLC, Jellyfin and Plex",
        "",
        "<!-- Generated by scripts/ci/render_parity.py from data/parity.yml. Do not edit by hand. -->",
        "",
        f"As of {doc['date']}. {info['rows']} features people expect from a media player and library.",
        "",
        "How to read it:",
        "",
        "- **Yes** for SmoothCast means a named test exercises it. Without a test it is not a yes.",
        "- **Built, not reachable** means the code and its tests exist but nothing in the web product uses it yet.",
        "- Every SmoothCast answer other than yes links the issue that tracks it.",
        f"- Rival answers marked with a number cite the rival's own page, listed at the end. "
        f"Answers marked † ({info['rival_cells'] - info['rival_cells_checked']} of {info['rival_cells']}) "
        "are from general knowledge of the product and were not re-read against its documentation on this date.",
        *(f"- Every {RIVAL_NAMES[rival]} answer marked † needs a person to check it: {why}."
          for rival, why in (doc.get("needs_person") or {}).items()),
        "",
        "## Summary",
        "",
        "| | Yes | Partly | Built, not reachable | No |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for rival in RIVALS:
        row = counts[rival]
        lines.append(f"| {RIVAL_NAMES[rival]} | {row['yes']} | {row['partial']} | n/a | {row['no']} |")
    own = counts["smoothcast"]
    lines.append(f"| SmoothCast | {own['yes']} | {own['partial']} | {own['module-only']} | {own['no']} |")
    for group in doc["groups"]:
        lines += ["", f"## {group['name']}", "",
                  "| Feature | VLC | Jellyfin | Plex | SmoothCast |", "| --- | --- | --- | --- | --- |"]
        for row in group["rows"]:
            lines.append("| " + " | ".join(
                [_cell(row["feature"]), *(_rival(row[rival], order) for rival in RIVALS),
                 _own(row["smoothcast"])]) + " |")
    lines += ["", "## Rival pages cited", ""]
    for index, key in enumerate(order, 1):
        source = doc["sources"][key]
        lines.append(f"{index}. {RIVAL_NAMES[source['rival']]}: <{source['url']}> "
                     f"(copy retrieved: {source.get('retrieved') or 'unknown'})")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args(argv)
    doc = load()
    found = problems(doc)
    if found:
        print("\n".join(f"parity: {line}" for line in found), file=sys.stderr)
        return 1
    if args.summary:
        print(json.dumps(summary(doc), indent=2, sort_keys=True))
        return 0
    page = render(doc)
    if args.check:
        if not PAGE.is_file() or PAGE.read_text(encoding="utf-8") != page:
            print("parity: docs/PARITY.md is stale; run scripts/ci/render_parity.py", file=sys.stderr)
            return 1
        return 0
    PAGE.write_text(page, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
