#!/usr/bin/env python3
"""One entry point for agents: pick work, claim it safely, ship it fast.

    python3 scripts/agent.py board            who holds what, hot files, CI head
    python3 scripts/agent.py next [--lane L]  best ticket that collides with nobody
    python3 scripts/agent.py claim N          atomic claim (loser backs off)
    python3 scripts/agent.py ship [--skip-checks]  publish ticket branch and complete PR
    python3 scripts/agent.py done N --why .. --checklist ..   evidence + release

Design: docs/agents/coordination.md. Claims live in structured issue comments
(``<!-- sc-claim v1 ... -->``) and legacy free-text "Claim:" comments are read
too, because every agent posts as one GitHub user and never sets an assignee.
Never launches a GUI, never force-pushes, never closes without ``--close``.
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures
from datetime import datetime, timedelta, timezone
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_adopt
import agent_dispatch
import agent_repair
import agent_leases
import queue_health
import agent_network
import agent_snapshot
import gh_tally
import ticket_digest as td
from ci import hold_ledger, ship_patch, changelog, closure_evidence, process_budget, ship_slots, ship_telemetry, finish_resolve, ship_impact, conflict_markers
from ci import regression_attribution, selective_receipt
from ci import tmp_clean
from ci import pipeline_lag
from ci import fast_gate
from ci import worktree_reaper

ROOT = Path(__file__).resolve().parents[1]
REPO = "gmanldn/smoothcast"
# Issue identity and product integration are separate authorities. Keep the
# current ledger until a coordinated migration can preserve ticket identities.
ISSUE_REPO = REPO
TTL_MIN, TTL_MAX = 30, 180
LEGACY_TTL = 45
HOT_MINUTES = 45
WORKER_SLOTS = 40
WORKER_LOOKAHEAD = 3 * WORKER_SLOTS
MAX_LIVE_CLAIMS = 6  # owner decision (2026-12-23, #8755): two sessions of 3 agents; supersedes #8746's 2
WORKER_ATTEMPTS = 3
SKIP_LABELS = {"epic", "icebox", "needs-human", "needs-split"}
TIER_SCORE = {"now": 300, "next": 200, "later": 100}
PRIORITY_SCORE = {"P0": 150, "P1": 50, "P2": 20, "P3": 0}
# Merge-friendly shared files every agent touches: never a reason to avoid a ticket.
SHARED = {"CHANGELOG.md", "pyproject.toml", "docs/complexity-baseline.json", ".github/workflows/verify.yml",
          "docs/a11y-baseline.json", "docs/silent-except-baseline.json"}
# Cheap static ratchets that a src/ or baseline change can silently trip (red heads so far).
# Every static ratchet belongs here: one left out is only reached when the pytest budget allows,
# and develop then collects a fresh violation per merge behind the recorded red one (#5622).
RATCHETS = ("tests/test_complexity_budget.py", "tests/test_a11y_inventory.py",
            "tests/test_no_silent_swallow.py", "tests/test_broad_except_ratchet.py",
            "tests/test_request_path_file_openers_ratchet.py", "tests/test_settings_key_literals.py",
            "tests/test_openapi_drift.py")
PLAN_FIRST = {"src/cast_session.py", "src/streamer.py", "src/startup_cleanup.py", "src/dlna.py"}
_MARK = re.compile(r"<!--\s*sc-(claim|release)\s+v1\s+([^>]*?)\s*-->")
_PATH = re.compile(r"(?<![\w/.-])((?:src|tests|scripts|setup|docs|packaging|fakecast|\.github)/[\w./-]+\.(?:py|md|yml|json|toml|sh))")
_BARE = re.compile(r"`([a-z_0-9]+\.py)`")
_DEPENDS = re.compile(r"depends on:?\s*((?:#\d+[\s,and]*)+)", re.IGNORECASE)


# ------------------------------------------------------------------ pure core
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def predicted_files(*texts: str, root: Path = ROOT) -> set[str]:
    """Source files a ticket will probably touch, from paths named in its text."""
    found: set[str] = set()
    for text in texts:
        found.update(_PATH.findall(text or ""))
        for bare in _BARE.findall(text or ""):
            if (root / "src" / bare).exists():
                found.add(f"src/{bare}")
    return lease_paths(found)


def claim_marker(agent: str, files: list[str], ttl: int, beat: float | None = None,
                 *, phase: str = "exclusive") -> str:
    paths = ",".join(sorted(files))
    # Old readers see no exclusive file paths, but still fence the issue.
    scope = (f"files= scope={paths} phase=work" if phase == "work"
             else f"files={paths} phase=ship" if phase == "ship" else f"files={paths}")
    return (f"<!-- sc-claim v1 agent={agent} ttl={ttl} beat={int(beat or time.time())} "
            f"{scope} -->")


def safe_claim_ttl(raw: str | int | None) -> int:
    """Malformed GitHub claim metadata never crashes the whole agent fleet.

    A malformed TTL gets the maximum supported lease, conservatively
    preventing duplicate work until that bounded lease naturally expires.
    """
    if raw is None:
        return 90
    try:
        value = int(raw)
    except (ValueError, TypeError):
        return TTL_MAX
    return min(max(value, TTL_MIN), TTL_MAX)


def proportional_ttl(files: set[str], requested: int | None = None) -> int:
    """Short default slices; explicit operator overrides keep legacy bounds."""
    if requested is not None:
        return safe_claim_ttl(requested)
    count = len(lease_paths(files))
    return 30 if count <= 1 else 45 if count <= 3 else 60


TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


def trusted_author(comment: dict) -> bool:
    """Only repository writers may arbitrate leases on the public issue tracker.

    Anyone can comment on a public issue, so an unprivileged account could
    otherwise forge a claim marker (denying the fleet a ticket for up to the
    maximum lease) or a release marker (stealing a live lease). GitHub always
    sets author_association on REST comments; synthetic comments that omit it
    keep the historical behaviour.
    """
    assoc = comment.get("author_association")
    return assoc is None or str(assoc).upper() in TRUSTED_ASSOCIATIONS


def parse_events(comments: list[dict]) -> list[dict]:
    """Claim/release events, structured and legacy, oldest first."""
    events = []
    for c in comments:
        if not trusted_author(c):
            continue
        body = c.get("body") or ""
        # One malformed comment must not crash every agent's claim scan.
        try:
            issue = c.get("issue") or int((c.get("issue_url") or "0").rsplit("/", 1)[-1] or 0)
            created = parse_time(c["created_at"])
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        marker = _MARK.search(body)
        if marker:
            fields = dict(p.split("=", 1) for p in marker.group(2).split() if "=" in p)
            # GitHub's created/updated timestamps are the lease clock.
            # A client's beat field is informative only: trusting it lets a
            # badly skewed clock create a near-permanent lock.
            try:
                updated = parse_time(c.get("updated_at") or c["created_at"])
            except (TypeError, ValueError, AttributeError):
                updated = created
            at = max(created, updated)
            events.append({"kind": marker.group(1), "issue": issue, "agent": fields.get("agent", "?"),
                           "at": at,
                           "ttl": (agent_leases.clamp_ship_ttl(fields.get("ttl")) if fields.get("phase") == "ship"
                                   else agent_leases.clamp_work_ttl(fields.get("ttl"))
                                   if fields.get("phase") == "work" and not fields.get("files")
                                   else safe_claim_ttl(fields.get("ttl"))),
                           "phase": ("work" if fields.get("phase") == "work" and not fields.get("files")
                                     else "ship" if fields.get("phase") == "ship" else "exclusive"),
                           "files": {f for f in (fields.get("scope", "") if fields.get("phase") == "work"
                                                 and not fields.get("files") else fields.get("files", "")).split(",") if f},
                           "id": c.get("id", 0)})
        elif re.match(r"\s*(?:\*\*)?claim\b", body, re.IGNORECASE) and "releas" not in body[:200].lower():
            events.append({"kind": "claim", "issue": issue, "agent": "legacy", "at": created,
                           "ttl": LEGACY_TTL, "files": predicted_files(body), "id": c.get("id", 0)})
        elif "claim released" in body.lower() or "releasing the claim" in body.lower() \
                or "release the claim" in body.lower() or "releasing my claim" in body.lower():
            events.append({"kind": "release", "issue": issue, "agent": "legacy", "at": created,
                           "ttl": 0, "files": set(), "id": c.get("id", 0)})
    # IDs record immutable publication order. A heartbeat edits an older
    # claim; ordering by updated_at would resurrect it after a release.
    return sorted(events, key=lambda e: e["id"])


def active_claims(events: list[dict], now: datetime) -> list[dict]:
    live: dict[tuple[int, str], dict] = {}
    for e in events:
        key = (e["issue"], e["agent"])
        if e["kind"] == "release":
            live.pop(key, None)
        else:
            live[key] = e
    return [e for e in live.values() if e["at"] + timedelta(minutes=e["ttl"]) > now]


# Version number allocation is isolated from ordinary ticket shipments (#873).
# Source identity remains independently guarded by the version-history check.
RELEASE_LANE = {"src/version.py"}


def lease_paths(files: set[str]) -> set[str]:
    """Fence ordinary source, docs and tests; exempt only named shared metadata."""
    return {f for f in files if f not in SHARED and f not in RELEASE_LANE}


def exclusive_paths(claim: dict) -> set[str]:
    """Work-phase scopes describe intent, not exclusive ownership."""
    return set() if claim.get("phase") == "work" else lease_paths(claim["files"])


AGENT_GATE_LOAD = 16.0      # same limits as the pytest permit gate (#7451)
AGENT_GATE_MEM_MIB = 1024


def host_pressure(load: float | None, mem_mib: int | None) -> str:
    """Why the host cannot take another agent now (empty when healthy or unmeasurable)."""
    if load is not None and load > AGENT_GATE_LOAD:
        return f"load1 {load:.1f} > {AGENT_GATE_LOAD:g}"
    if mem_mib is not None and mem_mib < AGENT_GATE_MEM_MIB:
        return f"MemAvailable {mem_mib} MiB < {AGENT_GATE_MEM_MIB} MiB"
    return ""


def cap_refusal(claims: list[dict], cap: int = MAX_LIVE_CLAIMS, load: float | None = None,
                mem_mib: int | None = None) -> str:
    """Why a new ticket may not start (empty = allowed).

    Only claims still working count: a ship-phase claim waits on integration and costs the
    host nothing. At the ceiling, or when the host is overloaded and someone is already
    working, a new agent waits. One agent may always start on a healthy or empty host.
    """
    working = [c for c in claims if c.get("phase") != "ship"]
    held = ", ".join(f"#{c['issue']} ({c['agent']})" for c in sorted(working, key=lambda c: c["issue"]))
    if len(working) >= cap:
        return (f"agent cap reached: {len(working)} working claims (max {cap}): {held}. "
                f"{len(claims) - len(working)} more are shipping and do not count. "
                "Finish or release one (agent.py finish) or let its lease expire; the laptop cannot carry more.")
    pressure = host_pressure(load, mem_mib)
    if working and pressure:
        return (f"host overloaded ({pressure}) with {len(working)} agent(s) working: {held}. "
                "Wait for load to fall rather than starting another agent.")
    return ""


def conflicts(issue: int, files: set[str], me: str, claims: list[dict]) -> list[str]:
    """Reasons another live claim blocks this ticket (empty means free)."""
    reasons = []
    files = lease_paths(files)
    for c in claims:
        if c["agent"] == me:
            continue
        if c["issue"] == issue:
            reasons.append(f"#{issue} already claimed by {c['agent']}")
        elif files & exclusive_paths(c):
            reasons.append(f"overlaps #{c['issue']} ({c['agent']}): {', '.join(sorted(files & lease_paths(c['files']))[:3])}")
    return reasons


def blockers(body: str, open_numbers: set[int]) -> list[int]:
    found = {int(n) for m in _DEPENDS.findall(body or "") for n in re.findall(r"#(\d+)", m)}
    return sorted(found & open_numbers)


def score(issue: dict, files: set[str], hot: set[str], me_claim: bool, slices: int,
          blocked: tuple[int, ...] = ()) -> tuple[int, list[str]]:
    labels = set(issue["labels"])
    why = []
    total = 0
    tier = next((t for t in TIER_SCORE if t in labels), None)
    release_p0 = tier is None and {"P0", "release-2.8.0"} <= labels
    total += TIER_SCORE.get(tier, TIER_SCORE["next"] if release_p0 else 150)
    why.append(tier or ("untiered release P0" if release_p0 else "untiered"))
    total += PRIORITY_SCORE.get(issue["priority"], 10)
    why.append(issue["priority"])
    bonus, reason = agent_dispatch.convergence_bonus(labels)
    if bonus:
        total += bonus
        why.append(reason)
    if "agent-ready" in labels:
        total += 60
        why.append("agent-ready")
    if "awaiting-verification" in labels:
        total -= 80
        why.append("queued for test-evidence review")
    if slices:
        total += 25
        why.append(f"{slices} slice(s) done: finish it")
    overlap = files & hot
    if overlap:
        total -= min(80, 40 * len(overlap))
        why.append(f"hot: {', '.join(sorted(overlap)[:2])} changed <{HOT_MINUTES}m ago")
    if files & PLAN_FIRST:
        why.append("plan-first module")
    if "in-flight" in labels and not me_claim:
        total -= 40
        why.append("labelled in-flight without a live claim: read the latest comments")
    if blocked:
        total -= 150  # soft: prose dependencies are often half-met when slices already shipped
        why.append("depends on open " + ", ".join(f"#{b}" for b in blocked))
    if me_claim:
        total += 1000
        why.append("your claim")
    return total, why


# Ticket routing lane (#858): an advisory, deterministic classification of how
# much reasoning a ticket needs. It selects no model, makes no purchase and
# switches nothing automatically; model price never overrides safety. Cheap
# lanes apply only to clear, bounded, low-risk work.
_HIGH_RISK = re.compile(
    r"(?i)\b(rollback|trust|credential|security|concurren\w*|migration|updater|"
    r"update|activation|ownership|atomic|lock|transaction|recovery|installer|"
    r"release|qualification|signing|handoff|fence|race)\b")
_PROD_PREFIXES = ("src/", "setup/", "scripts/")


def model_lane(issue: dict, files: set[str], *, failures: int = 0,
               live_lease: bool = False, blocked: tuple[int, ...] = ()
               ) -> tuple[str, list[str]]:
    """Recommend low/standard/high/blocked for a ticket, with reasons.

    Deterministic from ticket metadata alone. Unknown or ambiguous scope
    escalates rather than guessing a cheap model; repeated failures at the same
    acceptance escalate with a durable handover instead of a retry loop. A live
    lease or an open dependency is ``blocked`` (advisory: wait or coordinate).
    """
    labels = set(issue.get("labels") or [])
    prod = {f for f in files if f.startswith(_PROD_PREFIXES)}
    if live_lease:
        return "blocked", ["a live lease is held: do not duplicate; wait or coordinate"]
    if blocked:
        return "blocked", ["depends on open " + ", ".join(f"#{b}" for b in blocked)]
    text = f"{issue.get('title', '')}\n{issue.get('body', '')}"
    risk = []
    if _HIGH_RISK.search(text):
        risk.append("risk vocabulary (updater/trust/concurrency/security/release)")
    if prod & PLAN_FIRST:
        risk.append("plan-first module")
    if len(prod) >= 3:
        risk.append(f"{len(prod)} production modules (multi-module)")
    if failures >= 2:
        risk.append(f"{failures} failed attempts at the same acceptance: hand over, do not retry")
    if not files and not prod:
        risk.append("scope/acceptance unclear: read the issue before choosing a model")
    if risk:
        return "high", risk
    if files and all(f.startswith("docs/") for f in files):
        return "low", ["documentation-only change"]
    if len(prod) <= 1 and issue.get("priority") in {"P2", "P3"}:
        return "low", ["single production file, low priority, bounded"]
    if len(prod) <= 1 and "agent-ready" in labels and issue.get("priority") != "P0":
        return "low", ["single production file with an agent-ready brief"]
    if issue.get("priority") == "P0":
        return "standard", ["P0: not routed to the cheapest lane without a plan"]
    return "standard", ["ordinary bounded change; verify before claiming low cost"]


def lane_line(issue: dict, files: set[str], **kwargs) -> str:
    lane, reasons = model_lane(issue, files, **kwargs)
    return f"lane: {lane} — {', '.join(reasons)}"



def _repo_rel(path: Path, root: Path | None = None) -> str:
    """Repo-relative path with forward slashes on every platform, as git reports changed files."""
    return path.relative_to(ROOT if root is None else root).as_posix()


def tests_for(changed: list[str], tests: dict[str, str]) -> list[str]:
    """Tests worth running for a change, most relevant first: own and name-matched tests,
    then ratchets, then importers. Order is the priority order the gate schedules in."""
    direct = {f for f in changed if f.startswith("tests/") and f in tests}
    ratchets: set[str] = set()
    importers: set[str] = set()
    if any(f.startswith("src/") or f.endswith("-baseline.json") for f in changed):
        ratchets.update(r for r in RATCHETS if r in tests)
    for f in changed:
        if f.startswith("tests/"):
            continue
        if not f.endswith(".py"):  # data/doc/workflow files: tests that name the file
            importers.update(n for n, text in tests.items() if Path(f).name in text)
            continue
        if not f.startswith(("src/", "scripts/", "setup/")):
            continue
        mod = Path(f).stem
        pat = re.compile(rf"(^|\n)\s*(import {mod}\b|from {mod} import|.*[\"']{re.escape(f)}[\"'])")
        for name, text in tests.items():
            if Path(name).stem.startswith(f"test_{mod}"):
                direct.add(name)
            # Every alternative of pat holds one of these literals, and the regex costs
            # seconds over the whole suite without this prefilter (#8841).
            elif (mod in text or f in text) and pat.search(text):
                importers.add(name)
    ordered: list[str] = []
    for group in (direct, ratchets, importers):
        ordered += [n for n in sorted(group) if n not in ordered]
    return ordered


# ------------------------------------------------------------------- plumbing
def _mark_feed_stale() -> None:
    """After a write, no worker may reuse a scan that began before it (#6931)."""
    directory = _feed_cache_dir()
    if directory is None:
        return
    try:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / FEED_STALE_MARK).write_text(repr(time.time()))   # content, not mtime: mtime lags the clock
    except OSError:
        pass


# One issue or its comment pages, asked twice by one command, is read once (#6949).
_ISSUE_READ = re.compile(r"repos/[^/]+/[^/]+/issues/\d+(/comments\?per_page=100(&page=\d+)?)?")
_issue_memo: dict = {}   # path -> (monotonic, wall clock before the read, raw reply)


def _unwritten_since(directory: Path, when: float) -> bool:
    """True when no worker on this host has written through gh() since *when*."""
    try:
        return float((directory / FEED_STALE_MARK).read_text()) < when
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False


def gh(*args: str) -> object:
    writing = bool(_FEED_WRITE_FLAGS.intersection(args))
    if writing:
        _feed_memo.clear()      # a write may change the claim feed: the next read must be fresh
        _issue_memo.clear()
    key = args[0] if len(args) == 1 and _ISSUE_READ.fullmatch(args[0]) else None
    directory = _feed_cache_dir() if key else None     # SC_FEED_CACHE=off disables this memo too
    if directory is not None and (hit := _issue_memo.get(key)):
        if time.monotonic() - hit[0] < FEED_MEMO_S and _unwritten_since(directory, hit[1]):
            return json.loads(hit[2])                   # parsed afresh: callers cannot share mutations
    began = time.monotonic(), time.time()
    try:
        out = td._run_gh(["api", *args])
    finally:
        if writing:
            _mark_feed_stale()  # also on failure: the write may have landed
    value = json.loads(out) if out.strip() else None
    if directory is not None and value is not None:
        _issue_memo[key] = (*began, out)
    return value


_viewer_memo: list = []


def viewer_login() -> str | None:
    """The signed-in GitHub login, asked once per process; failures and empty answers are never remembered."""
    if _viewer_memo:
        return _viewer_memo[0]
    who = gh("user")
    login = who.get("login") if isinstance(who, dict) else None
    if isinstance(login, str) and login:
        _viewer_memo.append(login)
        return login
    return None


def gh_cli(*args: str) -> subprocess.CompletedProcess:
    """One stubbable seam for `gh` CLI calls (ticket PRs); tests replace it offline."""
    gh_tally.note(args)
    return subprocess.run(["gh", *args], cwd=ROOT, capture_output=True, text=True)


def agent_id() -> str:
    if os.environ.get("SC_AGENT"):
        return os.environ["SC_AGENT"]
    git_dir = Path(subprocess.run(["git", "rev-parse", "--absolute-git-dir"], cwd=ROOT, capture_output=True,
                                  text=True, check=True).stdout.strip())
    path = git_dir / "sc-agent-id"
    if not path.exists():
        path.write_text(f"agent-{uuid.uuid4().hex[:6]}\n")
    return path.read_text().strip()


def git(*args: str, check: bool = True) -> str:
    if args and args[0] in agent_network.REMOTE_OPERATIONS:
        r = agent_network.remote_command(list(args), cwd=ROOT)
        if r.returncode:
            guidance = agent_network.failure_guidance(args[0], r)
            if check:
                raise SystemExit(guidance)
            print(guidance, file=sys.stderr)
        return r.stdout
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if check and r.returncode:
        raise SystemExit(f"git {' '.join(args)} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


FEED_RECHECK_S = 600      # re-read this much recent history on every scan: it catches edits AND deletions
FEED_OVERLAP_S = 120      # re-read slack before the newest cached update, for clock and ordering skew
FEED_FULL_REFRESH_S = 1800  # a full read at least this often bounds any deletion the recheck window missed
FEED_MEMO_S = 15          # same-process reuse; any write through gh() clears it
FEED_SHARED_TTL_S = 8     # another worker's scan this fresh is reused; any write by any worker voids it (#6931)
FEED_STALE_MARK = "sc-feed-stale"
_FEED_WRITE_FLAGS = {"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"}
_feed_memo: dict = {}
_feed_dir_cache: list = []


def _fetch_feed(since: str, pages: int) -> list[dict]:
    """Every comment updated since *since*; refuses a feed that fills *pages* full pages."""
    out: list[dict] = []
    for page in range(1, pages + 1):
        chunk = gh(f"repos/{ISSUE_REPO}/issues/comments?since={since}&per_page=100&page={page}&sort=created")
        if not isinstance(chunk, list) or any(not isinstance(c, dict) for c in chunk):
            raise td.DigestError("GitHub returned an invalid global claim feed")
        if not chunk:
            return out  # An empty page is a complete feed, not saturation.
        out.extend(chunk)
        if len(chunk) < 100:
            return out
    raise td.DigestError(
        f"global claim feed exceeded {100 * pages} recent comments; "
        "refusing an incomplete conflict check")


def _feed_cache_dir() -> Path | None:
    """Where the shared incremental feed cache lives; None disables it (SC_FEED_CACHE=off)."""
    setting = os.environ.get("SC_FEED_CACHE", "")
    if setting == "off":
        return None
    if setting:
        return Path(setting)
    if not _feed_dir_cache:
        try:
            _feed_dir_cache.append(ROOT / git("rev-parse", "--git-common-dir").strip())
        except (OSError, subprocess.SubprocessError, SystemExit):
            _feed_dir_cache.append(None)
    return _feed_dir_cache[0]


def _stamp(c: dict) -> str:
    return str(c.get("updated_at") or c.get("created_at") or "")


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_feed_cache(path: Path) -> dict:
    """The cached feed, or an empty one when absent, unreadable or for another repo."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data["comments"]
        if (data["repo"] != ISSUE_REPO or not isinstance(rows, list)
                or any(type(c) is not dict or type(c.get("id")) is not int for c in rows)):
            raise ValueError("unusable cache")
        return {"hours": float(data["hours"]), "full_at": float(data["full_at"]),
                "scanned_at": float(data.get("scanned_at") or 0.0),
                "comments": {c["id"]: c for c in rows}}
    except (OSError, ValueError, KeyError, TypeError):
        return {"hours": 0.0, "full_at": 0.0, "scanned_at": 0.0, "comments": {}}   # corrupt means a full read, never an empty feed


def _write_feed_cache(path: Path, state: dict) -> None:
    body = json.dumps({"repo": ISSUE_REPO, "hours": state["hours"], "full_at": state["full_at"],
                       "scanned_at": state.get("scanned_at", 0.0),
                       "comments": list(state["comments"].values())}, separators=(",", ":"))
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, path)       # atomic: a concurrent reader sees the old or the new file, never half
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


FEED_TMP_STALE_S = 300


def _sweep_feed_tmp(directory: Path) -> None:
    """Remove ``sc-feed-cache.json.<pid>.tmp`` left by a writer that died, once old and its pid is gone (#5805)."""
    try:
        names = [p for p in directory.iterdir() if p.name.startswith("sc-feed-cache.json.") and p.name.endswith(".tmp")]
    except OSError:
        return
    for path in names:
        pid = path.name[len("sc-feed-cache.json."):-len(".tmp")]
        try:
            if not pid.isdigit() or time.time() - path.stat().st_mtime < FEED_TMP_STALE_S:
                continue
            if agent_leases.pid_alive(int(pid)):
                continue                    # the writer is still alive (or not ours to signal)
            path.unlink()
        except (OSError, ValueError):
            continue


def _locked_feed_cache(directory: Path):
    """Exclusive advisory lock on the cache; yields False when it cannot be taken in time."""
    from contextlib import contextmanager

    def try_lock(handle) -> bool:
        """One non-blocking exclusive attempt: fcntl.flock on POSIX, msvcrt.locking on Windows."""
        try:
            import fcntl
        except ImportError:
            import msvcrt
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                return False
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def unlock(handle) -> None:
        try:
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except (ImportError, OSError, ValueError):
            pass        # POSIX releases on close; a failed Windows unlock releases on close too

    @contextmanager
    def lock():
        try:
            directory.mkdir(parents=True, exist_ok=True)
            handle = open(directory / "sc-feed-cache.lock", "a+")
        except OSError:
            yield False
            return
        try:
            deadline = time.monotonic() + 30
            while not try_lock(handle):
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.05)
            try:
                yield True
            finally:
                unlock(handle)
        finally:
            handle.close()
    return lock()


def _shared_scan_fresh(directory: Path, state: dict, now: float) -> bool:
    age = now - state.get("scanned_at", 0.0)
    if not 0 <= age < FEED_SHARED_TTL_S:
        return False
    return _unwritten_since(directory, state["scanned_at"])


def recent_comments(hours: float = TTL_MAX / 60 + 0.5, pages: int = 12) -> list[dict]:
    """Comments updated in the last *hours*, the same answer as a full read of the feed.

    With the shared cache enabled this reads only what changed: every scan re-reads the last
    FEED_RECHECK_S of history (or since the newest cached update, if older). A comment updated
    in that range but absent from the read was deleted and is dropped, so a withdrawn
    provisional claim never stays live; an edit is seen because ``since`` filters on
    ``updated_at``. A full read happens when the cache is missing, corrupt, for another repo,
    too narrow, or older than FEED_FULL_REFRESH_S. A feed that fills *pages* still raises.
    """
    directory = _feed_cache_dir()
    if directory is None:
        return _fetch_feed(_iso(utcnow() - timedelta(hours=hours)), pages)
    memo = _feed_memo.get((hours, pages))
    if memo is not None and time.monotonic() - memo[0] < FEED_MEMO_S:
        return [dict(c) for c in memo[1]]
    now = utcnow()
    window_start = _iso(now - timedelta(hours=hours))
    with _locked_feed_cache(directory) as locked:
        if not locked:
            return _fetch_feed(window_start, pages)       # no safe shared state: read it all
        path = directory / "sc-feed-cache.json"
        _sweep_feed_tmp(directory)
        state = _read_feed_cache(path)
        comments = state["comments"]
        scan_began = time.time()
        full = (state["hours"] < hours or time.time() - state["full_at"] > FEED_FULL_REFRESH_S
                or time.time() < state["full_at"])
        if full:
            fetched = _fetch_feed(window_start, pages)
            comments = {c["id"]: c for c in fetched if type(c.get("id")) is int}
            state = {"hours": hours, "full_at": time.time(), "scanned_at": scan_began, "comments": comments}
        elif _shared_scan_fresh(directory, state, scan_began):
            pass                    # another worker read the feed moments ago and nobody has written since
        else:
            state["scanned_at"] = scan_began
            newest = max((_stamp(c) for c in comments.values()), default="")
            horizon = _iso(now - timedelta(seconds=FEED_RECHECK_S))
            if newest:
                try:
                    newest_cut = _iso(parse_time(newest) - timedelta(seconds=FEED_OVERLAP_S))
                    horizon = min(horizon, newest_cut)
                except (ValueError, TypeError):
                    horizon = min(horizon, window_start)
            horizon = max(horizon, window_start)
            fetched = _fetch_feed(horizon, pages)
            seen = {c["id"] for c in fetched if type(c.get("id")) is int}
            for cid in [i for i, c in comments.items() if _stamp(c) > horizon and i not in seen]:
                del comments[cid]            # updated inside the re-read range yet not returned: deleted
            for c in fetched:
                if type(c.get("id")) is int:
                    old = comments.get(c["id"])
                    if old is None or _stamp(c) >= _stamp(old):
                        comments[c["id"]] = c    # the newer update wins
        keep = _iso(now - timedelta(hours=state["hours"]))
        state["comments"] = {i: c for i, c in comments.items() if _stamp(c) >= keep}
        _write_feed_cache(path, state)
    result = sorted((c for c in state["comments"].values() if _stamp(c) >= window_start),
                    key=lambda c: (str(c.get("created_at") or ""), c["id"]))
    _feed_memo[(hours, pages)] = (time.monotonic(), [dict(c) for c in result])
    return result


def issue_comments(number: int, max_pages: int = 10) -> list[dict]:
    """Read all issue comments needed to arbitrate a lease; never silently truncate.

    GitHub returns oldest-first pages. Claim/release replay is only safe with
    a complete feed: a newer live claim can be beyond page one.
    """
    if number < 1 or max_pages < 1:
        raise ValueError("invalid issue comment pagination request")
    all_comments: list[dict] = []
    for page in range(1, max_pages + 1):
        suffix = "" if page == 1 else f"&page={page}"
        batch = gh(f"repos/{ISSUE_REPO}/issues/{number}/comments?per_page=100{suffix}")
        if not isinstance(batch, list) or any(not isinstance(c, dict) for c in batch):
            raise td.DigestError(f"cannot read complete comments for issue #{number}")
        all_comments.extend(dict(c, issue=number) for c in batch)
        if len(batch) < 100:
            return all_comments
    raise td.DigestError(
        f"issue #{number} has at least {100 * max_pages} comments; "
        "cannot safely arbitrate an incomplete lease history")


def hot_files(minutes: int = HOT_MINUTES) -> set[str]:
    git("fetch", "-q", "origin", check=False)
    text = git("log", "origin/develop", f"--since={minutes} minutes ago", "--name-only", "--format=", check=False)
    return {line for line in text.splitlines() if line and line not in SHARED}


def load_issue(n: int) -> dict:
    raw = gh(f"repos/{ISSUE_REPO}/issues/{n}")
    assert isinstance(raw, dict)
    issue = td.normalize(td._rest_issue(raw))
    issue["body"] = raw.get("body") or ""
    issue["acceptance_digest"] = acceptance_digest(raw)
    return issue


# ------------------------------------------------------------------- commands
def cmd_board(_a: argparse.Namespace) -> int:
    now = utcnow()
    claims = active_claims(parse_events(recent_comments()), now)
    print(f"me={agent_id()}  live claims: {len(claims)}")
    for c in sorted(claims, key=lambda c: c["issue"]):
        mins = int((c["at"] + timedelta(minutes=c["ttl"]) - now).total_seconds() // 60)
        print(f"  #{c['issue']:<4} {c['agent']:<14} {mins:>3}m left  "
              f"{c.get('phase', 'exclusive')}: {', '.join(sorted(c['files'])[:3])}")
    try:
        for issue, holder, _path in release_stale_leases(
                claims, git("rev-parse", "origin/develop", check=False).strip() or "origin/develop",
                here=Path.cwd().resolve(), dry_run=True):
            print(f"  STALE #{issue} {holder}: merged, clean, nothing pending; "
                  "run 'agent.py prune' from any worktree to release it")
    except (OSError, subprocess.SubprocessError, SystemExit):
        print("  (stale-lease check skipped)")
    print("\n".join(queue_health.report(gh)))
    try:
        print("\n".join(ship_impact.bc.board_lines(ship_impact.bc.ledger_path())))
    except Exception as exc:  # noqa: BLE001 - board stays fast and readable
        print(f"batch certification: ledger unreadable ({type(exc).__name__})")
    print(pipeline_lag.board_line(ROOT))
    hot = sorted(hot_files())
    print(f"hot files (develop, last {HOT_MINUTES}m): {', '.join(hot[:12]) or 'none'}")
    # CI is deliberately lazy. Running head_verdict here consumes multiple
    # GitHub requests and almost always reports unknown on rapid pushes.
    # The board should be fast; invoke head_verdict explicitly when needed.
    print(f"develop head {git('rev-parse', 'origin/develop', check=False)[:12]}: "
          "CI deferred; use scripts/ci/head_verdict.py when verifying")
    return 0


def scope_report(files: set[str], claims: list[dict], me: str, now: datetime):
    """Split *files* into (held, free): held = (file, issue, agent, minutes left) under another live lease."""
    held, blocked = [], set()
    for c in sorted(claims, key=lambda c: c["issue"]):
        if c["agent"] == me or c["at"] + timedelta(minutes=c["ttl"]) <= now:
            continue
        mins = int((c["at"] + timedelta(minutes=c["ttl"]) - now).total_seconds() // 60)
        for f in sorted(lease_paths(files) & exclusive_paths(c)):
            held.append((f, c["issue"], c["agent"], mins))
            blocked.add(f)
    return held, sorted(files - blocked)


def scope_alternatives(files: set[str], ranked: list, limit: int = 3) -> list[tuple[int, str]]:
    """Ready, unblocked tickets whose scope sits in the same directory as *files*."""
    lanes = {str(Path(f).parent) for f in files}
    out = []
    for _, n, issue, predicted, wait in ranked:
        if not wait and any(str(Path(f).parent) in lanes for f in predicted):
            out.append((n, td.display_title(issue.get("title", ""))[:70]))
    return out[:limit]


def cmd_scope_check(a: argparse.Namespace) -> int:
    """Read-only preflight: which wanted files are under another agent's live lease."""
    files = {f.strip() for f in a.files.split(",") if f.strip()}
    if not files:
        raise SystemExit("scope-check needs comma-separated paths")
    now = utcnow()
    claims = active_claims(parse_events(recent_comments()), now)
    held, free = scope_report(files, claims, agent_id(), now)
    for f, issue, who, mins in held:
        print(f"HELD {f}: #{issue} {who}, {mins}m left")
    if free:
        print("free: " + ", ".join(free))
    if held:
        ranked = ranked_candidates(argparse.Namespace(lane="", later=False, include_skipped=False))[0]
        for n, title in scope_alternatives({f for f, *_ in held}, ranked):
            print(f"  alternative in the same lane: #{n} {title}  (agent.py start {n})")
        print('  or avoid the held files; new scope: agent.py start --new "title" --files <free paths>')
    return 1 if held else 0


def summarize_history(comments: list[dict]) -> tuple[int, str, str]:
    """Bounded last-progress preview from durable issue comments; no extra API calls.

    The most recent progress-bearing comment is authoritative for the preview:
    do not attach an older Handover line to a later Implementation update.
    """
    slices, latest, remaining = 0, "", ""
    shipped: set[str] = set()
    ordered = sorted((c for c in comments if isinstance(c, dict)),
                     key=lambda c: int(c.get("id") or 0))
    for comment in ordered:
        body = str(comment.get("body") or "")
        receipts = shipment_receipts(body)
        shipped.update(receipts)
        progress, handover = "", ""
        for line in body.splitlines():
            match = re.match(r"^\s*(Implementation|Progress|Handover|Remaining):\s*(.+)$",
                             line, re.IGNORECASE)
            if not match:
                continue
            label, value = match.groups()
            value = " ".join(value.split())[:160]
            if label.lower() == "implementation" and not receipts:
                slices += 1
            if label.lower() in {"implementation", "progress"}:
                progress = value
            else:
                handover = value
        if progress or handover:
            latest, remaining = progress, handover
    return slices + len(shipped), latest, remaining


def shipment_receipts(body: str) -> set[str]:
    """Count durable shipment/finish SHAs, not unshipped progress prose."""
    return set(re.findall(
        r"(?m)^<!-- sc-(?:ship v1|finish v1 issue=\d+) sha=([0-9a-f]{40}) -->\s*$", body))


# --- Resume handover (#857): compact, backward-compatible, staleness-aware ---
# progress, ship and finish already post Progress/Handover/Commit/Verification/
# Files lines, so a successor can rebuild an exact next step from the latest
# durable comment without a new marker, cache or memory service. Legacy
# free-text comments parse the same way.
_RESUME_LINE = re.compile(
    r"^\s*(Implementation|Progress|Handover|Remaining|Commit|Verification|Files|Blocker|Test):\s*(.+)$",
    re.IGNORECASE)
_SHA40 = re.compile(r"[0-9a-f]{40}")
_RESUME_FIELD_BYTES = 400


def latest_handover(comments: list[dict]) -> dict:
    """Latest durable resume record, or {} when no progress-bearing comment exists."""
    ordered = sorted((c for c in comments if isinstance(c, dict)),
                     key=lambda c: int(c.get("id") or 0))
    record: dict = {}
    for comment in ordered:
        body = str(comment.get("body") or "")
        found: dict = {}
        for line in body.splitlines():
            match = _RESUME_LINE.match(line)
            if match:
                label = match.group(1).lower()
                found[label] = " ".join(match.group(2).split())[:_RESUME_FIELD_BYTES]
        if found.get("progress") or found.get("handover") or found.get("implementation"):
            record = {"comment": comment.get("id"), **found}
    return record


def _integrated_on_develop(sha: str) -> bool:
    if not _SHA40.fullmatch(sha):
        return False
    return subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/develop"],
                          cwd=ROOT, capture_output=True).returncode == 0


def resume_state(number: int, comments: list[dict], develop_head: str, *,
                 integrated=_integrated_on_develop) -> str:
    """Compact, unambiguous successor brief that never shows stale work as green.

    Reads only the latest durable comment; full evidence stays on the issue
    page. A recorded SHA that is not on develop invalidates any prior test
    result, so the successor re-runs rather than trusting it. A live lease is
    reported so no successor duplicates or steals in-flight work.
    """
    record = latest_handover(comments)
    live = [c for c in active_claims(parse_events(comments), utcnow()) if c["issue"] == number]
    lines = ["Resume (compact; full evidence on the issue page):"]
    if live:
        holder = max(live, key=lambda c: c["id"])
        expiry = (holder["at"] + timedelta(minutes=holder["ttl"])).strftime("%H:%MZ")
        lines.append(f"  lease: HELD by {holder['agent']} (expires {expiry}); "
                     "do not duplicate — wait, coordinate, or pick another ticket")
    else:
        lines.append("  lease: free (claim it before editing)")
    if not record:
        lines.append("  no durable handover; read the issue and latest commits before acting")
        lines.append("  next: inspect the issue and `git log origin/develop` for this ticket")
        return "\n".join(lines)
    if record.get("progress") or record.get("implementation"):
        lines.append("  landed: " + (record.get("progress") or record.get("implementation")))
    if record.get("handover"):
        lines.append("  next: " + record["handover"])
    if record.get("files"):
        lines.append("  files: " + record["files"])
    if record.get("test"):
        lines.append("  test: " + record["test"])
    if record.get("blocker"):
        lines.append("  blocker: " + record["blocker"])
    sha = ""
    match = _SHA40.search(record.get("commit", ""))
    if match:
        sha = match.group(0)
    if sha and (integrated(sha) or sha == develop_head):
        lines.append(f"  evidence SHA {sha[:12]} is on develop")
    elif sha:
        lines.append(f"  evidence SHA {sha[:12]} is NOT on develop: prior TEST EVIDENCE IS "
                     "STALE — re-read changed files and re-run before claiming green")
    else:
        lines.append("  no integrated SHA recorded: treat prior results as stale")
    if record.get("verification"):
        lines.append("  last verification: " + record["verification"])
    if record.get("remaining"):
        lines.append("  remaining: " + record["remaining"])
    return "\n".join(lines)



def all_open_issue_pool(tiers: set[str], max_pages: int = 20) -> tuple[dict, set[int]]:
    """One paginated issue snapshot for both work selection and dependencies.

    The earlier tier-filtered queries treated open issues in later/icebox
    as if they were closed, so agents eagerly picked blocked tickets.
    """
    candidates: dict[int, dict] = {}
    open_numbers: set[int] = set()
    for page in range(1, max_pages + 1):
        suffix = "" if page == 1 else f"&page={page}"
        rows = gh(f"repos/{ISSUE_REPO}/issues?state=open&per_page=100{suffix}")
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise td.DigestError("cannot read complete open issue list for dependency checks")
        for row in rows:
            if "pull_request" in row:
                continue
            number = row.get("number")
            if type(number) is not int or number <= 0:
                raise td.DigestError("invalid issue number in open issue response")
            open_numbers.add(number)
            labels = {v.get("name") for v in row.get("labels") or [] if isinstance(v, dict)}
            # Explicit deferral still wins; an untiered release P0 must not
            # disappear merely because it lacks a second scheduling label.
            release_p0 = {"P0", "release-2.8.0"} <= labels and not labels & TIER_SCORE.keys()
            if tiers & labels or (release_p0 and "next" in tiers):
                candidates[number] = row
        if len(rows) < 100:
            return candidates, open_numbers
    raise td.DigestError(
        f"open issue list exceeded {max_pages * 100} records; "
        "refusing incomplete dependency detection")


def open_ticket_prs(max_pages: int = 10) -> dict[int, list[tuple[int, str]]]:
    """Complete bounded snapshot of same-repository open develop ticket PRs.

    Branch identity, not a loose issue reference in a title/body, owns a ticket.
    A fork or unrelated branch mentioning the issue must not block dispatch.
    """
    pending: dict[int, list[tuple[int, str]]] = {}
    for page in range(1, max_pages + 1):
        rows = gh(f"repos/{REPO}/pulls?state=open&base=develop&per_page=100&page={page}")
        if not isinstance(rows, list):
            raise td.DigestError("cannot establish open ticket PR snapshot")
        for row in rows:
            if not isinstance(row, dict):
                raise td.DigestError("invalid open PR row")
            head, base, number = row.get("head"), row.get("base"), row.get("number")
            if (not isinstance(head, dict) or not isinstance(base, dict)
                    or type(number) is not int or number < 1
                    or not isinstance(head.get("ref"), str)
                    or not isinstance(base.get("ref"), str) or "repo" not in head):
                raise td.DigestError("invalid open PR identity")
            source = head["repo"]
            if source is None:
                continue  # deleted source repository
            if not isinstance(source, dict) or not isinstance(source.get("full_name"), str):
                raise td.DigestError("invalid open PR source repository")
            if source["full_name"].casefold() != REPO.casefold() or base["ref"] != "develop":
                continue
            branch = head["ref"]
            match = re.fullmatch(r"sc/issue-([1-9]\d*)-.+", branch)
            if match:
                pending.setdefault(int(match[1]), []).append((number, branch))
        if len(rows) < 100:
            return pending
    raise td.DigestError("open PR snapshot exceeded pagination bound; refusing incomplete dispatch")


def pending_pr_reason(prs: list[tuple[int, str]]) -> str:
    return ("pending PR " + ", ".join(f"#{n} ({branch})" for n, branch in prs[:3])
            + "; recover existing delivery, do not implement again")


def advisory_issue_pool(tiers: set[str]) -> tuple[dict, set]:
    """Share only read-only backlog ranking inputs, never claim authority."""
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return all_open_issue_pool(tiers)
    common = git("rev-parse", "--git-common-dir", check=False).strip()
    if not common:
        return all_open_issue_pool(tiers)
    directory = (ROOT / common).resolve() / "sc-fleet-snapshot"
    key = f"v2:{REPO}:{ISSUE_REPO}:{','.join(sorted(tiers))}"
    try:
        return agent_snapshot.backlog(directory, key, lambda: all_open_issue_pool(tiers))
    except agent_snapshot.SnapshotBusy as exc:
        raise td.DigestError(str(exc)) from exc
    except OSError as exc:
        raise td.DigestError(f"fleet backlog cache unavailable: {exc}") from exc


def ranked_candidates(a: argparse.Namespace) -> tuple[list, list, list, set, str]:
    me, now = agent_id(), utcnow()
    recent = recent_comments()
    claims = active_claims(parse_events(recent), now)
    # Reuse the complete, bounded lease feed for a recent-shipment ranking hint.
    # Never fetch N issue histories just to choose one ticket.
    shipped = set()
    by_issue: dict[int, list[dict]] = {}
    for comment in recent:
        number = comment.get("issue") or int((comment.get("issue_url") or "0").rsplit("/", 1)[-1] or 0)
        by_issue.setdefault(number, []).append(comment)
        if shipment_receipts(str(comment.get("body") or "")):
            shipped.add(number)
    hot = hot_files()
    tiers = ["now", "next"] + (["later"] if a.later else [])
    pool, open_numbers = advisory_issue_pool(set(tiers))
    pending = open_ticket_prs()
    closers, _refs = agent_dispatch.develop_log(ROOT)
    ranked, skipped = [], []
    for n, raw in pool.items():
        issue = td.normalize(td._rest_issue(raw))
        labels = set(issue["labels"])
        if labels & SKIP_LABELS and not a.include_skipped:
            continue
        # A completed implementation awaiting tests belongs to reconciliation,
        # not another coding agent. The label covers older receipts; the
        # existing global feed also covers failed advisory label writes.
        # Explicit selection remains available for stale or changed work.
        if not a.include_skipped:
            receipt = deferred_candidate(n, by_issue.get(n, []))
            if ("awaiting-verification" in labels
                    or (receipt is not None and receipt[1] == acceptance_digest(raw))):
                skipped.append((n, "verification queue; run agent.py reconcile --check-tests"))
                continue
        # Landed or owner-only work is never dispatched; owner-queue lists it (#2433).
        verdict = None if a.include_skipped else agent_dispatch.assess(n, labels, by_issue.get(n, []), closers)
        if verdict:
            skipped.append((n, f"needs owner: {verdict.reason}"))
            continue
        files = predicted_files(raw.get("body") or "")
        if a.lane and not any(f.startswith(a.lane) or a.lane in f for f in files):
            continue
        if n in pending:
            skipped.append((n, pending_pr_reason(pending[n])))
            continue
        bad = conflicts(n, files, me, claims)
        if bad:
            skipped.append((n, bad[0]))
            continue
        if agent_dispatch.hot_blocked(n, files, hot, [{"issue": c["issue"], "files": c["files"]} for c in claims]):
            skipped.append((n, "a live ticket already edits a hot file it needs (one per hot file)"))
            continue
        wait = tuple(blockers(raw.get("body") or "", open_numbers))
        base, _ = score(issue, files, hot, any(c["issue"] == n and c["agent"] == me for c in claims),
                        int(n in shipped), wait)
        base -= agent_dispatch.spread_penalty(files, set(), {f for c in claims for f in c["files"]})
        ranked.append((base, n, issue, files, wait))
    pressure = dependency_pressure(ranked)
    ranked = [(base + min(60, 15 * pressure.get(n, 0)), n, issue, files, wait)
              for base, n, issue, files, wait in ranked]
    ranked.sort(key=lambda r: (-r[0], r[1]))
    return ranked, skipped, claims, hot, me


def dependency_pressure(ranked: list) -> dict[int, int]:
    """Count tickets for which a single open prerequisite is the remaining gate."""
    counts: dict[int, int] = {}
    for _, _, _, _, wait in ranked:
        if len(wait) == 1:
            counts[wait[0]] = counts.get(wait[0], 0) + 1
    return counts


def cmd_next(a: argparse.Namespace) -> int:
    ranked, skipped, claims, hot, me = ranked_candidates(a)
    if getattr(a, "owner_queue", False):
        # (c) done-but-open, decision-needed and hardware-only tickets (#3270).
        queue = [f"#{n} {why}" for n, why in skipped if why.startswith("needs owner:")]
        print("\n".join(queue) or "owner queue empty")
        return 0
    pressure = dependency_pressure(ranked)
    for _base, n, issue, files, wait in ranked[: a.limit]:
        # Older issue comments can span multiple pages. Showing only page
        # one hides the latest handover and makes successors repeat work.
        comments = issue_comments(n)
        slices, progress, handover = summarize_history(comments)
        total, why = score(issue, files, hot, any(c["issue"] == n and c["agent"] == me for c in claims), slices, wait)
        if pressure.get(n):
            why.append(f"sole prerequisite for {pressure[n]} ticket(s)")
        print(f"#{n:<4} {_base:>4}  {td.display_title(issue['title'])[:70]}\n       {', '.join(why)}"
              f"\n       {lane_line(issue, files, blocked=wait)}"
              f"\n       files: {', '.join(sorted(files)[:4]) or '(none named; read the brief)'}")
        if progress:
            print(f"       last progress: {progress}")
        if handover:
            print(f"       handover: {handover}")
        print(f"       -> review comments/commits; python3 scripts/agent.py claim {n}")
    if not ranked:
        print("nothing free: every candidate is claimed, blocked or excluded")
    for n, reason in (skipped if getattr(a, "explain", False) else skipped[:5]):
        print(f"  skipped #{n}: {reason}")
    return 0



BRIEF_POLICY_VERSION = 7
BRIEF_VOLATILE_MARKER = (
    "\n<!-- volatile: issue-specific context follows; keep the byte-stable "
    "policy prefix above unchanged for client prompt caching -->\n\n"
)


def brief_policy(version: int | None = None) -> str:
    """Canonical issue-independent brief prefix, byte-stable for prompt caching."""
    if version is None:
        version = BRIEF_POLICY_VERSION
    return (
        f"# SmoothCast agent brief — stable policy (version {version})\n\n"
        "Authority: GitHub issue and latest develop source; refresh before each ship.\n"
        "Start here: AGENTS.md, then the single routed topic in the issue section.\n"
        "Transport: work only in this private per-ticket worktree; develop receives\n"
        "changes only through the ticket PR and is never pushed directly; main is\n"
        "owner-only.\n"
        "Lease: exclusive ticket ownership; production paths are advisory in private\n"
        "worktrees. Honour legacy explicit file locks and never update another branch.\n"
        "Fleet: keep a stable numbered worker slot (1–40); use start, not raw ticket\n"
        "digests. Read prior handovers and check existing PR/source before coding.\n"
        "Recover pending delivery rather than rebuilding. Pending ticket PRs are\n"
        "excluded from coding; resume on their original host or integration lane.\n"
        "Narrow scope with scope;\n"
        "never wait on a rival lease or poll CI holding a lease. Report blockers,\n"
        "release after durable handover, then start another eligible ticket. Stop\n"
        "on uncertain claims; never bypass them. Prefer the live serial integration\n"
        "lane when available. See docs/agents/workflow.md.\n"
        "Flow: smallest complete diff, focused tests for changed behavior, then\n"
        "python3 scripts/agent.py ship; record skipped checks plainly.\n"
        "Safety: never launch the real GUI or control real receivers; use isolated\n"
        "headless runners; never weaken security, privacy or ownership.\n"
        "Default skills (automatic; no invocation needed):\n"
        "Ponytail: .kilo/skills/ponytail/SKILL.md; plan, implement and review the\n"
        "smallest complete diff. Caveman: .kilo/skills/caveman/SKILL.md; concise\n"
        "progress, review and handover. Use normal prose for risky actions.\n"
        "Never trade correctness, safety, tests or evidence for brevity.\n"
        "Prompt caching is client-controlled: this brief only keeps the prefix above\n"
        "byte-stable; never claim cache savings without imported usage metrics.\n"
    )


def brief_topic_line(words: list[str]) -> str:
    """One routed topic document plus exact commands to widen the read."""
    import agent_context
    matches = agent_context.route(words)
    if not matches:
        return ("Topic route: no confident match; read docs/agents/README.md and "
                "search narrowly. List topics: python3 scripts/agent_context.py list")
    first = matches[0]
    more = ("" if len(matches) < 2 else
            " Additional topics available: " + ", ".join(matches[1:3])
            + " (python3 scripts/agent_context.py list).")
    return (f"Topic route (one document): python3 scripts/agent_context.py read "
            f"{first} (docs/agents/{first}.md).{more} Open only task-relevant "
            "source ranges and direct callers."
            + agent_context.related_invariants(words))


def issue_context_packet(number: int, issue: dict, comments: list[dict], base: str) -> str:
    """Persist a bounded, source-grounded brief outside the tracked checkout.

    Everything before ``BRIEF_VOLATILE_MARKER`` is issue-independent policy,
    byte-identical at one policy version so clients can reuse a cached prefix;
    the issue, baseline SHA, files, acceptance and handovers follow it.
    """
    ordered = sorted((c for c in comments if isinstance(c, dict)),
                     key=lambda c: int(c.get("id") or 0))
    # A latest-only handover often omits completed earlier slices. Preserve
    # several recent pieces of durable evidence so a successor doesn't redo
    # work merely because the last comment mentions only its next action.
    evidence = [(c.get("id"), str(c.get("body") or "")) for c in ordered
                if re.search(r"(?m)^(?:Progress|Implementation|Handover):",
                             str(c.get("body") or ""))]
    snippets = []
    for cid, record in evidence[-4:]:
        if len(record) > 1250:
            record = record[:850] + "\n[evidence abbreviated; see issue comment]\n" + record[-300:]
        snippets.append(f"### Comment {cid or 'unknown'}\n{record}")
    latest = ("\n\n".join(snippets) if snippets
              else "No prior handover; inspect related commits.")
    body = str(issue.get("body") or "")
    if len(body) > 5200:
        # Preserve the objective and tail checklist while avoiding token-heavy
        # historical epics in every agent startup context.
        body = body[:3800] + "\n[background abbreviated; inspect issue link]\n" + body[-1000:]
    named = sorted(predicted_files(str(issue.get("body") or "")))
    # Pure local routing: do not consume the entire handbook or query GitHub
    # again just to decide which source invariants this ticket needs.
    guidance = brief_topic_line([str(issue.get("title") or ""), *named[:3]])
    prefix = brief_policy()
    suffix = (
        f"## Issue #{number}: {issue.get('title', '')}\n"
        f"Source baseline: {base}\n"
        f"Full issue: https://github.com/{ISSUE_REPO}/issues/{number}\n"
        f"Likely files: {', '.join(named) or 'not specified; inspect issue and source'}\n"
        f"{guidance}\n"
        "Additional context: python3 scripts/agent_context.py list; read source\n"
        "ranges directly; never load the entire archive.\n"
        f"Ticket history (bounded): python3 scripts/ticket_digest.py --show {number} "
        "--history 6; never dump 'gh issue view --comments' (it is unbounded).\n\n"
        f"## Acceptance and background\n{body[:30000]}\n\n"
        f"## Recent durable handovers (oldest to newest; verify source)\n{latest}\n\n"
        f"## Resume state\n{resume_state(number, comments, base)}\n"
    )
    sizes = (f"\nBrief sizes: policy={len(prefix.encode('utf-8'))} bytes, "
             f"issue={len(suffix.encode('utf-8'))} bytes (bytes, not tokens).\n")
    return prefix + BRIEF_VOLATILE_MARKER + suffix + sizes


def private_task() -> dict | None:
    """Read the private task marker without treating corruption as no ownership."""
    if not (ROOT / ".git").is_file():
        return None
    folder = Path(git("rev-parse", "--absolute-git-dir").strip())
    marker = folder / "sc-agent-task.json"
    try:
        raw = marker.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise td.DigestError(f"cannot read private task journal {marker}: {exc}") from exc
    except UnicodeError as exc:
        raise td.DigestError(f"invalid encoding in private task journal {marker}") from exc
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise td.DigestError(f"invalid JSON in private task journal {marker}") from exc
    if (not isinstance(payload, dict) or type(payload.get("issue")) is not int
            or payload["issue"] < 1):
        raise td.DigestError(f"invalid issue identity in private task journal {marker}")
    if "files" in payload and (not isinstance(payload["files"], list)
                               or not all(isinstance(p, str) for p in payload["files"])):
        raise td.DigestError(f"invalid file scope in private task journal {marker}")
    for key in ("pending_push", "pending_pr", "pending_handover"):
        if key in payload and not isinstance(payload[key], dict):
            raise td.DigestError(f"invalid {key} in private task journal {marker}")
    if sum(key in payload for key in ("pending_push", "pending_pr", "pending_handover")) > 1:
        raise td.DigestError(f"conflicting delivery receipts in private task journal {marker}")
    return payload


def worktree_pool() -> Path:
    """Container for private agent worktrees, deliberately outside the checkout.

    A worktree per ticket is required, but dropping them beside the repo (in the
    user's project directory) buries the real checkout under dozens of siblings.
    Keep every private worktree in one pool under the user data directory so the
    project directory stays clean; override with ``SC_WORKTREE_POOL``.
    """
    override = os.environ.get("SC_WORKTREE_POOL")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base).expanduser() / "smoothcast" / "worktrees"


def conflict_requests() -> dict[int, agent_repair.Request]:
    common = git("rev-parse", "--git-common-dir", check=False).strip()
    return agent_repair.read_requests(ROOT / common / queue_health.CONFLICTS_NAME) if common else {}


def repair_worktree_matches(path, lines, number, branch, prs, repairs):
    """Read-only advisory filter; the confirmed lease rechecks everything."""
    if len(prs) != 1 or prs[0][1] != branch:
        return False
    request = repairs.get(prs[0][0])
    if request is None or f"HEAD {request.head}" not in lines:
        return False
    try:
        admin = subprocess.run(["git", "-C", str(path), "rev-parse", "--absolute-git-dir"],
                               capture_output=True, text=True, timeout=5, check=True).stdout.strip()
        if not admin:
            return False
        prior = json.loads((Path(admin) / "sc-agent-task.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return agent_repair.journal_matches(prior, number, branch, request)


def pending_recovery_candidates(pending: dict[int, list[tuple[int, str]]], *,
                                repairs=None) -> list[tuple[int, tuple[int, str]]]:
    """Advisory local match only; all delivery and lease checks run again at start."""
    pool = worktree_pool().resolve()
    matches: dict[tuple[int, str], int] = {}
    for block in git("worktree", "list", "--porcelain").split("\n\n"):
        lines = block.splitlines()
        path_line = next((x for x in lines if x.startswith("worktree ")), "")
        branch_line = next((x for x in lines if x.startswith("branch refs/heads/")), "")
        if not path_line or not branch_line or any(x.startswith(("locked", "prunable")) for x in lines):
            continue
        path = Path(path_line.removeprefix("worktree "))
        number = _worktree_issue(path)
        branch = branch_line.removeprefix("branch refs/heads/")
        if (number not in pending or not (path / ".git").exists()
                or not re.fullmatch(rf"sc/issue-{number}-[a-zA-Z0-9._-]+", branch)):
            continue
        try:
            path.resolve().relative_to(pool)
        except (OSError, ValueError):
            continue
        if repairs is not None and not repair_worktree_matches(path, lines, number, branch,
                                                                pending[number], repairs):
            continue
        key = (number, branch)
        matches[key] = matches.get(key, 0) + 1
    candidates = [(number, prs[0]) for number, prs in pending.items()
                  if len(prs) == 1 and matches.get((number, prs[0][1])) == 1]
    return sorted(candidates, key=lambda item: (item[1][0], item[0]))


def resumable_worktree(number: int, remote: str, *, expected_branch: str | None = None) -> tuple[Path, str] | None:
    """An existing clean, unmerged private worktree for this ticket, if any.

    Lets ``start`` genuinely resume a ticket whose lease expired or whose agent
    restarted, instead of minting yet another ``sc/issue-<n>-*`` branch and
    checkout (the cause of tens of duplicate branches per ticket). Only
    agent.py's own pool worktrees with a clean tree, an unmerged HEAD or an
    unresolved delivery receipt qualify. Pending deliveries take precedence;
    dirty, merged-without-receipt and Kilo/Claude/manual trees are preserved.
    """
    pool = worktree_pool()
    try:
        pool_resolved = pool.resolve()
    except OSError:
        return None
    best: tuple[bool, float, Path, str] | None = None
    matching = 0
    for block in git("worktree", "list", "--porcelain").split("\n\n"):
        if expected_branch is not None:
            entries = block.splitlines()
            if f"branch refs/heads/{expected_branch}" not in entries:
                continue
            matching += 1
            if matching > 1 or any(x.startswith(("locked", "prunable")) for x in entries):
                return None  # ambiguous or locked original checkout
        line = next((entry for entry in block.splitlines() if entry.startswith("worktree ")), "")
        if not line:
            continue
        path = Path(line.split(" ", 1)[1])
        if _worktree_issue(path) != number or not (path / ".git").exists():
            continue
        try:
            path.resolve().relative_to(pool_resolved)
        except (OSError, ValueError):
            continue
        head = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        if not head:
            continue
        ancestry = subprocess.run(["git", "merge-base", "--is-ancestor", head, remote],
                                  cwd=ROOT, capture_output=True).returncode
        if ancestry not in (0, 1):
            continue
        status = subprocess.run(["git", "-C", str(path), "status", "--porcelain"],
                                capture_output=True, text=True)
        if status.returncode or status.stdout.strip():
            continue  # uncommitted work must never be silently adopted
        branch = subprocess.run(["git", "-C", str(path), "branch", "--show-current"],
                                capture_output=True, text=True).stdout.strip()
        if (not branch.startswith(f"sc/issue-{number}-")
                or (expected_branch is not None and branch != expected_branch)):
            continue
        admin = subprocess.run(["git", "-C", str(path), "rev-parse", "--absolute-git-dir"],
                               capture_output=True, text=True).stdout.strip()
        marker = Path(admin) / "sc-agent-task.json" if admin else None
        pending = False
        if expected_branch is not None and (marker is None or not marker.is_file()):
            continue  # automatic recovery requires an agent-owned task journal
        if marker is not None and marker.exists():
            try:
                prior = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # unreadable journal: never adopt it
            if (not isinstance(prior, dict) or prior.get("issue") != number
                    or (expected_branch is not None and prior.get("branch") != expected_branch)):
                continue
            receipts = [prior[key] for key in ("pending_push", "pending_pr", "pending_handover")
                        if key in prior]
            if receipts:
                receipt = receipts[0] if len(receipts) == 1 and isinstance(receipts[0], dict) else {}
                source = receipt.get("sha")
                coordinator_patch_tail = (
                    receipt.get("queued") is True
                    and isinstance(source, str)
                    and re.fullmatch(r"[0-9a-f]{40}", source) is not None
                    and coordinator_tail(source, head)
                )
                receipt_matches_head = (
                    receipt.get("sha") == head
                    or (receipt.get("queued") is True and receipt.get("merge_sha") == head)
                    or coordinator_patch_tail
                )
                if (prior.get("branch") != branch or len(receipts) != 1
                        or not isinstance(receipts[0], dict)
                        or not receipt_matches_head):
                    raise td.DigestError("pending delivery journal needs manual review; no new branch created")
                pending = True
        if ancestry == 0 and not pending:
            continue
        if not path.exists():
            continue
        stamp = subprocess.run(["git", "-C", str(path), "log", "-1", "--format=%ct"],
                               capture_output=True, text=True).stdout.strip()
        try:
            when = float(stamp)
        except ValueError:
            when = 0.0
        candidate = (pending, when, path, branch)
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    return (best[2], best[3]) if best else None


def worker_lanes(candidates: list, *, allow_overlap: bool = False) -> list[list]:
    """Bounded disjoint lane unions, with at most one unknown discovery lane."""
    window = candidates[:WORKER_LOOKAHEAD]
    lanes, scopes, used = [], [], set()
    unknown = []
    for candidate in window:
        files = lease_paths(candidate[3])
        if not files:
            unknown.append(candidate)
        elif len(lanes) < WORKER_SLOTS and not files & used:
            lanes.append([candidate])
            scopes.append(files)
            used.update(files)
    selected = {lane[0][1] for lane in lanes}
    # Fill otherwise idle slots with distinct known tickets. Prefer disjoint
    # work first and reserve one discovery slot; overlap is safe in worktrees.
    if allow_overlap:
        capacity = WORKER_SLOTS - bool(unknown and len(lanes) < WORKER_SLOTS)
        remaining = [(candidate, lease_paths(candidate[3])) for candidate in window
                     if candidate[1] not in selected and lease_paths(candidate[3])]
        while remaining and len(lanes) < capacity:
            # Prefer fewer potentially conflicting workers; stable input order
            # breaks ties by existing ticket rank, never by arbitrary path order.
            index = min(range(len(remaining)), key=lambda i: sum(
                bool(remaining[i][1] & scope) for scope in scopes))
            candidate, files = remaining.pop(index)
            lanes.append([candidate])
            scopes.append(files)
            selected.add(candidate[1])
    for candidate in window:
        if candidate[1] in selected:
            continue
        files = lease_paths(candidate[3])
        if not files:
            continue
        owners = [i for i, scope in enumerate(scopes) if files & scope]
        if len(owners) != 1:
            # Every known alternative intersects a primary (or a previous
            # alternative) once the slots are filled. If none, balance it.
            if owners or not lanes:
                continue
            owners = [min(range(len(lanes)), key=lambda i: (len(lanes[i]), i))]
        lane = owners[0]
        if len(lanes[lane]) >= WORKER_ATTEMPTS:
            continue
        lanes[lane].append(candidate)
        scopes[lane].update(files)
    if unknown and len(lanes) < WORKER_SLOTS:
        lanes.append(unknown[:WORKER_ATTEMPTS])
    return lanes


def worker_order(candidates: list, slot: int, *, allow_overlap: bool = False) -> list:
    """Never send excess workers to another slot's lane in the same snapshot."""
    lanes = worker_lanes(candidates, allow_overlap=allow_overlap)
    return lanes[slot - 1] if 1 <= slot <= len(lanes) else []


def cmd_fleet(a: argparse.Namespace) -> int:
    """Read-only feedback for all slots from one claim/backlog snapshot."""
    ranked, skipped, claims, _, _ = ranked_candidates(a)
    ready = [c for c in ranked if not c[4]]
    lanes = worker_lanes(ready, allow_overlap=True)
    pressure = dependency_pressure(ranked)
    pending = sum(reason.startswith("pending PR ") for _, reason in skipped)
    print(f"Fleet: {WORKER_SLOTS} slots; {len(claims)} live claims; "
          f"{len(ready)} ready; {len(ranked) - len(ready)} dependency-blocked; "
          f"{len(skipped)} excluded ({pending} pending delivery); {len(lanes)} advisory lanes")
    print("\n".join(queue_health.report(gh)))
    for slot in range(1, WORKER_SLOTS + 1):
        if slot > len(lanes):
            print(f"  slot {slot:02}: idle; no independent lane")
            continue
        queue = lanes[slot - 1]
        _, n, issue, files, _ = queue[0]
        fallback = ", ".join(f"#{c[1]}" for c in queue[1:4]) or "rescan"
        primary_scope = lease_paths(files)
        shared = " (scope discovery only)" if not primary_scope else (
            " (shared scope; coordinate before editing)" if any(
                other != slot - 1 and primary_scope & lease_paths(lane[0][3])
                for other, lane in enumerate(lanes)) else "")
        unlock = f"; unlocks {pressure[n]}" if n in pressure else ""
        print(f"  slot {slot:02}: #{n} {td.display_title(issue['title'])[:70]}{shared}"
              f"; scope={', '.join(sorted(files)[:3]) or 'unknown'}; fallback={fallback}{unlock}")
    # Delivery work is actionable; do not bury it behind live file conflicts.
    exclusions = sorted(skipped, key=lambda row: not row[1].startswith("pending PR "))
    for n, reason in exclusions[:10]:
        print(f"  avoid #{n}: {reason}")
    for _, n, _, _, wait in [c for c in ranked if c[4]][:10]:
        print(f"  blocked #{n}: depends on {', '.join(f'#{b}' for b in wait)}")
    print("Advisory only; start --worker-slot N rechecks live claims. "
          "Do not claim a blocked ticket or rebuild a pending PR.")
    return 0


FROZEN_RELEASE, NEXT_RELEASE = "release-2.8.0", "release-2.9.0"
FREEZE_EXEMPT = frozenset({"bug", "regression", "2.8-must-ship"})


def frozen_scope_labels(labels: str) -> list[str]:
    """Labels for a new ticket under the 2.8 scope freeze (#5617).

    2.8 takes only regressions and release blockers: a new ticket asking for
    the frozen release without a ``bug``, ``regression`` or ``2.8-must-ship``
    label is filed against the next release instead. Nothing existing moves.
    """
    wanted = list(dict.fromkeys(filter(None, (part.strip() for part in labels.split(",")))))
    if FROZEN_RELEASE in wanted and not FREEZE_EXEMPT & set(wanted):
        wanted = [NEXT_RELEASE if label == FROZEN_RELEASE else label for label in wanted]
        print(f"2.8 scope is frozen (#5617): filed against {NEXT_RELEASE}; "
              "label it bug or regression if it blocks the release")
    return wanted


def create_issue(title: str, labels: str = "P1") -> int:
    """File an ad-hoc task issue (#2341) and return its number; SystemExit on failure."""
    title = " ".join(title.split())
    if not title:
        raise SystemExit("start --new needs a non-empty title")
    body = "Ad-hoc owner-directed task created by `agent.py start --new`. Scope and acceptance are in the first comment."
    cmd = ["issue", "create", "--title", title, "--body", body]
    for label in frozen_scope_labels(labels):
        cmd += ["--label", label]
    result = gh_cli(*cmd)
    match = re.search(r"/issues/(\d+)\s*$", (result.stdout or "").strip())
    if result.returncode or not match:
        raise SystemExit(f"could not create the issue: {(result.stderr or result.stdout).strip()[:200]}")
    print(f"created issue #{match.group(1)}")
    return int(match.group(1))


def live_claims_for_cap() -> list[dict]:
    """Live claims for the agent cap; the cap is advisory, so an unreadable feed means no claims."""
    try:
        return active_claims(parse_events(recent_comments()), utcnow())
    except (td.DigestError, OSError):
        return []


def start_conflict_repair(a: argparse.Namespace) -> int | None:
    """Prefer a real coordinator-requested local repair, not every queued PR."""
    requests = conflict_requests()
    if not requests:
        return None
    candidates = pending_recovery_candidates(open_ticket_prs(), repairs=requests)
    for number, expected in candidates[:WORKER_ATTEMPTS]:
        request = requests[expected[0]]
        args = argparse.Namespace(**{**vars(a), "recovery_expected": expected,
                                     "conflict_repair": request, "files": ",".join(request.paths)})
        args.retry_selection = False
        print(f"repair-first: issue #{number}, PR #{request.pr}, head {request.head[:12]}")
        code = _start_ticket(args, number)
        if code != 3 or not args.retry_selection:
            return code
    return None


def cmd_start(a: argparse.Namespace) -> int:
    """Pick or resume a ticket with a fresh private checkout and durable context."""
    recovery = getattr(a, "recover_pending", False)
    if recovery and (a.number is not None or a.files or getattr(a, "new", "")
                     or getattr(a, "fresh", False) or getattr(a, "lane", "")):
        raise SystemExit("--recover-pending cannot be combined with explicit issue, --files, --new, --fresh or --lane")
    git("fetch", "-q", "origin", "develop")
    sync_owner_quietly()
    if not recovery and a.number is None:  # picking or creating a ticket; resuming a named one is allowed
        try:
            load = os.getloadavg()[0]
        except (OSError, AttributeError):
            load = None
        refusal = cap_refusal(live_claims_for_cap(), load=load, mem_mib=process_budget._mem_available_mib())
        if refusal:
            print(refusal)
            return 3
    if recovery:
        candidates = pending_recovery_candidates(open_ticket_prs())
        for number, expected in candidates[:WORKER_ATTEMPTS]:
            a.number, a.recovery_expected = number, expected
            a.retry_selection = False
            print(f"recovery-only: issue #{number}, existing PR #{expected[0]}")
            code = _start_ticket(a, number)
            if code != 3 or not a.retry_selection:
                return code
        print("no recoverable local pending delivery; inspect the original host and coordinator")
        return 3
    if (a.number is None and not a.files and not getattr(a, "new", "")
            and not getattr(a, "fresh", False) and not getattr(a, "lane", "")):
        result = start_conflict_repair(a)
        if result is not None:
            return result
        result = agent_repair.start_held_repair(sys.modules[__name__])
        if result is not None:
            return result
    if getattr(a, "new", ""):
        if a.number is not None:
            raise SystemExit("start --new creates its own issue; do not also give a number")
        a.number = create_issue(a.new, getattr(a, "new_label", "P1"))
    if a.number is None:
        ranked, _, _, _, _ = ranked_candidates(a)
        if not ranked:
            print("no available ticket; inspect agent.py board or supply an issue number")
            return 3
        # Explicit open prerequisites are not eligible for automatic pickup.
        # The operator can still choose a specific issue to work on a safe
        # independent slice, but don't assign blocked work to lesser agents.
        available = [candidate for candidate in ranked if not candidate[4]]
        if not available:
            print("all candidate tickets have open prerequisites; inspect agent.py next")
            return 3
        # Several workers may rank the same ticket before any lease is visible.
        # Reuse this one snapshot for a bounded fallback on definite contention.
        # Never fall through after an uncertain claim or with a custom scope.
        if a.files:
            # The scope names what this agent will edit: take only a ticket
            # whose predicted files overlap it, never an arbitrary top-ranked one.
            wanted = {f.strip() for f in a.files.split(",") if f.strip()}
            available = [c for c in available if c[3] & wanted]
            if not available:
                print(f"no ready ticket predicts files {', '.join(sorted(wanted))}; nothing claimed.\n"
                      f'  create one for this scope: agent.py start --new "title" --files {a.files}\n'
                      "  or pick an explicit issue: agent.py start N --files ...")
                return 3
        else:
            slot = getattr(a, "worker_slot", 1)
            cooled = agent_dispatch.load_released(_release_log(), time.time())
            fresh = [c for c in available if not agent_dispatch.in_cooldown(cooled, c[1], time.time())]
            available = worker_order(fresh or available, slot, allow_overlap=True)
            print(f"slot {slot:02} dispatch: " + ", ".join(f"#{c[1]}" for c in available[:5]))
        for candidate in available[:WORKER_ATTEMPTS]:
            a.retry_selection = False
            code = _start_ticket(a, candidate[1])
            if code != 3 or not a.retry_selection:
                return code
        print("eligible lane exhausted or changed; refresh start rather than claim another lane's stale choices")
        return 3
    return _start_ticket(a, a.number)


def resume_delivery(target: Path, identity: str, receipt: dict) -> int:
    """Use the current coordinator in the claimed worktree, not an older script."""
    launcher = ("import sys; from pathlib import Path; "
                "sys.path.insert(0, sys.argv[1]); import agent; "
                "agent.ROOT = Path.cwd(); raise SystemExit(agent.main(sys.argv[2:]))")
    env = dict(os.environ, SC_AGENT=identity)
    command = [sys.executable, "-c", launcher, str(ROOT / "scripts"), "ship",
               "--next", receipt.get("next") or ""]
    # Re-run checks by default after a stale allocation; do not promote previously
    # unverified work to verified. Explicitly skipped shipments remain unverified.
    if str(receipt.get("verification", "")).startswith("not run"):
        command.append("--skip-checks")
    return subprocess.run(command, cwd=target, env=env).returncode


def repair_still_current(target, number, branch, prior, request):
    """Under the confirmed ticket lease, require memo, journal, checkout and remote identity."""
    if (not agent_repair.journal_matches(prior, number, branch, request)
            or conflict_requests().get(request.pr) != request):
        return False
    try:
        local = subprocess.run(["git", "-C", str(target), "rev-parse", "HEAD"],
                               capture_output=True, text=True, timeout=5, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False
    if local != request.head:
        return False
    row = queue_json("pr", "view", str(request.pr), "--json",
                     "number,headRefName,headRefOid,baseRefName,isCrossRepository,"
                     "isDraft,state,labels,autoMergeRequest")
    return (agent_repair.pr_matches(row, branch, request)
            and remote_branch_tip(branch) == ("ok", request.head))


def _start_ticket(a: argparse.Namespace, number: int) -> int:
    repair = getattr(a, "conflict_repair", None)
    issue = load_issue(number)
    if issue.get("state") == "closed":
        print(f"issue #{number} is already closed; no claim made")
        a.retry_selection = True
        return 3
    chosen_files = a.files or ",".join(sorted(predicted_files(issue.get("body") or "")))
    try:
        overlap = related_work(number, issue)
    except OSError:
        overlap = []
    if overlap:
        print(f"possible related work for #{number} (check before building; not a block):")
        for line in overlap:
            print("  - " + line)
    # Do not inherit the shared checkout's identity: repeated starts are
    # independent agents even when the same automation account launches them.
    previous = os.environ.get("SC_AGENT")
    identity = f"{previous or 'agent'}-{uuid.uuid4().hex[:8]}"
    os.environ["SC_AGENT"] = identity
    remote = git("rev-parse", "origin/develop").strip()
    resume = None
    target: Path
    branch = ""
    claimed = created = False
    try:
        # This issue was fetched directly for this attempt, not from the
        # ranked snapshot. Reuse it rather than doing a second identical GET.
        claim_args = argparse.Namespace(number=number, files=chosen_files, ttl=a.ttl,
                                        fresh_issue=issue, phase="work", advisory_ship_leases=True,
                                        automatic=a.number is None and not a.include_skipped)
        code = cmd_claim(claim_args)
        if code:
            a.retry_selection = getattr(claim_args, "retry_selection", False)
            return code
        claimed = True
        # A losing worker must never scan worktrees or prepare a checkout.
        # Inspect resumable work only while holding the confirmed ticket lease.
        expected = getattr(a, "recovery_expected", None)
        if expected is not None:
            resume = resumable_worktree(number, remote, expected_branch=expected[1])
        elif not getattr(a, "fresh", False):
            resume = resumable_worktree(number, remote)
        # Recheck under the confirmed lease: a PR can appear after ranking.
        # Only a unique matching managed local worktree may resume it; never
        # adopt another host's branch or fork around pending delivery.
        pending = open_ticket_prs().get(number, [])
        if expected is not None and (pending != [expected] or resume is None or resume[1] != expected[1]):
            reason = "recovery-only: pending PR or original worktree changed; no replacement"
            print(f"DEFER #{number}: {reason}")
            release(number, reason)
            claimed = False
            a.retry_selection = True
            return 3
        if pending and (resume is None or len(pending) != 1 or resume[1] != pending[0][1]):
            reason = pending_pr_reason(pending)
            print(f"DEFER #{number}: {reason}")
            release(number, reason)
            claimed = False
            a.retry_selection = True
            return 3
        if resume is not None:
            target, branch = resume
        else:
            target = worktree_pool() / f"smoothcast-issue-{number}-{uuid.uuid4().hex[:8]}"
            branch = f"sc/issue-{number}-{uuid.uuid4().hex[:10]}"
            run = subprocess.run(["git", "worktree", "add", "--no-track", "-b", branch, str(target), "origin/develop"],
                                 cwd=ROOT, capture_output=True, text=True)
            if run.returncode:
                raise RuntimeError((run.stderr or run.stdout).strip()[:500])
            created = True
        admin = subprocess.run(["git", "-C", str(target), "rev-parse", "--absolute-git-dir"],
                               capture_output=True, text=True, check=True).stdout.strip()
        folder = Path(admin)
        head = git("rev-parse", "origin/develop").strip()
        marker = folder / "sc-agent-task.json"
        prior = json.loads(marker.read_text(encoding="utf-8")) if resume and marker.exists() else {}
        if not isinstance(prior, dict) or (prior and prior.get("issue") != number):
            raise td.DigestError("cannot establish resumed task identity")
        if repair is not None and not repair_still_current(target, number, branch, prior, repair):
            reason = "repair source or authority changed; preserve original delivery"
            print(f"DEFER #{number}: {reason}")
            release(number, reason)
            claimed = False
            a.retry_selection = True
            return 3
        metadata = {**prior, "issue": number, "title": issue.get("title") or "",
                    "files": sorted(set(prior.get("files") or []) |
                                    {p for p in chosen_files.split(",") if p}),
                    "source_head": head, "branch": branch, "started_at": utcnow().isoformat(),
                    "lease_phase": "work",
                    "lease_ttl": getattr(claim_args, "effective_ttl",
                                         proportional_ttl(set(chosen_files.split(",")) - {""}, a.ttl))}
        if repair is not None:
            metadata["conflict_repair_head"] = repair.head
        temporary = folder / f"sc-agent-task-{uuid.uuid4().hex}.tmp"
        try:
            temporary.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
            temporary.replace(marker)
        finally:
            temporary.unlink(missing_ok=True)
        folder.joinpath("sc-agent-id").write_text(identity + "\n", encoding="utf-8")
        comments = getattr(claim_args, "confirmed_comments", None)
        if comments is None:
            comments = issue_comments(number)
        packet = issue_context_packet(number, issue, comments if isinstance(comments, list) else [], head)
        if repair is not None:
            packet += (
                f"\n## Coordinator-requested repair (PR #{repair.pr})\n"
                f"Exact source: {repair.head}; conflict paths: {', '.join(repair.paths)}.\n"
                "Repair the original pending PR, not a replacement ticket. Fetch develop, "
                "review both sides, resolve the conflict in this claimed worktree, and run "
                "affected tests without dropping existing coverage: first run "
                f"agent.py recover {number}, then git merge origin/develop, keeping develop's "
                "src/version.py and CHANGELOG.md. Refresh the PR's source-bound test-impact "
                "declaration and evidence, then use agent.py ship, which pushes without force. "
                "Never force-push or treat an unresolved conflict as delivered.\n")
        brief = folder / "sc-agent-brief.md"
        brief.write_text(packet, encoding="utf-8")
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, td.DigestError) as exc:
        if created:
            subprocess.run(["git", "worktree", "remove", "--force", str(target)],
                           cwd=ROOT, capture_output=True)
        if claimed:
            release(number, f"start failed: {type(exc).__name__}")
        print(f"could not initialise private worktree for #{number}: {exc}")
        return 4
    finally:
        if previous is None:
            os.environ.pop("SC_AGENT", None)
        else:
            os.environ["SC_AGENT"] = previous
    lane_files = predicted_files(issue.get("body") or "") | {f for f in chosen_files.split(",") if f}
    print(f"READY issue #{number}: {issue.get('title', '')}")
    print(f"  {lane_line(issue, lane_files)}")
    if resume is not None:
        print("  resumed existing private worktree (use --fresh only for deliberate recovery)")
        warn_own_stash(subprocess.run(["git", "-C", str(target), "branch", "--show-current"],
                                      capture_output=True, text=True).stdout.strip())
    print(f"  worktree: {target}")
    print(f"  context: {brief} (read the issue and latest handover)")
    print(f"  cd {__import__('shlex').quote(str(target))}")
    if repair is not None:
        print(f"  repair PR #{repair.pr} at {repair.head[:12]} first; see conflict brief")
        return 0  # do not blindly resume the unchanged, already-conflicted shipment
    print("  python3 scripts/agent.py ship --message 'fix: concrete outcome'")
    print("  ship opens and merges a PR into develop; agents never push develop directly")
    receipt = next((metadata[key] for key in ("pending_push", "pending_pr", "pending_handover")
                    if key in metadata), None)
    if receipt is not None:
        print("  recovering pending delivery before new work", flush=True)
        return resume_delivery(target, identity, receipt)
    return 0


def post_claim(number: int, body: str) -> int:
    """Recover the ID of this specific claim if GitHub's response is lost."""
    receipt = f"<!-- sc-claim-request {uuid.uuid4().hex} -->"
    try:
        posted = gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{number}/comments",
                    "-f", f"body={body}\n{receipt}")
        if isinstance(posted, dict) and type(posted.get("id")) is int:
            return posted["id"]
    except (td.DigestError, ValueError):
        # GitHub may have accepted the write even if the CLI failed.
        pass
    for comment in issue_comments(number):
        if receipt in (comment.get("body") or "") and type(comment.get("id")) is int:
            return comment["id"]
    raise td.DigestError(
        f"Claim on #{number} could not be confirmed. Check issue comments before retrying.")


def _local_lease_table():
    """Host-wide lease table in the git common dir; None when unavailable (comment protocol only)."""
    if os.environ.get("SC_LOCAL_LEASES") == "0":
        return None
    try:
        return agent_leases.LocalLeaseTable(ROOT / git("rev-parse", "--git-common-dir").strip() / "sc-local-leases")
    except (OSError, subprocess.SubprocessError, SystemExit):
        return None


def cmd_claim(a: argparse.Namespace) -> int:
    a.retry_selection = False
    me = agent_id()
    issue = getattr(a, "fresh_issue", None)
    if issue is None:
        issue = load_issue(a.number)
    if issue.get("state", "open") != "open":
        print(f"issue #{a.number} is no longer open; refusing to claim stale work")
        a.retry_selection = True
        return 3
    automatic = getattr(a, "automatic", False)
    if automatic and set(issue.get("labels") or []) & (SKIP_LABELS | {"awaiting-verification"}):
        print(f"issue #{a.number} is no longer eligible for automatic implementation")
        a.retry_selection = True
        return 3
    # exact_files: ship-time callers pass the real diff; an empty diff must never fall
    # back to the paths scraped from the issue body (#3417).
    explicit = {f for f in (a.files or "").split(",") if f}
    files = lease_paths(explicit) if explicit or getattr(a, "exact_files", False) else predicted_files(issue["body"])
    phase = getattr(a, "phase", "exclusive")
    ttl = (agent_leases.clamp_ship_ttl(a.ttl) if phase == "ship"
           else agent_leases.clamp_work_ttl(a.ttl) if phase == "work" else proportional_ttl(files, a.ttl))
    a.effective_ttl = ttl
    taken = None  # a host lease this call created; rolled back if the claim fails (#3417)
    if phase != "ship" and (local := _local_lease_table()):
        fresh = local.holder(a.number) != me
        state, holder = local.acquire(a.number, me, ttl)  # host-wide fast path (#3269)
        if state == "held":
            print(f"CONFLICT: #{a.number} already claimed by {holder} on this host")
            a.retry_selection = True
            return 3
        taken = local if fresh and state == "ok" else None
    try:
        code = _claim_remote(a, issue, files, phase, ttl, me)
    except BaseException:
        if taken is not None:
            taken.release(a.number, me)
        raise
    if code and taken is not None:
        taken.release(a.number, me)
    return code


def _claim_remote(a: argparse.Namespace, issue: dict, files: set[str], phase: str, ttl: int, me: str) -> int:
    """Comment-ledger half of cmd_claim: conflict check, post, confirm, advisory labels."""
    automatic = getattr(a, "automatic", False)
    # narrowing: a confirmed live claim shrinks to a subset of its own paths. That cannot
    # add overlap, so only same-ticket rivals are fenced (#3417). A lapsed claim gets the
    # full arbitration below.
    narrowing = False
    # start's work claim covers PREDICTED paths only. Work leases are advisory (#3269), so a
    # foreign ship lease on one is a warning; the real diff is fenced at ship (#3438).
    advisory = phase == "work" and getattr(a, "advisory_ship_leases", False)

    def outranks(c: dict) -> bool:
        return not (advisory and c.get("phase") == "ship" and c["issue"] != a.number)

    def check() -> list[str]:
        nonlocal narrowing
        live = active_claims(parse_events(recent_comments()), utcnow())
        if getattr(a, "narrowing", False):
            narrowing = any(c["issue"] == a.number and c["agent"] == me for c in live)
            if narrowing:
                live = [c for c in live if c["issue"] == a.number]
        if advisory and (shipping := [c for c in live if c["agent"] != me and not outranks(c)
                                      and files & lease_paths(c["files"])]):
            print("note (advisory): predicted scope overlaps live ship lease(s): " + "; ".join(
                f"#{c['issue']} ({c['agent']}): {', '.join(sorted(files & lease_paths(c['files']))[:3])}"
                for c in shipping) + "; ship refuses only if your real diff still overlaps")
        return conflicts(a.number, files, me, [c for c in live if outranks(c)])

    if (bad := check()):
        print("CONFLICT: " + "; ".join(bad))
        a.retry_selection = True
        return 3
    body = (f"Claim: {me} · ~{ttl} min lease, refresh with `agent.py heartbeat {a.number}` · "
            f"{'advisory scope' if phase == 'work' else 'ship-time files' if phase == 'ship' else 'exclusive files'}: {', '.join(sorted(files)) or 'tbd'}\n"
            f"{claim_marker(me, sorted(files), ttl, phase=phase)}")
    claim_id = post_claim(a.number, body)
    # Never leave an orphan claim when a post succeeded but the follow-up
    # freshness request times out or returns an incomplete comment ledger.
    # A rejected claim must be deleted even if a second GitHub read fails.
    confirmed = False
    lost_race = False
    try:
        recent = recent_comments()
        # Always inspect this issue directly; a bounded global feed can omit
        # an older live rival even if our own marker is already visible.
        direct = issue_comments(a.number)
        seen = {c.get("id") for c in recent}
        recent.extend(c for c in direct if c.get("id") not in seen)
        events = [e for e in parse_events(recent) if e["id"] <= claim_id]
        mine = [e for e in events if e["id"] == claim_id and e["kind"] == "claim"]
        rivals = [c for c in active_claims(events, utcnow())
                  if c["agent"] != me
                  and (c["issue"] == a.number or (not narrowing and outranks(c) and files & exclusive_paths(c)))
                  and c["id"] < claim_id]
        if not mine or rivals:
            if rivals:
                lost_race = True
                print(f"LOST RACE to {rivals[0]['agent']} on #{rivals[0]['issue']}; "
                      "withdrawing claim. Run: python3 scripts/agent.py next")
            else:
                print("CLAIM NOT CONFIRMED in GitHub comments; withdrawing and retrying")
            return 3
        # Startup can reuse this post-claim ledger for its brief. Keep only
        # the selected issue, including any newer rows visible in the global
        # feed but not yet in the direct issue response.
        selected = {c["id"]: c for c in direct if type(c.get("id")) is int}
        for comment in recent:
            number = comment.get("issue") or int((comment.get("issue_url") or "0").rsplit("/", 1)[-1] or 0)
            if number == a.number and type(comment.get("id")) is int:
                selected[comment["id"]] = comment
        ledger = sorted(selected.values(), key=lambda c: c["id"])
        if automatic:
            receipt = deferred_candidate(a.number, ledger)
            digest = issue.get("acceptance_digest") or acceptance_digest(issue)
            if receipt is not None and receipt[1] == digest:
                # The ticket became verification-only after initial ranking.
                # Withdraw this provisional claim before any checkout is made.
                lost_race = True
                print(f"issue #{a.number} now awaits verification; withdrawing claim")
                return 3
        a.confirmed_comments = ledger
        confirmed = True
    finally:
        if not confirmed:
            try:
                gh("-X", "DELETE", f"repos/{ISSUE_REPO}/issues/comments/{claim_id}")
                a.retry_selection = lost_race
            except td.DigestError as exc:
                print(f"WARNING: could not remove unconfirmed claim {claim_id}: {exc}; "
                      "lease will expire", file=sys.stderr)
    # The confirmed structured comment is the lock. GitHub labels/assignees
    # are advisory and must never turn a successful lease into a false failure.
    # Otherwise start() can leave an invisible orphan lease on metadata 403.
    if not getattr(a, "renewal", False):
        try:
            gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{a.number}/labels", "-f", "labels[]=in-flight")
            login = viewer_login()
            if login:
                gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{a.number}/assignees",
                   "-f", f"assignees[]={login}")
        except td.DigestError as exc:
            print(f"claim confirmed; advisory labels/assignees unavailable: {exc}")
    print(f"claimed #{a.number} as {me}; {phase} lease {ttl} min (heartbeat to extend). "
          f"Files: {', '.join(sorted(files)) or 'tbd'}")
    if files & PLAN_FIRST:
        print("NOTE: plan-first module; comment a short plan before editing (CLAUDE.md).")
    return 0


def branch_diff() -> set[str]:
    """Files this ticket branch really changes against origin/develop (#3233, #3417)."""
    return {f for f in git("diff", "--name-only", "origin/develop...HEAD", check=False).split() if f}


def ensure_live_task_claim(task: dict, diff_files: set[str] | None = None) -> bool:
    """Refuse a successor's active lease; safely reclaim an expired task.

    *diff_files* (ship time) are the files really changed: a foreign live lease then blocks
    only on overlap with those, never on this task's predicted, possibly stale scope (#3048).
    """
    number = task["issue"]
    me = agent_id()
    files = set(task.get("files") or []) if diff_files is None else set(diff_files)
    comments = issue_comments(number)
    # An issue-specific ledger catches same-ticket successors; the global
    # comment feed also fences other tickets claiming the SAME source files.
    # Ignore neither feed: a recent cross-issue claimant can otherwise race
    # a worker still holding an apparently valid own-ticket lease.
    global_comments = recent_comments()
    by_id = {c.get("id"): c for c in global_comments}
    by_id.update({c.get("id"): dict(c, issue=number) for c in comments})
    live = active_claims(parse_events(list(by_id.values())), utcnow())
    bad = conflicts(number, files, me, live)
    if bad:
        print("another agent now owns this scope: " + "; ".join(bad))
        return False
    mine = [c for c in live if c["issue"] == number and c["agent"] == me]
    if mine and diff_files is not None:
        remaining = (mine[-1]["at"] + timedelta(minutes=mine[-1]["ttl"]) - utcnow()).total_seconds()
        if lease_paths(files) <= lease_paths(mine[-1]["files"]) and remaining >= min(900, mine[-1]["ttl"] * 30):
            return True
        # Renew over the real diff, never the stale predicted scope: a heartbeat would
        # re-assert every predicted path and collide with leases the diff never touches.
        return cmd_claim(argparse.Namespace(number=number, files=",".join(sorted(files)), exact_files=True,
                                            ttl=safe_claim_ttl(task.get("lease_ttl", mine[-1]["ttl"])),
                                            phase=task.get("lease_phase", "exclusive"), renewal=True)) == 0
    if mine:
        if not lease_paths(files) <= lease_paths(mine[-1]["files"]):
            # Private task metadata may lag a confirmed scope change. Reclaim
            # missing paths with normal race arbitration; never assume coverage.
            return cmd_claim(argparse.Namespace(number=number, files=",".join(sorted(files)),
                                                ttl=safe_claim_ttl(task.get("lease_ttl", mine[-1]["ttl"])),
                                                phase=task.get("lease_phase", "exclusive"))) == 0
        remaining = (mine[-1]["at"] + timedelta(minutes=mine[-1]["ttl"]) - utcnow()).total_seconds()
        if remaining < min(900, mine[-1]["ttl"] * 30):
            return cmd_heartbeat(argparse.Namespace(number=number)) == 0
        return True
    # Claim expiry grants no ownership. Existing race arbitration must win.
    print(f"claim on #{number} expired; attempting a fresh short-lived lease")
    return cmd_claim(argparse.Namespace(number=number, files=",".join(sorted(files)),
                                        exact_files=diff_files is not None,
                                        ttl=safe_claim_ttl(task.get("lease_ttl", TTL_MIN)),
                                        phase=task.get("lease_phase", "exclusive"))) == 0


def ship_queue() -> "agent_leases.ShipQueue | None":
    common = git("rev-parse", "--git-common-dir", check=False).strip()
    return agent_leases.ShipQueue((ROOT / common).resolve() / "sc-ship-queue.json") if common else None


def wait_for_ship_leases(task: dict, files) -> bool:
    """Wait (bounded, host FIFO) for other tickets' ship leases on these files to clear (#3513).

    Only reads leases: never extends, edits or releases another agent's claim.
    Same-ticket rivals and work scopes are left to ``ensure_live_task_claim``.
    A lookup failure stops waiting and lets the normal claim check decide.
    """
    number, me = task["issue"], agent_id()
    paths = lease_paths(set(files))
    budget = agent_leases.ship_wait_budget()
    if not paths or not budget:
        return True  # SC_SHIP_LEASE_WAIT=0: the claim check refuses at once, as before #3513

    def blockers() -> list[str]:
        try:
            live = active_claims(parse_events(recent_comments()), utcnow())
        except (td.DigestError, SystemExit, OSError):
            return []
        others = [c for c in live if c["issue"] != number]
        return agent_leases.ship_conflicts(paths, others, me, number, lease_paths, now=utcnow())

    queue = ship_queue()
    if queue is not None:
        import atexit
        atexit.register(queue.leave, me)  # a refused or crashed ship never holds its place
    return agent_leases.wait_for_leases(blockers, budget=budget, files=paths, agent=me,
                                        issue=number, queue=queue, slot=ship_slots.current(),
                                        max_poll=agent_leases.SHIP_WAIT_POLL_MAX)


_SHIP_LEASE: "agent_leases.ShipLease | None" = None


def begin_ship_lease(task: dict, changed: list[str]) -> bool:
    """Take the short ship-time lease for the files actually in the diff (#3048)."""
    global _SHIP_LEASE
    number, me = task["issue"], agent_id()

    def acquire(files: list[str], renewal: bool) -> bool:
        return cmd_claim(argparse.Namespace(number=number, files=",".join(files),
                                            ttl=agent_leases.SHIP_TTL, phase="ship", renewal=renewal)) == 0

    def drop() -> None:
        release(number, "ship finished; short file lease released.", as_agent=me)

    common = Path(git("rev-parse", "--git-common-dir").strip())
    if _SHIP_LEASE is None or _SHIP_LEASE.issue != number:
        _SHIP_LEASE = agent_leases.ShipLease(acquire, drop, pid_dir=(ROOT / common / "sc-ship-pids"),
                                             agent=me, issue=number)
    held = _SHIP_LEASE.begin(lease_paths(set(changed)))
    queue = ship_queue() if held else None
    if queue is not None:
        queue.leave(me)  # our lease now fences the files; let the next waiter queue on it
    return held


def end_ship_lease() -> None:
    if _SHIP_LEASE is not None:
        _SHIP_LEASE.end()


def ensure_task_scope(task: dict, changed: list[str]) -> bool:
    """Fenced lease expansion for files first discovered during work.

    A task brief predicts files, but tests/refactors may reveal a second
    production file. Do not push it under a narrower claim: another agent
    could already own that file on a different issue. A new comment is
    race-arbitrated before updating the private, untracked worktree marker.
    """
    scoped = lease_paths(set(changed))
    owned = set(task.get("files") or [])
    missing = scoped - owned
    if not missing:
        return True
    # Ship time: the real diff is the scope; re-asserting predicted, untouched paths
    # would let a stale prediction refuse the shipment (#3417).
    combined = sorted(scoped)
    print(f"source scope expanded: {', '.join(sorted(missing)[:8])}; checking other leases")
    claimed = cmd_claim(argparse.Namespace(number=task["issue"],
                                           files=",".join(combined),
                                           ttl=safe_claim_ttl(task.get("lease_ttl", TTL_MIN)),
                                           phase=task.get("lease_phase", "exclusive")))
    if claimed:
        print("new source files conflict with another lease; worktree preserved")
        return False
    try:
        folder = Path(git("rev-parse", "--absolute-git-dir").strip())
        dest = folder / "sc-agent-task.json"
        newer = dict(task, files=combined)
        staged = folder / f"sc-agent-task-{uuid.uuid4().hex}.tmp"
        try:
            staged.write_text(json.dumps(newer, indent=2) + "\n", encoding="utf-8")
            staged.replace(dest)
        finally:
            staged.unlink(missing_ok=True)
    except OSError as exc:
        print(f"scope lease obtained but task marker could not be saved: {exc}")
        return False
    task["files"] = combined
    return True


def cmd_scope(a: argparse.Namespace) -> int:
    """Narrow a live private task without abandoning its issue or dirty work."""
    task = private_task()
    if task is None:
        print("scope requires a private agent worktree")
        return 2
    asked = {p.strip() for p in a.files.split(",") if p.strip()}
    # Only explicitly exempt shared/generated metadata is filtered from a full diff.
    wanted = lease_paths(asked)
    if ignored := sorted(asked - wanted):
        print("not leased (shared/generated metadata): " + ", ".join(ignored[:8]))
    owned = lease_paths(set(task.get("files") or []))
    if not wanted or not wanted <= owned:
        print("scope must be a nonempty subset of the current file scope")
        return 2
    if wanted == owned:
        return 0
    changed = set(git("diff", "--name-only", "origin/develop...HEAD").splitlines())
    changed.update(git("diff", "--name-only", "HEAD").splitlines())
    changed.update(git("ls-files", "--others", "--exclude-standard").splitlines())
    if changed & (owned - wanted):
        print("cannot relinquish paths with unpublished edits")
        return 3
    # Narrowing never re-checks the dropped paths: a subset of a held claim adds no overlap.
    ttl = safe_claim_ttl(a.ttl if a.ttl is not None else task.get("lease_ttl", TTL_MIN))
    if cmd_claim(argparse.Namespace(number=task["issue"], files=",".join(sorted(wanted)), ttl=ttl,
                                    phase=task.get("lease_phase", "exclusive"), narrowing=True)):
        return 3
    newer = dict(task, files=sorted(wanted), lease_ttl=ttl)
    if not persist_private_task(newer):
        print("scope changed remotely but private metadata could not be persisted; reconcile before shipping")
        return 3
    task.update(newer)
    print("scope narrowed: " + ", ".join(sorted(wanted)))
    return 0


def cmd_progress(a: argparse.Namespace) -> int:
    """Persist the work/evidence/next-action independently of the expiring claim."""
    if not a.done.strip() or not a.next.strip():
        print("both --done and --next must describe completed and remaining work")
        return 2
    body = (f"Progress: {a.done.strip()}\n"
            f"Handover: {a.next.strip()}\n"
            f"Commit: {a.commit.strip() or 'not pushed'}\n"
            f"Verification: {a.verification.strip() or 'not run (unverified)'}\n"
            f"Files: {a.files.strip() or 'see commit'}")
    posted = gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{a.number}/comments",
                "-f", f"body={body}")
    if not isinstance(posted, dict) or not isinstance(posted.get("id"), int):
        raise td.DigestError(f"GitHub did not confirm handover on #{a.number}")
    print(f"durable handover on #{a.number}: comment {posted['id']}")
    if a.release:
        release(a.number, f"Handover recorded in comment {posted['id']}.")
        print(f"released #{a.number}")
    return 0


def cmd_heartbeat(a: argparse.Namespace) -> int:
    me = agent_id()
    comments = issue_comments(a.number)
    if not isinstance(comments, list):
        raise td.DigestError(f"cannot inspect claims on #{a.number}")
    live = active_claims(parse_events(comments), utcnow())
    mine = [c for c in live if c["agent"] == me and c["issue"] == a.number]
    if mine:
        # Renew with a new immutable ledger event instead of editing the old
        # claim in place. A release or competing claim published during a slow
        # PATCH could otherwise be overtaken by updated_at and appear revived.
        current = max(mine, key=lambda c: c["id"])
        renewed = cmd_claim(argparse.Namespace(
            number=a.number, files=",".join(sorted(current["files"])),
            ttl=safe_claim_ttl(current["ttl"]), renewal=True,
            phase=current.get("phase", "exclusive")))
        if renewed == 0:
            print(f"lease on #{a.number} refreshed")
        return renewed
    print(f"no live claim by {me} on #{a.number}; claim again instead of reviving an expired lease")
    return 1


def coordinator_lease() -> dict | None:
    """Read a validated local observation of the coordinator lease."""
    try:
        result = subprocess.run(
            ["git", "show", "-s", "--format=%B", "refs/sc-integration/seen"],
            cwd=ROOT, capture_output=True, text=True, timeout=15)
        if result.returncode:
            return None
        data = json.loads(result.stdout)
        if (isinstance(data, dict) and isinstance(data.get("holder"), str)
                and data["holder"].strip() and type(data.get("expires")) is int
                and data["expires"] >= 0):
            return data
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return None


def refresh_coordinator_lease() -> bool:
    try:
        return agent_network.remote_command(
            ["fetch", "--no-tags", "origin", "+refs/sc-integration/lease:refs/sc-integration/seen"],
            cwd=ROOT).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def coordinator_live(now: float | None = None) -> bool:
    """Live observation for diagnostics, never a permission to allocate."""
    data = coordinator_lease() if refresh_coordinator_lease() else None
    return bool(data and data["expires"] > (time.time() if now is None else now))


def coordinator_configured() -> bool:
    """Once observed, retain queue mode across outages and lease expiry.

    The shared local ref survives worktree/session changes. This is only
    a routing decision, NOT a lease or permission to mutate a remote ref.
    The coordinator must still acquire and fence every actual integration.
    """
    if coordinator_lease() is not None:
        return True  # no network probe for an already enrolled clone
    return refresh_coordinator_lease() and coordinator_lease() is not None


def use_integration_queue(explicit: bool = False) -> bool:
    """Compatibility query only; all ticket shipments use the serial queue."""
    return True


def local_agent_ids() -> set[str]:
    """Every agent identity created on this machine's checkout (one per ticket worktree)."""
    ids: set[str] = set()
    common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=ROOT, capture_output=True, text=True)
    if common.returncode:
        return ids
    base = (ROOT / common.stdout.strip()).resolve()
    for path in [base / "sc-agent-id", *base.glob("worktrees/*/sc-agent-id")]:
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            ids.add(value)
    return ids


def _release_log() -> Path:
    """Host-wide release times for the dispatcher's cooldown (best effort, beside the lease table)."""
    try:
        return ROOT / git("rev-parse", "--git-common-dir").strip() / "sc-release-times.json"
    except (OSError, subprocess.SubprocessError, SystemExit):
        return Path(os.devnull)


def release(number: int, note: str, as_agent: str | None = None) -> None:
    me = as_agent or agent_id()
    agent_dispatch.note_released(_release_log(), number, time.time())
    if (local := _local_lease_table()) is not None:
        local.release(number, me)
    posted = gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{number}/comments", "-f",
                f"body=Released: {me}. {note}\n<!-- sc-release v1 agent={me} -->")
    if not isinstance(posted, dict) or not isinstance(posted.get("id"), int):
        raise td.DigestError(f"GitHub did not confirm release on #{number}")
    # This issue's complete authoritative ledger is more reliable than the
    # globally bounded recent-comment feed when cleaning advisory labels.
    current = issue_comments(number)
    if not any(c.get("id") == posted["id"] for c in current):
        print(f"release {posted['id']} confirmed but not yet visible; advisory cleanup deferred")
        return
    left = active_claims(parse_events(current), utcnow())
    if not any(c["issue"] == number for c in left):
        gh_tally.note(["api", "-X", "DELETE", f"repos/{ISSUE_REPO}/issues/{number}/labels/in-flight"])
        subprocess.run(["gh", "api", "-X", "DELETE", f"repos/{ISSUE_REPO}/issues/{number}/labels/in-flight"],
                       capture_output=True)
        me_login = viewer_login()
        if me_login:
            gh_tally.note(["api", "-X", "DELETE", f"repos/{ISSUE_REPO}/issues/{number}/assignees"])
            subprocess.run(["gh", "api", "-X", "DELETE", f"repos/{ISSUE_REPO}/issues/{number}/assignees",
                            "-f", f"assignees[]={me_login}"], capture_output=True)


def local_holders(number: int, me: str) -> list[str]:
    """Live claim holders on *number* that this machine owns: the caller and sibling worktrees.

    Agent identity is per ticket worktree, so `release` run from another worktree used to
    post a release for the wrong id and free nothing. A claim whose id is not stored on this
    machine is never touched.
    """
    comments = issue_comments(number)
    if not isinstance(comments, list):
        return []
    held = {c["agent"] for c in active_claims(parse_events(comments), utcnow()) if c["issue"] == number}
    local = local_agent_ids() | {me}
    return sorted(held & local)


def cmd_release(a: argparse.Namespace) -> int:
    me = agent_id()
    holders = local_holders(a.number, me)
    for holder in holders or [me]:
        release(a.number, a.note, as_agent=holder)
    names = ", ".join(holders) if holders else f"{me} (no live local claim found)"
    print(f"released #{a.number}: {names}")
    return 0


def related_work(number: int, issue: dict, runner=None) -> list[str]:
    """Open PRs and recent develop commits that already mention this ticket or its title words.

    Advisory and bounded: it prints before a claim so duplicate work is noticed, and never
    blocks. *runner* is the stubbable gh seam.
    """
    runner = runner or gh_cli
    lines: list[str] = []
    prs = runner("pr", "list", "--repo", ISSUE_REPO, "--state", "open", "--search", f"#{number}",
                 "--limit", "5", "--json", "number,title")
    try:
        for row in json.loads(prs.stdout or "[]")[:5]:
            lines.append(f"open PR #{row['number']}: {str(row['title'])[:90]}")
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    log = subprocess.run(["git", "log", "origin/develop", "--since=3 days ago", "--oneline",
                          f"--grep=#{number}\\b", "-n", "5"], cwd=ROOT, capture_output=True, text=True)
    lines += [f"recent develop commit: {row[:100]}" for row in log.stdout.splitlines()[:5]]
    words = [w for w in re.findall(r"[A-Za-z]{5,}", str(issue.get("title") or "")) if w.lower() not in _STOP][:3]
    if words:
        found = runner("issue", "list", "--repo", ISSUE_REPO, "--state", "open", "--search", " ".join(words),
                       "--limit", "6", "--json", "number,title")
        try:
            for row in json.loads(found.stdout or "[]"):
                if row["number"] != number:
                    lines.append(f"similar open issue #{row['number']}: {str(row['title'])[:90]}")
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
    return lines[:8]


_STOP = {"magnet", "should", "which", "their", "about", "every", "other", "after", "before", "with"}


DOC_FILES = {"AGENTS.md", "CONTRIBUTING.md", "README.md", "CLAUDE.md"}


def doc_guard_steps(changed: list[str], tests: dict[str, str]) -> list[tuple[str, list[str]]]:
    """Tests that pin the wording/contract of changed docs and workflows.

    These run even under --skip-checks: doc and workflow rewrites were the
    commonest cause of a red develop because their contract tests assert exact
    wording and nobody ran them. They take seconds.
    """
    docs = [f for f in changed if f in DOC_FILES or f.startswith(("docs/", ".github/workflows/"))]
    chosen = tests_for(docs, tests) if docs else []
    chosen = [t for t in chosen if t not in RATCHETS] or chosen
    if not chosen:
        return []
    xdist = ["-n", "auto"] if len(chosen) > 3 else []
    return [(f"doc-guard pytest ({len(chosen)} files)",
             [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *xdist, *chosen])]


def conflict_help(conflicted: list[str], claims: list[dict]) -> str:
    """Actionable text for a rebase conflict (the rebase has been aborted, nothing is lost)."""
    owners = sorted({f"#{c['issue']} ({c['agent']})" for c in claims for f in conflicted if f in c["files"]})
    lines = [f"REBASE CONFLICT in {', '.join(conflicted) or '?'}; your commits are untouched (rebase aborted).",
             "To resolve: git rebase origin/develop ; edit or pick a side ; git add <file> ; "
             "GIT_EDITOR=true git rebase --continue",
             "Careful: during a rebase `--ours` is origin/develop and `--theirs` is YOUR commit.",
             "Re-read the upstream text first; a doc/policy file usually means another agent is mid-rewrite, "
             "so keep their wording and re-apply only your small change."]
    if any(f == "pyproject.toml" for f in conflicted):
        lines.append("pyproject.toml lists: python3 scripts/ci/sync_pyproject.py && git add pyproject.toml")
    if owners:
        lines.append("Live claims on these files: " + ", ".join(owners))
    return "\n".join(lines)


def mypy_gated() -> set[str]:
    """Read the simple list of mypy-gated files with Python 3.10 stdlib only."""
    contents = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    section = contents.split("[tool.mypy]", 1)
    if len(section) != 2:
        return set()
    body = section[1].split("\n[", 1)[0]
    match = re.search(r"(?ms)^files\s*=\s*(\[[^\]]*\])", body)
    if not match:
        return set()
    try:
        files = ast.literal_eval(match.group(1))
    except (SyntaxError, ValueError) as exc:
        raise ValueError("invalid [tool.mypy] files list in pyproject.toml") from exc
    if not isinstance(files, list) or any(not isinstance(f, str) for f in files):
        raise ValueError("[tool.mypy] files must be a list of strings")
    return set(files)


# Owner direction 2026-12-11 (#5669): agents do not run test suites. Tests run centrally
# (batch certification and the qualify-and-promote workflow). Twenty agents each running
# hundreds of test files kept the shared host above the coordinator's load gate for hours.
# ship therefore runs compile, ruff, mypy and these static guards only: each scans
# source text for a class of drift that had gone red on develop within a day, and all of
# them together take a few seconds. Every other selected test file is recorded for
# central certification and reported UNVERIFIED. SC_SHIP_LOCAL_TESTS=1 restores local runs.
STATIC_GUARDS = fast_gate.EARLY_WARNING_TESTS  # the maintained fast-gate list (scripts/ci/fast_gate.py)


def ship_local_tests(environ=os.environ) -> bool:
    """True only when the caller explicitly asks for local test suites."""
    return environ.get("SC_SHIP_LOCAL_TESTS", "").strip() == "1"


def central_split(selected: list[str], *, local: bool, root: Path | None = None,
                  own: tuple[str, ...] = ()) -> tuple[list[str], list[str]]:
    """(static guards and author-edited tests to run here, centrally owed tests)."""
    if local:
        return [], []
    base = ROOT if root is None else root
    guards = [g for g in STATIC_GUARDS if (base / g).is_file()]
    chosen = list(dict.fromkeys([*guards, *own]))
    return chosen, [t for t in selected if t not in chosen]


def _mypy_version() -> str:
    try:
        from importlib import metadata
        return metadata.version("mypy")
    except Exception:  # noqa: BLE001 - an unreadable version only makes the cache key coarser
        return "unknown"


def mypy_cache_dir() -> str:
    """One incremental mypy cache shared by every worktree, keyed by python and mypy version.

    A per-worktree ``.mypy_cache`` is cold for every ticket, so a whole-scope run overran the
    ship budget (#5794). mypy validates entries by source hash, so sharing across worktrees is safe.
    """
    override = os.environ.get("SMOOTHCAST_MYPY_CACHE_DIR")
    base = Path(override) if override else (
        Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        / "smoothcast" / "mypy" / f"py{sys.version_info[0]}.{sys.version_info[1]}-mypy-{_mypy_version()}")
    base.mkdir(parents=True, exist_ok=True)
    return str(base)


def mypy_owed_note(cmd: list[str]) -> str:
    """Loud, named record of a mypy run that did not finish: owed, never a pass."""
    files = [c for c in cmd[1:] if c.endswith(".py")]
    return f"mypy (UNVERIFIED; owed to batch certification: {', '.join(files) or 'whole gated scope'})"


RATCHET_SECONDS = 300  # one process plus, only when red, the same files at the base
# Owner, #9010: the pytest ratchets alone wait this long for a test permit, on top of their run
# budget. The ship lease's own beat thread keeps the lease live meanwhile.
RATCHET_PERMIT_WAIT = 180.0
# Past its budget the step is asked to stop and gets this long to remove its base worktree (#10547).
RATCHET_CLEANUP_SECONDS = 30.0
_BASE_RED = "already red on develop, not holding: "


def debt_ratchets(base: str) -> tuple[str, set[str], str]:
    """The hosted "Debt ratchets" job, run before queueing (#8387): same list, same base-red rule.

    Returns ("ok" | "baseline" | "red" | "unverified" | "absent", files proven here, report).
    """
    listing = ROOT / "tests" / "static_ratchets.txt"
    if not (listing.is_file() and (ROOT / "scripts/ci/pr_ratchets.py").is_file()):
        return "absent", set(), ""
    said, unproven, base_red = [], [], None
    head = git("rev-parse", "HEAD").strip()  # the weak-test delta takes full SHAs only
    # The delta goes first and on its own: it is light, so a busy permit never hides a weak test.
    for script, extra in (("weak_test_delta.py", ["--head", head]), ("pr_ratchets.py", [])):
        res, unavailable = run_headless_check(
            [sys.executable, f"scripts/ci/{script}", "--base", base, *extra], RATCHET_SECONDS)
        if res is None:
            unproven.append(f"{script}: {unavailable}")
            continue
        if script == "pr_ratchets.py":
            # Only a named new hit is red: a killed run or failed base checkout proves nothing.
            if res.returncode and "NEW ratchet hit" not in res.stdout:
                unproven.append(res.stdout.strip()[-240:])
                continue
            if "already red on develop" in res.stdout:
                base_red = {line[len(_BASE_RED):].split("::")[0]
                            for line in res.stdout.splitlines() if line.startswith(_BASE_RED)}
        elif res.returncode not in (0, 1):
            unproven.append(res.stdout.strip()[-240:])
            continue
        if res.returncode:
            said.append(res.stdout)
    if said:
        return "red", set(), "".join(said)
    if unproven:
        return "unverified", set(), "; ".join(unproven)
    lines = listing.read_text(encoding="utf-8").splitlines()
    listed = {s for line in lines if (s := line.strip()) and not s.startswith("#")}
    if base_red is None:
        return "ok", listed, ""
    # The comparison completed, so every other listed file passed. A red that cannot
    # be matched to a listed file credits nothing.
    return "baseline", listed - base_red if base_red and base_red <= listed else set(), ""


def plan_checks(changed: list[str], tests: dict[str, str], extra: list[str] = (),
                skip: list[str] = ()) -> list[tuple[str, list[str]]]:
    """Checks for *changed*; *skip* drops test files already proven unchanged (ship reuse)."""
    py = [f for f in changed if f.endswith(".py") and (ROOT / f).exists()]
    steps: list[tuple[str, list[str]]] = []
    if py:
        steps.append(("compile", [sys.executable, "-m", "compileall", "-q", *py]))
        steps.append(("ruff", ["ruff", "check", *py]))
        # No pytest permit needed, so a busy host cannot queue a PR the hosted ratchet will hold (#8387).
        steps.append(("ruff held rules", [sys.executable, str(ROOT / "scripts/ci/ruff_baseline.py"), "--check", *py]))
    if any(f.startswith("tests/") for f in changed):
        steps.append(("test-retention", [sys.executable, str(ROOT / "scripts/ci/ship_retention.py")]))
    gated = mypy_gated()
    typed = sorted(f for f in changed if f in gated)
    if typed:
        steps.append(("mypy", ["mypy", "--cache-dir", mypy_cache_dir(), *typed]))
    skipped = set(skip)
    chosen = [t for t in tests_for(changed, tests) if t not in skipped]
    chosen += [t for t in extra if t not in chosen and t not in skipped]
    if any(f.startswith("src/") for f in py):
        guards = [g for g in fast_gate.SOURCE_GUARDS if g not in skipped and (ROOT / g).is_file()]
        if guards:
            chosen = [t for t in chosen if t not in guards]
            steps.append((f"pytest source guards ({len(guards)} files)",
                          [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *guards]))
    if chosen:
        chosen = fast_gate.ship_order(chosen, changed, STATIC_GUARDS)
        xdist = ["-n", "auto"] if len(chosen) > 3 else []
        steps.append((f"pytest ({len(chosen)} files)", [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *xdist, *chosen]))
    return steps


def polite(cmd: list[str]) -> list[str]:
    """Run checks at the lowest CPU/IO priority.

    Agents share the owner's desktop; ``pytest -n auto`` at normal priority
    starved a live cast's encoder (0.5x realtime, 60-100 s to first frame).
    """
    if not shutil.which(cmd[0]):
        return cmd  # a missing tool must still surface as "unavailable"
    wrap = [t for t in (["nice", "-n", "19"], ["ionice", "-c", "3"]) if shutil.which(t[0])]
    return [*(a for w in wrap for a in w), *cmd]


_TEST_FILE = re.compile(r"^tests/.+\.py$")
PYTEST_BATCH_MIN = 4  # a couple of files is cheaper as a single invocation
PYTEST_BATCH_CAP = 2  # per-agent fan-out; the shared limiter caps the host
PYTEST_WORKER_MIB = 600  # budget per concurrent pytest process when sizing the pool
_MYPY_SECONDS = 240      # mypy gets its own, longer cap: a cold cache fill is slow once, then incremental
SHIP_CHECK_SECONDS = 90  # per-phase cap for ship's local checks; overflow is UNVERIFIED + deferred
PRIORITY_FILES = 8       # the most relevant files get one budget extension before UNVERIFIED


def pytest_workers(files: int, available_mib: int | None = None) -> int:
    """Pool size: capped, and shrunk when the machine is short of memory (never below one)."""
    if available_mib is None:
        try:
            with open("/proc/meminfo", encoding="ascii") as handle:
                for line in handle:
                    if line.startswith("MemAvailable:"):
                        available_mib = int(line.split()[1]) // 1024
                        break
        except (OSError, ValueError, IndexError):
            available_mib = None
    cap = PYTEST_BATCH_CAP if available_mib is None else max(1, min(PYTEST_BATCH_CAP, available_mib // PYTEST_WORKER_MIB))
    return max(1, min(files, cap))


def _budgeted_check(cmd: list[str], timeout: int, cwd: Path
                    ) -> tuple[subprocess.CompletedProcess | None, str]:
    """Bound both permit wait and execution; never interpret contention as a pass."""
    # Generated multi-file plans are split before reaching here. Refuse direct
    # xdist fan-out instead of silently charging one permit for many workers.
    if "pytest" in cmd or Path(cmd[0]).stem == "pytest":
        if any(arg.startswith(("-n", "--numprocesses", "--dist", "--tx", "--px"))
               for arg in cmd[1:]):
            return None, "pytest parallelism requires separately budgeted workers"
        if os.environ.get("PYTEST_ADDOPTS", "").strip():
            return None, "PYTEST_ADDOPTS overrides the budgeted test command; unset it"
    wait = min(10.0, timeout / 4)
    budget = timeout - wait
    run = process_budget.run_micro
    if "scripts/ci/pr_ratchets.py" in cmd:
        wait = RATCHET_PERMIT_WAIT
        run = functools.partial(process_budget.run_bounded, grace=RATCHET_CLEANUP_SECONDS)
        print(f"  debt ratchets: waiting at most {wait:.0f}s for a test permit")
    try:
        # compile/ruff/1-3 file pytest take the memory-capped micro lane (#3444)
        result = run(polite(cmd), cwd=cwd, wait=wait, timeout=budget)
    except OSError as exc:
        return None, f"{cmd[0]} unavailable: {exc}"
    if result.status == "budget-wait":
        return None, f"{cmd[0]} shared process budget unavailable: {result.output}"
    if result.status == "timeout":
        return None, f"{cmd[0]} exceeded {timeout}s time budget"
    if result.status not in ("ok", "failed") or result.returncode is None:
        return None, f"{cmd[0]} returned no definitive result"
    return subprocess.CompletedProcess(cmd, result.returncode, stdout=result.output, stderr=""), ""


def _run_once(cmd: list[str], timeout: int) -> tuple[subprocess.CompletedProcess | None, str]:
    """One low-priority checker invocation under a host-wide permit."""
    return _budgeted_check(cmd, timeout, ROOT)


_HEAVY_TEST = re.compile(r"browser|journey|e2e|headless|visual|playwright|daemon|fakecast|soak", re.I)


def cheapest_first(files: list[str], keep: int = PRIORITY_FILES) -> list[str]:
    """Keep the most relevant ``keep`` files first, then cheap files before slow ones (#7653).

    Browser and real-daemon files dominate ship's 90s budget; running them last means an
    overflow defers those, not the unit files that would have resolved in a second.
    Order within each group is preserved, so relevance still breaks ties.
    """
    head, tail = files[:keep], files[keep:]
    return head + [f for f in tail if not _HEAVY_TEST.search(f)] + [f for f in tail if _HEAVY_TEST.search(f)]


def _split_pytest(cmd: list[str]) -> tuple[list[str], list[str]] | None:
    """Split a multi-file pytest command into (shared args, test files).

    Returns ``None`` for anything that is not a plain multi-file pytest run so
    every other checker keeps a single invocation. xdist is dropped because the
    files are run as separate processes here.
    """
    if "pytest" not in cmd:
        return None
    files = [t for t in cmd if _TEST_FILE.match(t)]
    if len(files) < PYTEST_BATCH_MIN or set(files) <= set(fast_gate.SOURCE_GUARDS):
        return None
    base: list[str] = []
    drop = False
    for token in cmd:
        if drop:
            drop = False
            continue
        if token == "-n":
            drop = True
            continue
        if token not in files:
            base.append(token)
    return base, cheapest_first(files)


def _ship_check_seconds() -> int:
    """Local ship-check wall budget (#3271): the rest is deferred to hosted CI/batch_certify."""
    try:
        return max(5, int(os.environ.get("SMOOTHCAST_SHIP_CHECK_SECONDS", SHIP_CHECK_SECONDS)))
    except ValueError:
        return SHIP_CHECK_SECONDS


_ship_own_tests: set[str] = set()   # test files this ship's author added or edited: Ring1 (#7691)


def _finish_ring1(pending: dict, done: set, waiting: set) -> set:
    """Past the phase budget, keep waiting for Ring1 files while permits are granted (#7691).

    Ring1 is the maintained guards plus the author's own tests; each still has its
    per-file cap. A refused permit means the host is busy, so the wait ends there.
    """
    ring1 = {*STATIC_GUARDS, *_ship_own_tests}
    if not any(pending[f] in ring1 for f in waiting):
        return done
    waiting = {f for f in waiting if pending[f] in ring1 or not f.cancel()}
    while (any(pending[f] in ring1 for f in waiting)
           and not any("budget unavailable" in f.result()[1] for f in done)):
        more, waiting = concurrent.futures.wait(waiting, return_when=concurrent.futures.FIRST_COMPLETED)
        done |= more
    return done


def run_headless_check(cmd: list[str], timeout: int = 0
                       ) -> tuple[subprocess.CompletedProcess | None, str]:
    """Never let a missing or stalled optional checker monopolise an agent.

    A whole-suite pytest step is split across bounded, low-priority processes
    (one per file). Those tests are process/IO-bound — each spawns git and gh
    children — so waiting on them serially, or through xdist's test-level split,
    blows the budget on a shared desktop. Running files concurrently keeps the
    wall clock near the slowest single file, a real failure is decisive, and
    anything not reached within the *timeout* phase deadline is reported as
    UNVERIFIED instead of silently passing. Ring1 files may outlast that deadline
    (see ``_finish_ring1``).
    """
    timeout = timeout or _ship_check_seconds()
    # Canonical ship plans use fail-fast (-x). Other checker invocations keep
    # their original command and cannot generate local cache credit.
    def run(check_cmd, budget):
        if check_cmd[1:3] == ["-m", "pytest"] and "-x" in check_cmd:
            return ship_impact.receipted_check(check_cmd, budget, _run_once)
        return _run_once(check_cmd, budget)

    split = _split_pytest(cmd)
    if split is None:
        return run(cmd, timeout)
    base, files = split
    workers = pytest_workers(len(files))
    outcomes: dict[str, tuple[subprocess.CompletedProcess | None, str]] = {}
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    try:
        # Files arrive most-relevant first, so a short budget drops the least relevant importers.
        pending = {pool.submit(run, [*base, name], timeout): name for name in files}
        done, waiting = concurrent.futures.wait(pending, timeout=timeout)
        priority = {name for name in files[:PRIORITY_FILES]}
        if any(pending[f] in priority for f in waiting):
            # The tests nearest the change are never allowed to fall off the budget silently.
            more, waiting = concurrent.futures.wait(waiting, timeout=timeout)
            done |= more
        done = _finish_ring1(pending, done, waiting)
        for future in done:
            outcomes[pending[future]] = future.result()
    except (KeyboardInterrupt, SystemExit):
        # Children run in their own sessions and never see our signal; exit would
        # also join the pool threads that are still waiting on them.
        process_budget.stop_all()
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    failed = [name for name in files
              if outcomes.get(name, (None, ""))[0] is not None
              and outcomes[name][0].returncode]
    if failed:
        text = "".join(outcomes[name][0].stdout + outcomes[name][0].stderr for name in failed)
        return subprocess.CompletedProcess(cmd, 1, stdout=text, stderr=""), ""
    unresolved = [name for name in files
                  if name not in outcomes or outcomes[name][0] is None]
    if unresolved:
        detail = outcomes.get(unresolved[0], (None, "not reached before the phase budget"))[1]
        near = [n for n in unresolved if n in priority]
        scope = (f"{len(near)} of the {min(len(files), PRIORITY_FILES)} most relevant files" if near
                 else "only lower-priority importer files")
        return None, (f"{detail}; {len(unresolved)} of {len(files)} test files unresolved ({scope})")
    result = subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    result.sc_positive_files = [name for name in files
                                if ship_impact.positive_files(outcomes[name][0], [name])]
    return result, ""


_NODE_ID = re.compile(r"(\S+::\S+)")


def failing_ids(output: str) -> list[str]:
    """Node ids of failed tests from pytest -q output.

    Includes ``SUBFAILED`` subtest lines so a pre-existing red (e.g. a size
    ratchet tripped by an earlier commit) is not misattributed to this push;
    the node id after the ``SUBFAILED(...)`` marker may contain spaces inside
    the parentheses, so match the ``module::test`` token directly.
    """
    ids = set()
    for line in output.splitlines():
        if line.startswith(("FAILED ", "ERROR ", "SUBFAILED")):
            match = _NODE_ID.search(line)
            if match:
                ids.add(match.group(1))
    return sorted(ids)


# Bounded output (#856): a finished checker may emit megabytes that a single
# failure would otherwise copy into the agent's context. Keep the head and tail
# visible, count what was omitted, and retain the whole thing in a private log.
LOG_DIR = "sc-agent-logs"
_BOUNDED_BYTES = 4000
_ERROR_LINE = re.compile(r"(?i)(traceback|error|exception|failed|failure|assert|fatal|refused)")
_PYTEST_TALLY = re.compile(r"(\d+)\s+(passed|failed|errors?|skipped|xfailed|xpassed)")
_TOKENISH = re.compile(r"(?i)(gh[posru]_|github_pat_)[A-Za-z0-9_]{8,}")
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{12,}")
_KEYVAL = re.compile(r"(?i)((?:password|passwd|token|secret|api[_-]?key)\s*[=:]\s*)\S+")


def redact(text: str) -> str:
    """Mask high-confidence secrets in a *shared* report; the log keeps all."""
    text = _TOKENISH.sub("[redacted-token]", text)
    text = _BEARER.sub(r"\1[redacted]", text)
    return _KEYVAL.sub(r"\1[redacted]", text)


def _byte_chunk(text: str, budget: int, *, tail: bool) -> str:
    raw = text.encode("utf-8", "replace")
    chunk = raw[-budget:] if tail else raw[:budget]
    return chunk.decode("utf-8", "ignore")


def private_log_path(kind: str, content: str, *, git_dir: Path | None = None) -> Path | None:
    """Persist full command output privately, keyed by content identity.

    Logs live in ``<git dir>/sc-agent-logs/`` beside the ticket worktree: never
    committed, and safe to delete at any time (delete the directory, or the
    worktree, to clear them). Identical output reuses one file, so a repeated
    failure never piles up duplicates. Returns ``None`` when no log can be
    written; a missing log must never fail a validation step.
    """
    digest = hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()[:16]
    try:
        if git_dir is None:
            git_dir = Path(git("rev-parse", "--absolute-git-dir").strip())
        folder = git_dir / LOG_DIR
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / f"{kind}-{digest}.log"
        if not path.exists():
            tmp = folder / f".{kind}-{digest}.tmp"
            tmp.write_text(content, encoding="utf-8")
            tmp.replace(path)
        return path
    except (OSError, SystemExit, ValueError):
        return None


def summarize_output(stdout: str, stderr: str, returncode: int, *,
                     label: str, log_path: Path | None = None,
                     budget: int = _BOUNDED_BYTES) -> str:
    """Bounded, secret-safe report of a finished command.

    Reports the label, exit status, pytest tallies, failing node ids, exact
    error-looking lines, output size and the private log path. Success prints
    only concise evidence. A failure is never hidden: the head and tail stay
    visible with an explicit omitted-byte count, and the full output is
    retrievable from the private log. stderr is merged so its meaning is kept.
    """
    combined = f"{stdout or ''}{stderr or ''}"
    total = len(combined.encode("utf-8", "replace"))
    tally = ", ".join(f"{n} {kind}" for n, kind in _PYTEST_TALLY.findall(stdout or ""))
    lines = [f"{label}: exit {returncode}" + (f" ({tally})" if tally else "")]
    ids = failing_ids(stdout or "")
    if ids:
        lines.append("  failing: " + ", ".join(ids)[:600])
    if returncode == 0:
        lines.append(f"  ok; {total} bytes output")
    else:
        for raw in [ln for ln in combined.splitlines() if _ERROR_LINE.search(ln)][:10]:
            lines.append("  ! " + redact(raw)[:400])
        if total <= budget:
            lines.append(redact(combined))
        else:
            head = _byte_chunk(combined, budget // 3, tail=False)
            tail = _byte_chunk(combined, budget - budget // 3, tail=True)
            omitted = total - len(head.encode()) - len(tail.encode())
            lines.append(redact(head))
            lines.append(f"… {omitted} bytes omitted; head+tail of {total}; bounded to {budget}B")
            lines.append(redact(tail))
    if log_path is not None:
        lines.append(f"  full log: {log_path}")
    return "\n".join(line for line in lines if line)


def unquarantined(ids: list[str]) -> list[str]:
    """Failing ids with no live entry in tests/quarantine.json (#700): red nobody owns."""
    import datetime
    try:
        entries = json.loads((ROOT / "tests" / "quarantine.json").read_text())["entries"]
    except (OSError, ValueError, KeyError, TypeError):
        entries = {}
    if not isinstance(entries, dict):
        entries = {}  # a corrupt file must excuse nothing, never crash the gate
    today = datetime.date.today().isoformat()

    def live(entry) -> bool:
        # A quarantine line excuses red only while it names an owner, a ticket
        # and an unexpired date; anything less is red nobody answers for.
        return (isinstance(entry, dict) and bool(str(entry.get("owner", "")).strip())
                and bool(entry.get("ticket")) and str(entry.get("expires", "")) >= today)

    return [i for i in ids if not live(entries.get(i))]


def attribute_failures(ids: list[str], head_output: str) -> dict[str, dict]:
    """Per failing id: baseline / new / unknown against the exact base commit (#3449).

    Baseline means it fails the same way at ``merge-base HEAD origin/develop``
    (exact-SHA cache first, else one run at that SHA under a host test permit).
    Passing or absent at base is new; an unestablished base result is unknown.
    """
    base = git("merge-base", "HEAD", "origin/develop", check=False).strip()
    common = git("rev-parse", "--git-common-dir", check=False).strip()
    cache = (ROOT / common).resolve() / "sc-baseline-results.json" if common else None
    return regression_attribution.attribute(ids, head_output, base, ROOT, cache=cache,
                                            head_root=str(ROOT))


def blocking_red(label: str, res: subprocess.CompletedProcess, verdicts: dict[str, dict]) -> bool:
    """Print each failing test's verdict; True when anything is new or unproven."""
    by = {kind: sorted((i, v["reason"]) for i, v in verdicts.items() if v["verdict"] == kind)
          for kind in ("baseline", "new", "unknown")}
    for test, why in by["baseline"][:20]:
        print(f"  baseline red (nonblocking, recorded): {test}: {why}")
    if not by["new"] and not by["unknown"]:
        return False
    log = private_log_path("check-" + re.sub(r"\W+", "-", label), res.stdout + res.stderr)
    print(summarize_output(res.stdout, res.stderr, res.returncode, label=label, log_path=log))
    if by["new"]:
        print(f"  YOUR failures ({len(by['new'])}, new at this head; they block):")
        for test, why in by["new"][:20]:
            print(f"    {test}: {why}")
    if by["unknown"]:
        print(f"  BASELINE UNPROVEN ({len(by['unknown'])}; blocks, nothing is excused without proof):")
        for test, why in by["unknown"][:20]:
            print(f"    {test}: {why}")
        print("  Rerun ship when a test permit is free; exact-base results are cached once known.")
    return True


def commit_private_slice(a: argparse.Namespace) -> int:
    """Optional atomic commit in an agent-owned worktree; never sweep user files."""
    if not a.message:
        return 0
    task = private_task()
    if task is None:
        print("automatic commits require a private worktree created by agent.py start")
        return 2
    if a.dry_run:
        print("--dry-run cannot be combined with --message (which creates a commit)")
        return 2
    paths = [p.strip() for p in a.files.split(",") if p.strip()]
    if a.files and (not paths or any(
            Path(p).is_absolute() or ".." in Path(p).parts
            or p in {".", "./"} or p.startswith(("-", ":"))
            or any(c in p for c in "*?[]\x00")
            or (ROOT / p).is_dir() for p in paths)):
        print("--files requires literal, named repository-relative files, not directories or Git globs")
        return 2
    # Stage ALL tracked edits in this private worktree; --files additionally
    # includes named new files, never an uncontrolled untracked directory sweep.
    staged = subprocess.run(["git", "add", "-u"],
                            cwd=ROOT, capture_output=True, text=True)
    if staged.returncode == 0 and paths:
        staged = subprocess.run(["git", "--literal-pathspecs", "add", "-A", "--", *paths],
                                cwd=ROOT, capture_output=True, text=True)
    if staged.returncode:
        print("staging failed: " + staged.stderr.strip()[:500])
        return 2
    loose = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "--", "src", "tests", "scripts"],
                           cwd=ROOT, capture_output=True, text=True).stdout.split()
    if loose:
        print("untracked file(s) would be left out of this commit and break importers "
              f"(#700); name them with --files or delete them: {', '.join(loose)[:400]}")
        return 2
    # A module added to or removed from src/ must appear in pyproject py-modules (#690).
    moved = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=AD", "--", "src"],
                           cwd=ROOT, capture_output=True, text=True).stdout.split()
    if any(m.startswith("src/") and m.endswith(".py") and "/" not in m[4:] for m in moved):
        sync = subprocess.run([sys.executable, "scripts/ci/sync_pyproject.py"],
                              cwd=ROOT, capture_output=True, text=True)
        if sync.returncode == 0:
            subprocess.run(["git", "add", "pyproject.toml"], cwd=ROOT, capture_output=True, text=True)
        else:
            print("WARNING: could not sync pyproject py-modules: " + (sync.stderr or sync.stdout).strip()[:200])
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT)
    if diff.returncode == 0:
        print("no changes to commit; shipping any existing unpublished commits")
        return 0
    if diff.returncode != 1:
        print("cannot determine staged changes; refusing to commit")
        return 2
    number = task["issue"]
    message = a.message.strip()
    if not message:
        print("--message must be nonempty")
        return 2
    if closing_text_refused({"--message": message}, commits=False):
        return 2
    if not re.search(rf"(?<!\d)#{number}(?!\d)", message):
        message += f" (Refs #{number})"
    committed = subprocess.run(["git", "commit", "-m", message], cwd=ROOT,
                               capture_output=True, text=True)
    if committed.returncode:
        print("commit failed: " + (committed.stderr or committed.stdout).strip()[:500])
        return 2
    print(f"committed private slice for #{number}")
    return 0


def persist_private_task(task: dict) -> bool:
    """Atomic, untracked delivery journal for an agent-owned worktree."""
    try:
        folder = Path(git("rev-parse", "--absolute-git-dir").strip())
        destination = folder / "sc-agent-task.json"
        temporary = folder / f"sc-agent-task-{uuid.uuid4().hex}.tmp"
        try:
            temporary.write_text(json.dumps(task, indent=2) + "\n", encoding="utf-8")
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        return True
    except OSError as exc:
        print(f"WARNING: cannot persist private handover journal: {exc}")
        return False


def shipment_verification(skip_checks: bool, checks_run: list[str],
                          unverified_checks: list[str], baseline_red=()) -> str:
    """Stable evidence for a pushed SHA, including an uncertain push result."""
    detail = ("not run (unverified)" if skip_checks else
              (", ".join(sorted(set(checks_run))) or "no affected tests selected"))
    if unverified_checks:
        detail += "; unresolved checks: " + ", ".join(sorted(set(unverified_checks)))
    if baseline_red:
        detail += ("; baseline red (nonblocking, same failure at the exact base): "
                   + ", ".join(sorted(set(baseline_red)))[:1500])
    return detail


def recover_uncertain_push(task: dict) -> bool:
    """Fence a lost push acknowledgement before rebase or another shipment.

    If the remote contains the exact SHA, convert the durable private receipt
    into a replayable GitHub handover. If it does not, preserve the unpublished
    work and resume the ordinary non-force push path. Git errors fail closed.
    """
    pending = task.get("pending_push")
    if "pending_push" not in task:
        return True
    if not isinstance(pending, dict):
        print("invalid pending push receipt; manual review required")
        return False
    sha = pending.get("sha")
    if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{40,64}", sha):
        print("invalid pending push SHA; manual review required")
        return False
    branch = task.get("branch")
    if not isinstance(branch, str) or not branch.startswith(f"sc/issue-{task['issue']}-"):
        print("ticket worktree has no safe issue branch; refusing direct develop push")
        return False
    integrated = subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/develop"],
                                cwd=ROOT, capture_output=True)
    if integrated.returncode == 0:
        newer = dict(task)
        newer.pop("pending_push", None)
        newer["pending_handover"] = pending
        if not persist_private_task(newer):
            return False
        task.clear()
        task.update(newer)
        print(f"PR integration contains SHA {sha[:12]}; replaying handover")
        return True
    if integrated.returncode not in (1,):
        print("cannot establish develop ancestry for uncertain ticket PR; retry later")
        return False
    remote_ref = subprocess.run(["git", "ls-remote", "origin", f"refs/heads/{branch}"],
                                cwd=ROOT, capture_output=True, text=True)
    if remote_ref.returncode:
        print("cannot establish ticket branch push outcome; retry later")
        return False
    remote_sha = remote_ref.stdout.split()[0] if remote_ref.stdout.split() else ""
    newer = dict(task)
    newer.pop("pending_push", None)
    if not persist_private_task(newer):
        return False
    task.clear()
    task.update(newer)
    if remote_sha == sha:
        print(f"ticket branch contains previously uncertain SHA {sha[:12]}; continuing PR delivery")
    else:
        print(f"ticket branch does not contain uncertain SHA {sha[:12]}; retrying branch publication")
    return True


def recover_pending_handover(task: dict) -> bool:
    """Retry a previously pushed SHA, never describe an unpublished SHA as shipped."""
    pending = task.get("pending_handover")
    if "pending_handover" not in task:
        return True
    if not isinstance(pending, dict):
        print("invalid pending handover receipt; manual review required")
        return False
    sha = pending.get("sha")
    if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{40,64}", sha):
        print("invalid private handover receipt; review it before continuing")
        return False
    ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/develop"],
                              cwd=ROOT, capture_output=True)
    if ancestor.returncode:
        print("pending handover SHA is not on develop; preserving journal")
        return False
    if not publish_ship_handover(task, sha, pending.get("files") or [],
                                 pending.get("verification") or "not run (unverified)",
                                 pending.get("next") or ""):
        return False
    newer = dict(task)
    newer.pop("pending_handover", None)
    if not persist_private_task(newer):
        return False
    task.pop("pending_handover", None)
    return True


def complete_ticket_pr(task: dict, sha: str, verification: str) -> tuple[bool, str]:
    """Retired classic merge entry point; preserve legacy work without publishing."""
    return False, "classic shipment retired; explicit coordinator handoff required (#3910)"


def recover_pending_pr(task: dict) -> bool:
    """Resume an opened/auto-merge PR and convert it to a handover only after merge."""
    pending = task.get("pending_pr")
    if pending is None:
        return True
    if not isinstance(pending, dict) or not re.fullmatch(r"[a-f0-9]{40,64}", str(pending.get("sha", ""))):
        print("invalid pending PR receipt; manual review required")
        return False
    sha = pending["sha"]
    integrated = subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/develop"],
                                cwd=ROOT, capture_output=True)
    if integrated.returncode == 1:
        merged, status = complete_ticket_pr(task, sha, pending.get("verification", "not run (unverified)"))
        if not merged:
            print(f"pending ticket PR remains open; {status}")
            return False
        subprocess.run(["git", "fetch", "-q", "origin", "develop"], cwd=ROOT, capture_output=True)
        integrated = subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/develop"],
                                    cwd=ROOT, capture_output=True)
    if integrated.returncode != 0:
        print("cannot verify pending PR integration; preserve its receipt")
        return False
    newer = dict(task, pending_handover=pending)
    newer.pop("pending_pr", None)
    if not persist_private_task(newer):
        return False
    task.clear()
    task.update(newer)
    return recover_pending_handover(task)


def publish_ship_handover(task: dict | None, sha: str, changed: list[str],
                          verification: str, next_action: str, done: str = "") -> bool:
    """Best-effort, idempotent evidence; never reinterpret a failed push as success."""
    if task is None:
        return True
    number = task["issue"]
    marker = f"<!-- sc-ship v1 sha={sha} -->"
    try:
        comments = issue_comments(number)
        if isinstance(comments, list) and any(
                marker in str(c.get("body") or "") for c in comments):
            return True
        body = (f"Progress: integrated ticket PR source at {sha[:12]}{'; ' + done if done else ''}\n"
                f"Handover: {next_action or 'Review remaining issue acceptance criteria against develop'}\n"
                f"Commit: {sha}\nVerification: {verification}\n"
                f"Files: {', '.join(changed[:20]) or 'see commit'}\n{marker}")
        posted = gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{number}/comments",
                    "-f", f"body={body}")
        if not isinstance(posted, dict) or not isinstance(posted.get("id"), int):
            raise td.DigestError("GitHub did not confirm ship handover")
        return True
    except td.DigestError as exc:
        print(f"WARNING: ticket PR source {sha[:12]} landed, but issue handover failed: {exc}")
        return False


def primary_checkout_refusal() -> str:
    """Non-empty when ship runs from the owner's primary clone (#688).

    Agents work only in private worktrees from ``agent.py start``; shipping
    from the primary checkout would push whatever happens to be committed there.
    """
    if (ROOT / ".git").is_dir() and private_task() is None:
        return (f"refusing to ship from the primary checkout {ROOT}: run "
                "'python3 scripts/agent.py start <issue>' and ship from its private worktree")
    return ""


def abandon_generated(remote_before: str, code: int) -> int:
    """A gate that stops a push must not strand this shipment's generated PATCH/changelog
    commits: the next ship would stack the agent's fix on top of them and the changelog
    guard would then refuse as a "hand-edit" (#700). Discard only the verified commits."""
    try:
        changelog.recover(ROOT, remote_before)
        ship_patch.recover_private_patch(ROOT, remote_before)
    except (ship_patch.PatchAllocationError, changelog.ChangelogError) as exc:
        print(f"generated PATCH/changelog commits kept (not provably discardable): {exc}")
    return code


def pending_pr_freshness(task: dict) -> str:
    """Classify the exact pending SHA against the already fetched develop."""
    pending = task.get("pending_pr")
    if not isinstance(pending, dict) or not re.fullmatch(r"[a-f0-9]{40,64}", str(pending.get("sha", ""))):
        return "unknown"
    sha = pending["sha"]
    integrated = subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/develop"],
                                cwd=ROOT, capture_output=True)
    if integrated.returncode == 0:
        return "integrated"
    if integrated.returncode != 1:
        return "unknown"
    fresh = subprocess.run(["git", "merge-base", "--is-ancestor", "origin/develop", sha],
                           cwd=ROOT, capture_output=True)
    if fresh.returncode == 0:
        return "current"
    if fresh.returncode != 1:
        return "unknown"
    return "stale"


def resume_pending_shipment(task: dict) -> int:
    """Reconcile integrated legacy receipts only; never reallocate or merge."""
    if pending_pr_freshness(task) == "integrated":
        return 0 if recover_pending_pr(task) else 7
    print("legacy PR receipt preserved; explicit coordinator handoff required (#3910)")
    return 7



QUEUE_LABEL = "sc-integration-ready"


def queued_receipt(task: dict | None) -> dict | None:
    receipt = (task or {}).get("pending_pr")
    return receipt if isinstance(receipt, dict) and receipt.get("queued") is True else None


def queue_journal(task: dict, receipt: dict | None) -> bool:
    newer = dict(task)
    if receipt is None:
        newer.pop("pending_pr", None)
    else:
        newer["pending_pr"] = receipt
    if not persist_private_task(newer):
        return False
    task.clear()
    task.update(newer)
    return True


def queue_json(*args):
    response = gh_cli(*args, "--repo", REPO)
    if response.returncode:
        raise td.DigestError("queue PR operation failed: " + (response.stderr or response.stdout).strip()[:240])
    try:
        return json.loads(response.stdout)
    except ValueError as exc:
        raise td.DigestError("invalid queue PR response") from exc


INTEGRATION_MERGE = "chore(integration): merge current develop into source"


def coordinator_tail(head: str, tip: str) -> bool:
    """True when *tip* is the serial coordinator's integration of exactly *head*.

    That is one generated PATCH commit touching only the version file, on top of
    *head* itself or of the coordinator's object-only merge of develop into it.
    """
    parents = git("show", "-s", "--format=%P", tip, check=False).split()
    if (len(parents) != 1
            or not git("show", "-s", "--format=%s", tip, check=False).strip().endswith(ship_patch.MARKER)
            or git("diff", "--name-only", parents[0], tip, check=False).split() != ["src/version.py"]):
        return False
    if parents[0] == head:
        return True
    pair = git("show", "-s", "--format=%P", parents[0], check=False).split()
    return (len(pair) == 2 and pair[1] == head
            and git("show", "-s", "--format=%s", parents[0], check=False).strip() == INTEGRATION_MERGE)


def only_coordinator_commits(head: str, tip: str, develop: str) -> bool:
    """*tip* contains *head*, and everything else it adds beyond develop is the coordinator's (#3560).

    The serial coordinator may merge develop into a waiting source more than once
    before its PATCH commit. Allow only those object-only integration merges and
    generated PATCH commits that touch nothing but the version file; any other
    commit is someone's unreviewed work and fails closed.
    """
    if not _ancestor(head, tip):
        return False
    extra = git("rev-list", "--parents", tip, f"^{head}", f"^{develop}", check=False).splitlines()
    for line in extra:
        sha, *parents = line.split()
        subject = git("show", "-s", "--format=%s", sha, check=False).strip()
        if len(parents) == 2:
            if subject != INTEGRATION_MERGE or not any(_ancestor(p, develop) for p in parents):
                return False
        elif (len(parents) != 1 or not subject.endswith(ship_patch.MARKER)
              or git("diff", "--name-only", parents[0], sha, check=False).split() != ["src/version.py"]):
            return False
    return bool(extra) or head == tip


def coordinator_advanced(source: str, tip: str) -> bool:
    """*tip* is the coordinator's candidate for *source*, after any number of develop merges (#8842)."""
    if coordinator_tail(source, tip):
        return True
    return (git("show", "-s", "--format=%s", tip, check=False).strip().endswith(ship_patch.MARKER)
            and only_coordinator_commits(source, tip, "origin/develop"))


def drop_superseded_candidate(source: str, tip: str) -> bool:
    """Drop a checked-out candidate PATCH the coordinator has since replaced with *tip* (#8842).

    Only that exact generated version-only commit goes, and only when everything
    beneath it is already inside *tip*; a later fast-forward then loses nothing.
    """
    head = git("rev-parse", "HEAD").strip()
    if (_ancestor(head, tip) or not ship_patch.is_generated_head(ROOT)
            or not _ancestor(source, "HEAD^") or not _ancestor("HEAD^", tip)):
        return False
    try:
        return ship_patch.recover_private_patch(ROOT, tip)
    except ship_patch.PatchAllocationError as exc:
        print(f"superseded candidate kept: {exc}")
        return False


def published_patch_commit(sha: str, remote_tip: str) -> bool:
    """A coordinator PATCH commit already on the remote ticket branch: history, not a source edit."""
    return bool(remote_tip) and (
        _ancestor(sha, remote_tip)
        and len(git("show", "-s", "--format=%P", sha, check=False).split()) == 1
        and git("show", "-s", "--format=%s", sha, check=False).strip().endswith(ship_patch.MARKER)
        and git("diff", "--name-only", sha + "^", sha, check=False).split() == ["src/version.py"])


def generated_patch_commit(sha: str) -> bool:
    """An exact coordinator PATCH allocation, wherever it now sits (e.g. a superseded candidate).

    The content must be what ``ship_patch`` derives from the commit's own parent; a hand edit,
    even under the marker subject, is not.
    """
    parents = git("show", "-s", "--format=%P", sha, check=False).split()
    if (len(parents) != 1
            or not git("show", "-s", "--format=%s", sha, check=False).strip().endswith(ship_patch.MARKER)
            or git("diff", "--name-only", parents[0], sha, check=False).split() != ["src/version.py"]):
        return False
    before = git("show", f"{parents[0]}:src/version.py", check=False)
    after = git("show", f"{sha}:src/version.py", check=False).strip()
    try:
        floor = ship_patch.parsed(after)[2] - 1  # the coordinator may skip published numbers
        current = ship_patch.parsed(before)[2]
        return after == ship_patch.shipment_source(
            before, parents[0], patch_floor=floor if floor > current else None).strip()
    except ship_patch.PatchAllocationError:
        return False


def first_metadata_edit(base: str, head: str, remote_tip: str) -> tuple[str, str]:
    """(commit, path) of the first hand edit of src/version.py or CHANGELOG.md in *base*..*head*, or ("", "")."""
    for path in ("src/version.py", "CHANGELOG.md"):
        edits = git("log", "--full-history", "--no-merges", "--format=%H",
                    f"{base}..{head}", "--", path).split()
        for sha in reversed(edits):
            if not (published_patch_commit(sha, remote_tip) or generated_patch_commit(sha)):
                return sha, path
    return "", ""


def release_metadata_edit(base: str, head: str, remote_tip: str) -> str:
    """The first of src/version.py or CHANGELOG.md that *base*..*head* edits by hand, or ""."""
    return first_metadata_edit(base, head, remote_tip)[1]


def metadata_history_refused(base: str, head: str, branch: str, remote_tip: str) -> bool:
    """Refuse, with steps that clear it, a history the coordinator would refuse for good (#10175)."""
    sha, path = first_metadata_edit(base, head, remote_tip)
    if not sha:
        return False
    print(f"RELEASE METADATA REFUSED: source history edits {path} in commit {sha[:12]}. Restoring develop's "
          "copy in another commit, or merging develop, does not clear this. Rebuild your own branch as one commit:")
    for step in hold_ledger.rebuild_steps(branch, remote_tip):
        print(f"  {step}")
    return True


def queued_followup(task: dict) -> str | None:
    """The open PR's head when this worktree only fast-forwards it with its owner's new work (#8842).

    ``""``: the PR head is HEAD or ahead of it, or anything is unproven (the
    queued resume decides). Otherwise the receipt's source and the PR head are
    both inside HEAD (or HEAD has uncommitted edits on top of them), so shipping
    again publishes by a plain push and loses nothing.
    """
    receipt = queued_receipt(task) or {}
    number, source, branch = receipt.get("pr"), receipt.get("sha"), task.get("branch")
    head = git("rev-parse", "HEAD").strip()
    if (type(number) is not int or not re.fullmatch(r"[0-9a-f]{40}", str(source))
            or not re.fullmatch(r"[0-9a-f]{40}", head) or not isinstance(branch, str)
            or not branch.startswith(f"sc/issue-{task['issue']}-")
            or git("branch", "--show-current").strip() != branch
            or not _ancestor(source, head)):
        return ""
    try:
        git("fetch", "-q", "origin", "develop")
        row = queue_json("pr", "view", str(number), "--json",
                         "number,headRefName,headRefOid,baseRefName,isCrossRepository,isDraft,state")
    except (td.DigestError, SystemExit, OSError):
        return ""
    state, tip = remote_branch_tip(branch)
    if (not isinstance(row, dict) or row.get("number") != number or row.get("state") != "OPEN"
            or row.get("headRefName") != branch or row.get("baseRefName") != "develop"
            or row.get("isCrossRepository") is not False or row.get("isDraft") is not False
            or state != "ok" or row.get("headRefOid") != tip or not _ancestor(tip, head)):
        return ""
    if git("status", "--porcelain", "--untracked-files=no").strip():
        return tip
    return tip if head != tip and not coordinator_advanced(source, head) else ""


def requeue_rebased_head(task: dict, receipt: dict, head: str) -> dict | None:
    """Re-point a queued receipt at the owner's rebased head (#3426, #3461); None fails closed.

    After a queue merge conflict the owner rebases its own ticket branch, so the
    PR head no longer equals the receipt's source. Accept the new head only when
    it is this ticket's same-repo PR to develop and the net change against
    develop is still source-only (no version or changelog edit, not a generated
    PATCH head). An open PR's head and the remote branch must equal local HEAD.
    A PR the coordinator already merged (so ``finish`` can reconcile it) must
    have the remote branch equal to its head, and that head must be HEAD or the
    coordinator's integration of exactly HEAD (``coordinator_tail``).
    """
    number, branch = receipt.get("pr"), task["branch"]
    if type(number) is not int or number < 1 or not re.fullmatch(r"[0-9a-f]{40}", head):
        return None
    try:
        git("fetch", "-q", "origin", "develop")
        probe = subprocess.run(["git", "ls-remote", "origin", f"refs/heads/{branch}"],
                               cwd=ROOT, capture_output=True, text=True)
        remote_tip = "" if probe.returncode else (probe.stdout.split() or [""])[0]
        row = queue_json("pr", "view", str(number), "--json",
                         "number,headRefName,headRefOid,baseRefName,isCrossRepository,isDraft,state,"
                         "mergeCommit")
    except (td.DigestError, SystemExit, OSError):
        return None
    merged = isinstance(row, dict) and row.get("state") == "MERGED"
    if (not isinstance(row, dict) or row.get("number") != number
            or row.get("headRefName") != branch or row.get("baseRefName") != "develop"
            or row.get("isCrossRepository") is not False or row.get("isDraft") is not False
            or (remote_tip or not merged) and row.get("headRefOid") != remote_tip):
        return None  # GitHub may delete a merged PR's branch; an open PR's must match
    develop = "origin/develop"
    if merged:
        merge = str((row.get("mergeCommit") or {}).get("oid") or "")
        pr_head = str(row.get("headRefOid") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", merge) or not re.fullmatch(r"[0-9a-f]{40}", pr_head):
            return None
        # #3560: HEAD is already inside the merged PR (a follow-up the coordinator
        # integrated, however many develop merges it took): nothing local is unshipped.
        if not (head == pr_head or coordinator_tail(head, pr_head)
                or only_coordinator_commits(head, pr_head, merge + "^1")):
            return None
        develop = merge + "^1"
    elif row.get("state") != "OPEN" or remote_tip != head:
        return None
    base = git("merge-base", develop, head, check=False).strip()
    if (not re.fullmatch(r"[0-9a-f]{40}", base) or ship_patch.is_generated_head(ROOT)
            or git("diff", "--name-only", base, head, "--", "src/version.py", "CHANGELOG.md",
                   check=False).strip()
            or not merged and metadata_history_refused(develop, head, branch, remote_tip)):
        return None
    newer = {key: value for key, value in receipt.items() if key != "merge_sha"}
    newer.update(sha=head, remote_sha=head)
    if task.get("conflict_repair_head") == receipt.get("sha") and head != receipt.get("sha"):
        newer["verification"] = "not run (unverified; repaired source requires fresh evidence)"
    if not queue_journal(task, newer):
        return None
    action = "reconciling its merge" if row.get("state") == "MERGED" else "re-handing"
    print(f"queued receipt re-pointed {str(receipt.get('sha'))[:12]} -> {head[:12]} "
          f"(own rebased branch, source-only); {action} PR #{number}")
    return newer


def resume_queued_shipment(task: dict) -> int:
    """Resume source-only submission; never allocate or rewrite after handoff."""
    ship_telemetry.mark("handoff")
    receipt = queued_receipt(task)
    if receipt is None:
        return 7
    source, branch = receipt.get("sha"), task.get("branch")
    if (not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{40}", source)
            or not isinstance(branch, str) or not re.fullmatch(
                rf"sc/issue-{task['issue']}-[a-zA-Z0-9._-]+", branch)
            or git("branch", "--show-current").strip() != branch):
        print("queued delivery identity or clean worktree not confirmed; preserving receipt "
              "(wrong branch or malformed receipt: run from the ticket's own worktree)")
        return 7
    if dirty := git("status", "--porcelain").strip():
        print("queued delivery identity or clean worktree not confirmed; preserving receipt "
              f"(uncommitted: {', '.join(dirty.split()[1::2][:5])}; commit it, then run agent.py ship)")
        return 7
    head = git("rev-parse", "HEAD").strip()
    if head not in (source, receipt.get("merge_sha")):
        # The serial coordinator may already have added exactly its object-only
        # develop merge and generated PATCH to this ticket branch. Keep the
        # original source receipt in that case: the exact PR identity and merge
        # ancestry below decide whether it is safe to hand off or reconcile.
        # User rebases still go through the stricter source-only requeue path.
        _git_rc("fetch", "-q", "origin", "develop")
        if not coordinator_advanced(source, head):
            requeued = requeue_rebased_head(task, receipt, head)
            if requeued is None:
                print("queued delivery identity or clean worktree not confirmed; preserving receipt "
                      f"(HEAD {head[:12]} is not the queued {source[:12]} and is not the PR head: "
                      f"run agent.py ship to publish new commits; if refused, "
                      f"agent.py recover {task['issue']} first)")
                return 7
            receipt, source = requeued, head
    try:
        git("fetch", "-q", "origin", "develop")
        number = receipt.get("pr")
        if number is None:
            if not ensure_live_task_claim(task, branch_diff()):
                return 7
            # Receipt precedes network mutations; discover a PR whose create
            # acknowledgement was lost instead of submitting a second one.
            rows = queue_json("pr", "list", "--head", branch, "--base", "develop",
                              "--state", "open", "--json", "number,headRefOid")
            if not isinstance(rows, list) or len(rows) > 1:
                return 7
            if rows:
                if rows[0].get("headRefOid") not in (source, receipt.get("remote_sha")):
                    print(f"open PR for {branch} is at an unknown head; preserving receipt; "
                          f"run agent.py recover {task['issue']}, then agent.py ship")
                    return 7
                number = rows[0].get("number")
            else:
                title = git("log", "-1", "--format=%s", source).strip()[:240]
                body = (f"Refs #{task['issue']}\n\nQueued source SHA: {source}\n"
                        f"Source checks: {receipt.get('verification', 'not run (unverified)')}\n"
                        "Serial coordinator owns PATCH allocation; integrated tree unverified.")
                if closing_text_refused({"PR title": title, "PR body": body}):
                    return 2
                expected = receipt.get("remote_sha")
                if not isinstance(expected, str) or (expected and not re.fullmatch(r"[0-9a-f]{40}", expected)):
                    return 7
                probe = subprocess.run(["git", "ls-remote", "origin", f"refs/heads/{branch}"],
                                       cwd=ROOT, capture_output=True, text=True)
                if probe.returncode:
                    return 7
                actual = probe.stdout.split()[0] if probe.stdout.split() else ""
                if actual != source:
                    if actual != expected:
                        print("queue branch changed; refusing overwrite")
                        return 7
                    push = agent_network.remote_command(
                        ["push", f"--force-with-lease=refs/heads/{branch}:{expected}",
                         "origin", f"{source}:refs/heads/{branch}"], cwd=ROOT)
                    if push.returncode:
                        return 7
                created = gh_cli("pr", "create", "--repo", REPO, "--head", branch, "--base", "develop",
                                 "--title", title, "--label", QUEUE_LABEL, "--body", body)
                if created.returncode:
                    return 7
                suffix = created.stdout.strip().rsplit("/", 1)[-1]
                number = int(suffix) if suffix.isdigit() else None
            if type(number) is not int or number < 1:
                return 7
            receipt = dict(receipt, pr=number)
            if not queue_journal(task, receipt):
                return 7
        if type(number) is not int or number < 1:
            return 7
        row = queue_json("pr", "view", str(number), "--json",
                         "number,headRefName,headRefOid,baseRefName,isCrossRepository,"
                         "isDraft,state,labels,autoMergeRequest,mergeCommit,title,body")
        if (not isinstance(row, dict) or row.get("number") != number
                or row.get("headRefName") != branch or row.get("baseRefName") != "develop"
                or row.get("isCrossRepository") is not False or row.get("isDraft") is not False):
            return 7
        if row.get("state") == "OPEN":
            # A worker may have force-with-lease-rebased the original ticket
            # branch after this worktree last wrote its receipt. Do not report
            # the old source as handed off again: first prove the PR and branch
            # still name the same head, then adopt only a fast-forward from the
            # receipt's exact source. Divergent rebases remain explicit owner
            # recovery; nothing here force-pushes or resolves conflicts.
            pr_head = row.get("headRefOid")
            state, remote_tip = remote_branch_tip(branch)
            if (not isinstance(pr_head, str) or not re.fullmatch(r"[0-9a-f]{40}", pr_head)
                    or state != "ok" or remote_tip != pr_head):
                print(f"queued PR #{number} head does not match its remote branch; preserving receipt")
                return 7
            local_head = git("rev-parse", "HEAD").strip()
            if (local_head == source != pr_head and receipt.get("remote_sha") == pr_head
                    and _ancestor(pr_head, source)):
                # Our checked follow-up on top of the PR head: a plain push, never forced.
                if closing_text_refused({"PR title": row.get("title"), "PR body": row.get("body")}):
                    return 2
                if not ensure_live_task_claim(task, branch_diff()):
                    return 7
                push = agent_network.remote_command(
                    ["push", "origin", f"{source}:refs/heads/{branch}"], cwd=ROOT)
                if push.returncode:
                    print(f"push to queued PR #{number} rejected; preserving receipt; rerun ship")
                    return 7
                receipt = dict(receipt, remote_sha=source)
                if not queue_journal(task, receipt):
                    return 7
                row = dict(row, headRefOid=source)
            elif (local_head != pr_head
                    and not _git_rc("fetch", "-q", "origin", branch).returncode
                    and coordinator_advanced(source, pr_head)
                    and (_ancestor(local_head, pr_head)
                         or drop_superseded_candidate(source, pr_head))):
                pass  # The coordinator's own candidate for this source: keep the receipt.
            elif local_head != pr_head:
                if (local_head != source
                        or _git_rc("merge-base", "--is-ancestor", local_head, pr_head).returncode):
                    print(f"queued PR #{number} advanced outside the receipt's fast-forward; "
                          f"manual recovery required: run agent.py recover {task['issue']}, "
                          "then agent.py ship")
                    return 7
                fetch = _git_rc("fetch", "-q", "origin", branch)
                if fetch.returncode:
                    print(f"cannot fetch queued PR #{number} head; preserving receipt")
                    return 7
                ff = _git_rc("merge", "--ff-only", pr_head)
                if ff.returncode or git("rev-parse", "HEAD").strip() != pr_head:
                    print(f"cannot fast-forward to queued PR #{number} head; preserving receipt")
                    return 7
                updated = requeue_rebased_head(task, receipt, pr_head)
                if updated is None:
                    print(f"queued PR #{number} head failed source-only revalidation; "
                          "preserving receipt")
                    return 7
                receipt, source = updated, pr_head
            labels = {label.get("name") for label in row.get("labels", [])}
            if row.get("autoMergeRequest") is not None:
                print("independent auto-merge is enabled; refusing queue handoff")
                return 7
            if QUEUE_LABEL not in labels:
                if row.get("headRefOid") != source or not ensure_live_task_claim(task, branch_diff()):
                    return 7
                label = gh_cli("pr", "edit", str(number), "--repo", REPO, "--add-label", QUEUE_LABEL)
                if label.returncode:
                    return 7
                # A successful edit acknowledgement is not queue membership.
                # The coordinator may already advance the head; in that case
                # preserve the receipt and let normal reconciliation prove it.
                confirmed = queue_json("pr", "view", str(number), "--json",
                                       "number,headRefName,headRefOid,baseRefName,isCrossRepository,"
                                       "isDraft,state,labels,autoMergeRequest")
                if (not isinstance(confirmed, dict)
                        or confirmed.get("number") != number
                        or confirmed.get("headRefName") != branch
                        or confirmed.get("headRefOid") != source
                        or confirmed.get("baseRefName") != "develop"
                        or confirmed.get("isCrossRepository") is not False
                        or confirmed.get("isDraft") is not False
                        or confirmed.get("state") != "OPEN"
                        or "autoMergeRequest" not in confirmed
                        or confirmed["autoMergeRequest"] is not None
                        or QUEUE_LABEL not in {item.get("name") for item in confirmed.get("labels") or []
                                               if isinstance(item, dict)}):
                    print(f"PR #{number} handoff not confirmed; preserving receipt; rerun ship")
                    return 7
            print(f"PR #{number} handed to serial integration; source {source[:12]}; rerun ship to reconcile")
            return 7
        if row.get("state") != "MERGED":
            print("queued PR closed without merge; preserving source and receipt")
            return 7
        head = row.get("headRefOid")
        merge = (row.get("mergeCommit") or {}).get("oid")
        if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)
                   for sha in (head, merge)):
            return 7
        git("fetch", "-q", "origin", "develop")
        parents = git("show", "-s", "--format=%P", merge).split()
        if (len(parents) != 2 or parents[1] != head
                or any(subprocess.run(["git", "merge-base", "--is-ancestor", a, b],
                                      cwd=ROOT, capture_output=True).returncode
                       for a, b in ((source, head), (merge, "origin/develop")))):
            print("queued merge ancestry not confirmed; preserving receipt")
            return 7
        if receipt.get("merge_sha") not in (None, merge):
            return 7
        receipt = dict(receipt, merge_sha=merge)
        if not queue_journal(task, receipt):
            return 7
        # A restart after this fast-forward can still match the durable merge
        # SHA. The local branch never loses source commits.
        drop_superseded_candidate(source, head)
        git("merge", "--ff-only", merge)
        verification = (str(receipt.get("verification") or "not run (unverified)")
                        + "; source checks only; integrated tree UNVERIFIED")
        # This becomes the newest handover: repeat what finish recorded while waiting (#2816).
        note = receipt.get("finish") or {}
        if note:
            verification += f"; author reported: {note.get('verification')}"
        if not publish_ship_handover(task, merge, receipt.get("files") or [], verification,
                                     note.get("next") or receipt.get("next") or "",
                                     *([note.get("done") or ""] if note else [])):
            return 7
        if not queue_journal(task, None):
            return 7
        print(f"PR #{number} integrated at {merge[:12]}; queued source reconciled")
        return 0
    except (td.DigestError, SystemExit, OSError, ValueError) as exc:
        print(f"queued delivery preserved: {exc}")
        return 7


def record_waiting_finish(task: dict, a: argparse.Namespace) -> None:
    """Put finish's text on the ticket now, while its queued PR waits to merge (#2816).

    Evidence only: never closes, labels, claims, releases or drops the receipt.
    The receipt keeps the text, so a failed post is retried by rerunning finish
    and the merge handover repeats it.
    """
    receipt = queued_receipt(task)
    if receipt is None:
        return
    number, pr = task["issue"], receipt.get("pr")
    note = finish_resolve.pending_note(
        a.done, a.next, a.verification, a.checklist, a.tests,
        closure=a.close or getattr(a, "defer_close", False))
    kept = ("text kept in this worktree's receipt" if queue_journal(task, dict(receipt, finish=note))
            else "text NOT saved locally either: keep your command")
    try:
        row = queue_json("pr", "view", str(pr), "--json", "number,state") if type(pr) is int else None
        if not isinstance(row, dict) or row.get("number") != pr or row.get("state") != "OPEN":
            raise td.DigestError("no open PR confirmed for this receipt")
        if not _SHA40.fullmatch(str(receipt.get("sha"))):
            raise td.DigestError("malformed source SHA in this receipt")
        comments = issue_comments(number)
        if not isinstance(comments, list):
            raise td.DigestError("cannot read existing handovers")
        if not finish_resolve.pending_recorded(comments, finish_resolve.pending_marker(pr, note)):
            body = (finish_resolve.pending_body(pr, receipt["sha"], receipt.get("files") or [], note)
                    + "\n" + agent_dispatch.handover_marker(agent_id(), getattr(a, "empty", False)))
            posted = gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{number}/comments",
                        "-f", f"body={body}")
            if not isinstance(posted, dict) or not isinstance(posted.get("id"), int):
                raise td.DigestError("GitHub did not confirm the comment")
        print(f"handover recorded on #{number}; PR #{pr} has not merged, ticket stays open")
    except (td.DigestError, SystemExit, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"WARNING: handover NOT recorded on #{number}: {exc}; {kept}; "
              "rerun the same agent.py finish to retry")


GENERATED_METADATA = ("src/version.py", "CHANGELOG.md")


def _git_rc(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def remote_branch_tip(branch: str) -> tuple[str, str]:
    """('ok', sha) / ('absent', '') / ('error', '') from ``git ls-remote`` (#2988)."""
    probe = _git_rc("ls-remote", "--exit-code", "origin", f"refs/heads/{branch}")
    if probe.returncode == 2:
        return "absent", ""
    if probe.returncode:
        return "error", ""
    words = probe.stdout.split()
    return ("ok", words[0]) if words else ("error", "")


def merge_origin_develop(issue: int) -> tuple[bool, list[str]]:
    """Bring HEAD up to date with origin/develop by MERGE, never rebase or reset (#2988).

    A pushed ticket branch may then only grow by fast-forward. Generated release
    metadata (src/version.py, CHANGELOG.md) always resolves to develop's content
    so the final PATCH allocator starts from the canonical base. Any other
    conflict aborts the merge and leaves the branch untouched.
    """
    if _git_rc("merge-base", "--is-ancestor", "origin/develop", "HEAD").returncode == 0:
        return True, []
    _git_rc("merge", "--no-commit", "--no-ff", "origin/develop")
    unmerged = [f for f in _git_rc("diff", "--name-only", "--diff-filter=U").stdout.split() if f]
    other = [f for f in unmerged if f not in GENERATED_METADATA]
    if other or _git_rc("rev-parse", "-q", "--verify", "MERGE_HEAD").returncode:
        _git_rc("merge", "--abort")
        return False, other
    for path in GENERATED_METADATA:
        if _git_rc("cat-file", "-e", f"origin/develop:{path}").returncode == 0:
            _git_rc("checkout", "origin/develop", "--", path)
    done = _git_rc("commit", "--no-edit", "-m", f"Merge origin/develop into ticket branch (Refs #{issue})")
    if done.returncode:
        _git_rc("merge", "--abort")
        return False, ["(merge commit failed: " + (done.stderr or done.stdout).strip()[:160] + ")"]
    return True, []


def merge_conflict_help(conflicted: list[str]) -> str:
    return "\n".join([
        f"MERGE CONFLICT with origin/develop in {', '.join(conflicted) or '?'}; merge aborted, "
        "your branch is untouched (ship never rebases or resets).",
        "To resolve: git merge origin/develop ; edit ; git add <file> ; git commit ; rerun 'agent.py ship'.",
        "Re-read the upstream text first; keep other agents' wording and re-apply only your change."])


def adopt_remote_branch(branch: str, remote_sha: str, issue: int) -> int | None:
    """Reconcile an existing remote ticket branch with HEAD without rewriting anything (#2988).

    Returns None to continue shipping, or an exit code. A remote tip that is an
    ancestor of HEAD is normal; one that descends from HEAD is adopted by
    fast-forward; a true divergence is reported with the non-force recovery.
    """
    if _git_rc("fetch", "-q", "origin", branch).returncode:
        print("cannot fetch this ticket's existing PR branch; preserving worktree")
        return 5
    if _git_rc("merge-base", "--is-ancestor", remote_sha, "HEAD").returncode == 0:
        return None
    if _git_rc("merge-base", "--is-ancestor", "HEAD", remote_sha).returncode == 0:
        ff = _git_rc("merge", "--ff-only", remote_sha)
        if ff.returncode:
            print(f"cannot fast-forward to the pushed ticket branch: {(ff.stderr or ff.stdout).strip()[:200]}")
            return 5
        print(f"adopted remote ticket branch tip {remote_sha[:12]} (fast-forward); continuing")
        return None
    print("remote ticket branch has commits absent from this worktree; refusing overwrite")
    _benign, report = remote_divergence_report(branch, remote_sha, remote_only_commits(remote_sha), issue)
    print("\n".join(report))
    print(f"  non-force recovery: python3 scripts/agent.py recover {issue}  "
          "(merges the remote tip into this branch), then rerun 'agent.py ship'")
    return 5


def cmd_recover(a: argparse.Namespace) -> int:
    """Non-force recovery of a diverged pushed ticket branch: merge the remote tip in (#2988)."""
    task = private_task()
    if task is None or task.get("issue") != a.number:
        print(f"run recover from issue #{a.number}'s private worktree")
        return 2
    branch = task.get("branch")
    if not isinstance(branch, str) or not branch.startswith(f"sc/issue-{a.number}-"):
        print("ticket worktree has no safe issue branch")
        return 2
    if git("status", "--porcelain", "--untracked-files=no").strip():
        print("tracked files are uncommitted: commit them first (stage by name).")
        return 2
    state, remote_sha = remote_branch_tip(branch)
    if state != "ok":
        print("remote ticket branch is absent or unreadable; nothing to recover")
        return 0 if state == "absent" else 5
    if _git_rc("fetch", "-q", "origin", branch).returncode:
        print("cannot fetch the remote ticket branch; preserving worktree")
        return 5
    if _git_rc("merge-base", "--is-ancestor", remote_sha, "HEAD").returncode == 0:
        print("local branch already contains the remote tip; nothing to recover")
        return 0
    if _git_rc("merge-base", "--is-ancestor", "HEAD", remote_sha).returncode == 0:
        merged = _git_rc("merge", "--ff-only", remote_sha)
    else:
        merged = _git_rc("merge", "--no-edit", "-m",
                         f"Merge remote ticket branch {branch} (Refs #{a.number})", remote_sha)
    if merged.returncode:
        _git_rc("merge", "--abort")
        print("recovery merge conflicted and was aborted; resolve by hand "
              f"(git merge {remote_sha[:12]}), never force-push")
        return 4
    print(f"merged remote tip {remote_sha[:12]} into {branch}; rerun 'agent.py ship'")
    return 0


def cmd_adopt(a: argparse.Namespace) -> int:
    return agent_adopt.run(sys.modules[__name__], a)


def own_stash_entries(branch: str | None) -> list[str]:
    """Shared-stash entries this worktree's branch created (#3562).

    Every worktree of the clone shares one ``refs/stash``; another agent's
    ``git stash pop`` can take these. Entries made on a detached HEAD cannot be
    attributed and are not reported.
    """
    if not branch:
        return []
    listing = subprocess.run(["git", "stash", "list"], cwd=ROOT, capture_output=True, text=True)
    if listing.returncode:
        return []
    marker = f"on {branch}:"
    return [line for line in listing.stdout.splitlines() if marker in line.lower()]


def warn_own_stash(branch: str | None) -> None:
    entries = own_stash_entries(branch)
    if entries:
        print(f"WARNING: {len(entries)} shared git stash entr{'y' if len(entries) == 1 else 'ies'} "
              f"from this ticket branch ({entries[0].split(':', 1)[0]}); all worktrees share "
              "refs/stash, so restore them as a commit now and never stash (#3562)")


def exit_on_sigterm() -> None:
    """Turn a SIGTERM into SystemExit so ship's cleanup runs, child groups included.

    Without a handler (nothing leased yet) the default action would kill ship and
    orphan its checks. A repeat TERM is ignored so it cannot cut the cleanup short.
    """
    if (threading.current_thread() is not threading.main_thread()
            or signal.getsignal(signal.SIGTERM) != signal.SIG_DFL):
        return

    def on_term(signum, _frame):
        signal.signal(signum, signal.SIG_IGN)
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, on_term)


def cmd_ship(a: argparse.Namespace) -> int:
    """Run one ship under a host-wide slot (default 3, FIFO, --urgent jumps); --dry-run takes none."""
    exit_on_sigterm()
    if getattr(a, "dry_run", False) or os.environ.get(ship_slots.HELD_ENV):  # nested retry: slot already held
        return _cmd_ship(a)
    try:
        with ship_slots.ship_slot(urgent=ship_slots.urgent_requested(getattr(a, "urgent", False))):
            os.environ[ship_slots.HELD_ENV] = "1"
            try:
                return _cmd_ship(a)
            finally:
                os.environ.pop(ship_slots.HELD_ENV, None)
    except process_budget.BudgetWaitExceeded:
        print(ship_slots.TIMEOUT_MESSAGE)
        return 4


def _cmd_ship(a: argparse.Namespace) -> int:
    if refusal := primary_checkout_refusal():
        print(refusal)
        return 2
    sync_owner_quietly()
    task = private_task()
    if task is not None and git("branch", "--show-current").strip() != task.get("branch"):
        print("refusing to ship: switch to this ticket's private branch/worktree")
        return 2
    warn_own_stash(task.get("branch") if task else None)
    followup_pr = None
    if queued_receipt(task) is not None:
        if not queued_followup(task):
            return resume_queued_shipment(task)
        followup_pr = queued_receipt(task)["pr"]
    elif task is not None and task.get("pending_pr"):
        try:
            git("fetch", "-q", "origin", "develop")
        except SystemExit as exc:
            print(str(exc))
            return 7
        result = resume_pending_shipment(task)
        if result is not None:
            if result == 0:
                release_after_merge(task)
            return result
    ship_telemetry.mark("commit")
    result = commit_private_slice(a)
    if result:
        return result
    task = private_task()
    if git("status", "--porcelain", "--untracked-files=no").strip():
        print("tracked files are uncommitted: commit them first (stage by name).")
        return 2
    checked_base = ""  # origin/develop at the moment our checks last passed
    checks_run: list[str] = []
    unverified_checks: list[str] = []
    baseline_red: set[str] = set()  # proven at the exact base; recorded, nonblocking (#3449)
    for attempt in range(1, 6):
        ship_telemetry.mark("recover")
        try:
            git("fetch", "-q", "origin", "develop")
        except SystemExit as exc:
            print(str(exc))
            if task is not None and task.get("pending_push"):
                return 5  # Unknown outcome; leave the original receipt intact.
            if task is not None and task.get("pending_handover"):
                return 7  # Confirmed push, handover still pending.
            return 6
        remote_before = git("rev-parse", "origin/develop").strip()
        if task is not None and task.get("pending_pr") and followup_pr is None:
            result = resume_pending_shipment(task)
            if result is not None:
                if result == 0:
                    release_after_merge(task)
                return result
        if task is not None and not recover_uncertain_push(task):
            print("push outcome remains uncertain; worktree preserved")
            return 5
        if task is not None and not recover_pending_handover(task):
            print("previous pushed slice has an unrecorded handover; retry later")
            return 7
        ship_telemetry.mark("lease_wait")
        if task is not None:
            # Fast feedback when an issue was closed while the agent worked.
            try:
                state = gh(f"repos/{ISSUE_REPO}/issues/{task['issue']}")
            except td.DigestError as exc:
                print(f"ticket freshness check failed: {exc}; refusing unreviewed push")
                return 3
            if not isinstance(state, dict) or state.get("state") != "open":
                print(f"issue #{task['issue']} is no longer open; review latest state before shipping")
                return 3
            diff = branch_diff()
            if not wait_for_ship_leases(task, diff) or not ensure_live_task_claim(task, diff):
                print("worktree preserved; review current claims before shipping")
                return 3
        ship_telemetry.mark("branch_prep")
        branch = task.get("branch") if task else None
        if not task or not isinstance(branch, str) or not branch.startswith(f"sc/issue-{task['issue']}-"):
            print("ticket branch missing; refusing direct develop publication")
            return 2
        remote_branch = subprocess.run(["git", "ls-remote", "--exit-code", "origin",
                                        f"refs/heads/{branch}"], cwd=ROOT,
                                       capture_output=True, text=True)
        if remote_branch.returncode not in (0, 2):
            print("cannot inspect ticket branch; preserving worktree")
            return 5
        remote_branch_sha = remote_branch.stdout.split()[0] if remote_branch.stdout.split() else ""
        if remote_branch.returncode == 0:
            outcome = adopt_remote_branch(branch, remote_branch_sha, task["issue"])
            if outcome is not None:
                return outcome
        # A contested push may have left our own *unpublished* version commit.
        # Remove ONLY that verified generated commit; a commit already on the
        # remote ticket branch is published and is never dropped.
        published_head = bool(remote_branch_sha) and git("rev-parse", "HEAD").strip() == remote_branch_sha
        if task is not None and not published_head:
            try:
                changelog.recover(ROOT, remote_before)
                ship_patch.recover_private_patch(ROOT, remote_before)
            except (ship_patch.PatchAllocationError, changelog.ChangelogError) as exc:
                print(f"GENERATED METADATA RECOVERY REFUSED: {exc}")
                return 6
        before = git("rev-parse", "HEAD").strip()
        # Queue-only: a missing or stopped coordinator is never authority to
        # allocate a version. Published legacy metadata needs an explicit handoff.
        if ship_patch.is_generated_head(ROOT) and before != remote_before:
            if _git_rc("merge-base", "--is-ancestor", before, remote_before).returncode:
                print("legacy allocated head preserved; explicit coordinator handoff required (#3910)")
                return 7
        guard_base = git("merge-base", remote_before, before).strip()
        if not re.fullmatch(r"[0-9a-f]{40}", guard_base):
            print("cannot establish source ancestry; preserving worktree")
            return 6
        if metadata_history_refused(remote_before, before, branch, remote_branch_sha):
            return 6
        if guard_base != remote_before:
            print("  source-only submission: coordinator will merge current develop")
        changed = [f for f in git("diff", "--name-only", "origin/develop...HEAD").split() if f]
        if not changed:
            print("nothing to ship: HEAD equals origin/develop")
            return 0
        ship_telemetry.mark("lease_claim")
        if task is not None and not ensure_task_scope(task, changed):
            return 3
        if task is not None and not (wait_for_ship_leases(task, changed)
                                     and begin_ship_lease(task, changed)):
            print("files in this diff are leased by another shipment; worktree preserved, rerun ship shortly")
            try:
                held = agent_leases.ship_conflicts(
                    changed, active_claims(parse_events(recent_comments()), utcnow()),
                    agent_id(), task["issue"], lease_paths, now=utcnow())
            except (OSError, subprocess.SubprocessError, SystemExit):
                held = []
            for line in held[:3]:
                print(f"  wait for: {line}")
            return 3
        # Source work must not edit release metadata; the final allocator owns it.
        # Legacy generated tail commits were recovered above; refuse anything
        # else rather than silently resolving or discarding an owner's edit.
        if "CHANGELOG.md" in changed:
            print("RELEASE METADATA REFUSED: regenerate the journal outside ticket PRs.")
            return 6
        if "src/version.py" in changed:
            print("RELEASE METADATA REFUSED: final PATCH is allocated by the coordinator, not source edits.")
            if followup_pr is not None:
                print("  your branch still carries the coordinator's unlanded PATCH. Do not force-push. "
                      f"Remove the {QUEUE_LABEL} label from PR #{followup_pr} so it is not re-allocated, "
                      "wait until develop reaches that version, then git fetch origin develop && "
                      "git merge origin/develop (keep develop's src/version.py) and agent.py ship. "
                      "Never restore that file in a separate commit: the coordinator refuses it for good.")
            return 6
        ship_telemetry.mark("guards")
        if closing_text_refused():
            return 2
        rebased = git("rev-parse", "HEAD").strip() != before
        # Mandatory even with --skip-checks: a concurrent agent must never
        # regress, skip or silently overwrite a canonical version increment.
        # Inspect *every* unpublished commit after rebasing, not only HEAD.
        version_guard = subprocess.run(
            [sys.executable, "scripts/ci/check_version_history.py",
             "--before", guard_base,
             "--after", git("rev-parse", "HEAD").strip()],
            cwd=ROOT, capture_output=True, text=True,
        )
        if version_guard.returncode:
            log = private_log_path("version-guard", version_guard.stdout + version_guard.stderr)
            print("VERSION INTEGRITY FAILED; not opening or merging the ticket PR.")
            print(summarize_output(version_guard.stdout, version_guard.stderr,
                                   version_guard.returncode, label="version-guard",
                                   log_path=log))
            return abandon_generated(remote_before, 6)
        recheck = True
        if checked_base:  # a contended push: re-test only if the newcomers touched our files
            incoming = set(git("diff", "--name-only", checked_base, "origin/develop").split())
            incoming.discard("CHANGELOG.md")  # generated journal cannot affect code checks
            recheck = bool(incoming & (set(changed) | SHARED))
            if not recheck:
                print(f"  {len(incoming)} incoming file(s) do not touch yours; reusing the earlier checks")
        marked = conflict_markers.scan(changed, ROOT)  # always on: no permit, not skippable
        if marked:
            print("CONFLICT MARKERS; refusing to ship. Resolve the merge in: " + conflict_markers.describe(marked))
            return abandon_generated(remote_before, 1)
        if not a.skip_checks and recheck:
            ship_telemetry.mark("select_tests")
            tests = {_repo_rel(p): p.read_text(errors="replace")
                     for p in (ROOT / "tests").glob("test_*.py")}
            near, note = ship_impact.extra_tests(changed, tests_for(changed, tests))
            if note:
                print(f"  {note}")
            selected = tests_for(changed, tests)
            selected += [t for t in near if t not in selected]
            own = tuple(sorted(set(changed) & tests.keys()))
            local = ship_local_tests()
            _ship_own_tests.clear()
            _ship_own_tests.update(own)
            guards, central = central_split(selected, local=local, own=own)
            if not local:
                owed = (ship_impact.defer_unverified(central, changed, issue=(task or {}).get("issue"))
                        if central else None)
                if central:
                    if not owed:
                        print("Cannot record central test debt; retry ship before publishing the PR."
                              + (f" (reason: {ship_impact.LAST_DEFER_ERROR})" if getattr(ship_impact, "LAST_DEFER_ERROR", "") else ""))
                        return abandon_generated(remote_before, 1)
                    where = f"ledger id {owed}"
                    print(f"  tests: {len(central)} file(s) left to central certification ({where}); "
                          "not run here (SC_SHIP_LOCAL_TESTS=1 to run)")
                    unverified_checks.append(f"pytest ({len(central)} files) (UNVERIFIED; central certification"
                                             + (f", ledger id {owed})" if owed else ")"))
                near, selected = list(guards), list(guards)
            proven, to_run, reuse_note = ship_impact.reuse(selected)
            if reuse_note:
                print(f"  {reuse_note}")
            if proven and not to_run:
                print(f"  pytest (0 files): {len(proven)} proven unchanged test file(s) reused")
            ship_telemetry.mark("check_results")
            debt, ratcheted, report = debt_ratchets(guard_base)
            if debt == "red":
                print(summarize_output(report, "", 1, label="debt ratchets",
                                       log_path=private_log_path("debt-ratchets", report)))
                print("DEBT RATCHETS RED (new at this head; the hosted job would hold the PR); refusing shipment")
                return abandon_generated(remote_before, 1)
            if debt == "unverified":
                unverified_checks.append("debt ratchets")
                print(f"  debt ratchets: UNVERIFIED ({report}); the hosted job still enforces them")
            elif debt == "ok":
                checks_run.append("debt ratchets")
                print("  debt ratchets: ok")
            elif debt == "baseline":
                unverified_checks.append("debt ratchets (red: baseline only)")
                print("  debt ratchets: no new hit; some are already red on develop")
            for label, cmd in plan_checks(changed, tests, near, skip=[*proven, *central, *(ratcheted - set(own))]):
                started = time.time()
                res, unavailable = run_headless_check(cmd, _MYPY_SECONDS if label == "mypy" else 0)
                if res is None and label == "mypy":
                    unverified_checks.append(mypy_owed_note(cmd))
                    print(f"  MYPY NOT RUN: {unavailable}. {mypy_owed_note(cmd)}")
                    continue
                if res is None:
                    owed = (ship_impact.defer_unverified([t for t in cmd if _TEST_FILE.match(t)], changed,
                                                         issue=(task or {}).get("issue"))
                            if label.startswith("pytest") else None)
                    note = f"; deferred to batch_certify (ledger id {owed})" if owed else ""
                    # Still UNVERIFIED: a deferral is owed work for the batch certifier, never a pass.
                    unverified_checks.append(f"{label} (UNVERIFIED{note})" if note else label)
                    print(f"  {label}: UNVERIFIED ({unavailable}){note}")
                    continue
                print(f"  {label}: {'ok' if res.returncode == 0 else 'FAIL'} "
                      f"({time.time() - started:.1f}s)")
                if res.returncode == 0 and label.startswith("pytest"):
                    # Zero exit alone does not prove skipped or xfailed cases.
                    selected_files = [t for t in cmd if _TEST_FILE.match(t)]
                    remembered = ship_impact.record_passes(ship_impact.positive_files(res, selected_files))
                    if remembered:
                        print(f"  reuse: remembered {remembered} passing test file(s)")
                if res.returncode:
                    ids = failing_ids(res.stdout)
                    if label.startswith("pytest") and any(i.split("::")[0] in own for i in ids):
                        print("Author-edited test failed; refusing shipment")
                        return abandon_generated(remote_before, 1)
                    verdicts = (attribute_failures(ids, res.stdout)
                                if ids and label.startswith("pytest") else
                                {i: {"verdict": "new", "reason": "failed (not attributable to a base test)"}
                                 for i in ids or ["?"]})
                    if blocking_red(label, res, verdicts):
                        return abandon_generated(remote_before, 1)
                    orphan = unquarantined(ids)
                    if orphan:
                        print(f"  NOT yours, but UNOWNED: {len(orphan)} test(s) fail identically at "
                              f"the exact base: {', '.join(orphan)[:300]}")
                        print("  Integrating unrelated work; record baseline red for triage. "
                              "No deployment or acceptance qualification is implied.")
                    else:
                        print(f"  NOT yours: {len(ids)} quarantined test(s) fail identically "
                              f"at the exact base; integrating: {', '.join(ids)[:300]}")
                    unverified_checks.append(label + " (red: baseline only)")
                    baseline_red.update(f"{i} [{v['reason']}]" for i, v in verdicts.items())
                else:
                    checks_run.append(label)
            checked_base = git("rev-parse", "origin/develop").strip()
        elif a.skip_checks:
            print("  checks skipped by request; this push is UNVERIFIED")
            guard_tests = {_repo_rel(p): p.read_text(errors="replace")
                           for p in (ROOT / "tests").glob("test_*.py")}
            skipped_doc_guards = doc_guard_steps(changed, guard_tests)
            if skipped_doc_guards:
                unverified_checks.extend(label for label, _cmd in skipped_doc_guards)
                print("  documentation contract checks also skipped; CI owns follow-up")
        ship_telemetry.mark("handoff")
        if a.dry_run:
            print(f"dry run ok: {len(changed)} files, rebased={rebased}")
            return 0
        receipt = {"queued": True, "sha": git("rev-parse", "HEAD").strip(),
                   "remote_sha": remote_branch_sha, "files": changed,
                   "verification": shipment_verification(a.skip_checks, checks_run, unverified_checks, baseline_red),
                   "next": a.next}
        if followup_pr is not None:
            receipt["pr"] = followup_pr
            if note := (queued_receipt(task) or {}).get("finish"):
                receipt["finish"] = dict(note, next=a.next or note.get("next") or "")
        if not queue_journal(task, receipt):
            return 7
        return resume_queued_shipment(task)
    return 7


def close_issue(number: int) -> None:
    """Close through REST and verify the response; gh issue close may hit GraphQL 403."""
    result = gh("-X", "PATCH", f"repos/{ISSUE_REPO}/issues/{number}", "-f", "state=closed",
                "-f", "state_reason=completed")
    if not isinstance(result, dict) or result.get("state") != "closed":
        raise td.DigestError(f"GitHub did not confirm closing #{number}")


def ticket_commits(number: int, revision: str = "origin/develop") -> list[str]:
    """Commits actually mentioning #N, excluding #N0 and other prefix matches."""
    expression = f"(^|[^0-9])#{number}([^0-9]|$)"
    return git("log", "--extended-regexp", f"--grep={expression}",
               "--format=%H", revision).splitlines()


_LANE_FROM = re.compile(r"\bfrom \S+/sc/issue-(\d+)-")
_LANE_LINE = re.compile(r"^(?:Refs #(\d+)[ \t]*$|Ticket branch: `sc/issue-(\d+)-)", re.M)


def foreign_lane_commits(number: int, rng: str) -> set[str]:
    """Commits in *rng* that another ticket's lane shipped (#3519).

    A shipment merge names its own ticket on a line of its own: the PR body's
    ``Refs #M`` or ``Ticket branch: `sc/issue-M-…```, or GitHub's ``from
    owner/sc/issue-M-…``. Such a merge, and the side commits it brought in, belong
    to M even when their messages also mention #N (shared tracking issues).
    Commits no lane claims are never treated as foreign.
    """
    raw = git("log", "--merges", "--format=%H%x1f%P%x1f%B%x1e", rng, check=False)
    out: set[str] = set()
    for record in raw.split("\x1e"):
        parts = record.strip("\n").split("\x1f")
        if len(parts) != 3:
            continue
        sha, parents, body = parts
        subject = body.split("\n", 1)[0]
        lanes = {int(m) for m in _LANE_FROM.findall(subject)}
        lanes |= {int(a or b) for a, b in _LANE_LINE.findall(body)}
        parents = parents.split()
        if not lanes or number in lanes or len(parents) != 2:
            continue
        out.add(sha)
        out.update(git("rev-list", f"{parents[0]}..{parents[1]}", check=False).split())
    return out


def closing_commits(number: int, rng: str) -> set[str]:
    """Commits in *rng* whose message closes #N (Closes/Fixes/Resolves): always the ticket's own."""
    expression = f"(close[sd]?|fix(e[sd])?|resolve[sd]?):? *#{number}([^0-9]|$)"
    raw = git("log", "-i", "--extended-regexp", f"--grep={expression}",
              "--format=%H%x1f%B%x1e", rng, check=False)
    pattern = re.compile(expression, re.IGNORECASE | re.MULTILINE)
    records = (r.strip().partition("\x1f") for r in raw.split("\x1e"))
    return {sha for sha, _, body in records if agent_dispatch.closing_matches(pattern, body)}


def closing_text_refused(extra: dict[str, str] | None = None, commits: bool = True) -> bool:
    """Refuse text GitHub would act on to close a ticket, before it is published (#9357)."""
    texts = dict(extra or {})
    if commits:
        raw = git("log", "--format=%h%x1f%B%x1e", "origin/develop..HEAD", check=False)
        for record in raw.split("\x1e"):
            sha, found, body = record.strip().partition("\x1f")
            if found:
                texts[f"commit {sha}"] = body
    hits = agent_dispatch.closing_text_hits(texts)
    if hits:
        print("CLOSING KEYWORD; refusing to ship. GitHub closes the ticket even in a negated sentence.\n  "
              + "\n  ".join(hits[:8])
              + "\n  Write 'Refs #N' (finish/reconcile own closure); reword an unpublished commit first.")
    return bool(hits)


def latest_ticket_commits(numbers: list[int], revision: str) -> dict[int, str]:
    """Resolve a review batch with one history walk, retaining Git's log order.

    Match full issue numbers in commit subjects and bodies; the same boundary
    rule as ticket_commits excludes prefix collisions. Missing refs stay absent.
    This is a read-only snapshot, never a substitute for the closure recheck.
    """
    wanted = {str(n): n for n in numbers if type(n) is int and n > 0}
    if not wanted:
        return {}
    expression = "#(" + "|".join(sorted(wanted)) + ")([^0-9]|$)"
    raw = git("log", "--extended-regexp", f"--grep={expression}",
              "--format=%H%x00%B", "-z", revision)
    fields = raw.split("\0")
    if fields[-1] != "" or (len(fields) - 1) % 2:
        raise td.DigestError("invalid batched ticket history")
    latest: dict[int, str] = {}
    for sha, message in zip(fields[0:-1:2], fields[1:-1:2]):
        if not _SHA40.fullmatch(sha):
            raise td.DigestError("invalid commit in batched ticket history")
        for match in re.finditer(r"#([0-9]+)", message):
            number = wanted.get(match[1])
            if number is not None:
                latest.setdefault(number, sha)
        if len(latest) == len(wanted):
            break
    return latest


def cmd_done(a: argparse.Namespace) -> int:
    """Legacy evidence-only handover; finish is the sole closure authority."""
    if a.close:
        print("legacy done cannot close tickets: use 'agent.py finish --close' "
              "from the ticket's private worktree, with acceptance evidence")
        return 2
    if not a.why.strip() or not a.checklist.strip():
        print("legacy done requires a concrete --why and --checklist")
        return 2
    git("fetch", "-q", "origin", "develop")
    head = git("rev-parse", "HEAD").strip()
    if subprocess.run(["git", "merge-base", "--is-ancestor", head, "origin/develop"],
                      cwd=ROOT, capture_output=True).returncode:
        print("HEAD is not on origin/develop yet: run `agent.py ship` first.")
        return 2
    refs = ticket_commits(a.number)
    if not refs:
        print(f"No published develop commit references #{a.number}; cannot report completion.")
        return 2
    sha = refs[0][:12]
    files = sorted({f for f in git("show", "--format=", "--name-only",
                                   *refs[:8]).split() if f})
    body = (f"Implementation: {sha}. Why: {a.why.strip()}. "
            f"Files: {', '.join(files[:12]) or 'see commits'}. "
            f"Checklist: {a.checklist.strip()}. "
            f"Verification: {a.verification.strip() or 'not run (unverified)'}.")
    posted = gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{a.number}/comments",
                "-f", f"body={body}")
    if not isinstance(posted, dict) or not isinstance(posted.get("id"), int):
        raise td.DigestError(f"GitHub did not confirm legacy handover on #{a.number}")
    # A shared-worktree reporter must not silently revoke a successor's
    # temporary lease. Only release this agent's own live claim, if any.
    live = active_claims(parse_events(issue_comments(a.number)), utcnow())
    if any(c["issue"] == a.number and c["agent"] == agent_id() for c in live):
        release(a.number, f"evidence recorded in comment {posted['id']}.")
        print(f"evidence recorded and own claim released on #{a.number}")
    else:
        print(f"evidence recorded on #{a.number}; no live claim by this agent to release")
    return 0



def cmd_finish(a: argparse.Namespace) -> int:
    """Durable, retry-safe ticket handover; closure only with explicit evidence."""
    sync_owner_quietly()
    task = private_task()
    # 'finish' is an ownership-sensitive lifecycle operation. Standalone
    # historical evidence is still supported via the explicit 'done' command.
    if task is None:
        print("finish requires an agent.py start worktree; use 'done N' for manual reporting")
        return 2
    if git("branch", "--show-current").strip() != task.get("branch"):
        print("finish requires the ticket's private branch/worktree")
        return 2
    number = task["issue"]
    if a.number is not None and a.number != number:
        print(f"worktree belongs to issue #{number}; refusing finish on #{a.number}")
        return 2
    if not a.done.strip() or not a.next.strip():
        print("--done and --next must record actual outcome and remaining work")
        return 2
    defer = getattr(a, "defer_close", False)
    if defer and (not a.checklist.strip() or not a.tests.strip()
                  or a.next.strip().lower() not in {"none", "complete", "no remaining work"}):
        print("deferred closure requires --checklist, --tests, and --next none")
        return 2
    if defer:
        try:
            closure_evidence.selectors(a.tests)
        except closure_evidence.EvidenceError as exc:
            print(f"invalid required tests: {exc}")
            return 2
    if a.close and (not a.verification.strip()
                    or "unverified" in a.verification.lower()
                    or "not run" in a.verification.lower()
                    or not a.checklist.strip()
                    or a.next.strip().lower() not in {"none", "complete", "no remaining work"}):
        print("closure requires --verification, --checklist, and --next none")
        return 2
    satisfied = (getattr(a, "satisfied_by", "") or "").strip()
    if satisfied and not (_SHA40.fullmatch(satisfied) and (defer or a.close)):
        print("--satisfied-by takes a full 40-character develop SHA with --defer-close or --close")
        return 2
    if git("status", "--porcelain", "--untracked-files=no").strip():
        print("uncommitted tracked work; ship before finishing")
        return 2
    git("fetch", "-q", "origin", "develop")
    # A lost push acknowledgement may also have lost its follow-up fetch.
    # Resolve that exact SHA before completion; never release an unrecorded
    # delivery or treat the remote's new HEAD as sufficient evidence.
    if queued_receipt(task) is not None:
        result = resume_queued_shipment(task)
        if result:
            record_waiting_finish(task, a)
            return result
        task = private_task()
        if task is None:
            return 7
    if not recover_uncertain_push(task):
        print("finish blocked by uncertain push; rerun 'agent.py ship'")
        return 5
    if task.get("pending_pr"):
        receipt = task["pending_pr"]
        if pending_pr_freshness(task) == "stale":
            print("pending PR allocation is stale; refreshing before finish")
            retry = build_parser().parse_args(["ship", "--next", receipt.get("next") or ""])
            if str(receipt.get("verification", "")).startswith("not run"):
                retry.skip_checks = True
            result = cmd_ship(retry)
            if result:
                return result
            task = private_task()
            if task is None:
                return 7
        elif not recover_pending_pr(task):
            print("finish blocked by pending PR; rerun 'agent.py ship' after PR integration")
            return 7
    # A prior push may have landed before GitHub accepted its delivery
    # evidence. Never release the claim or close the ticket while the
    # durable local receipt is still pending.
    if not recover_pending_handover(task):
        print("finish blocked by unrecorded pushed SHA; run agent.py ship to retry")
        return 7
    head = git("rev-parse", "HEAD").strip()
    remote = git("rev-parse", "origin/develop").strip()
    # ship released this agent's own lease after the merge and recorded that head;
    # re-checking the claim would re-take a lease (or exit 3 because another agent
    # now holds the files) for work that is already on develop.
    lease_released = at_released_head(task, head, remote)
    # Like ship (#3233): only the files really changed can collide, never stale predictions (#3438).
    if not lease_released and not ensure_live_task_claim(task, branch_diff()):
        print("another agent owns this work or the lease could not be renewed")
        return 3
    # Squash/rebase auto-merge: the merged PR for this exact head is proof too.
    head = finish_resolve.integrated_head(ROOT, task["branch"], head, remote)
    if not head:
        print("local HEAD is not on develop and no merged PR carries it; ship before finishing")
        return 2
    refs = ticket_commits(number)
    if satisfied and refs:
        print(f"develop commits already reference #{number}; finish without --satisfied-by")
        return 2
    if satisfied and not _ancestor(satisfied, "origin/develop"):
        print("--satisfied-by commit is not on origin/develop")
        return 2
    if not refs and not satisfied:
        print(f"no develop commit referencing #{number}; cannot finish "
              "(if other work already satisfies it, use --satisfied-by SHA)")
        return 2
    latest = satisfied or refs[0]
    # It is valid for unrelated agents to advance develop, but not for this
    # ticket to change after the owner's worktree snapshot. A successor may
    # have added new work/acceptance evidence. Review those commits before
    # declaring completion or releasing ownership.
    if not satisfied and not _ancestor(latest, head):
        # GitHub repeats the issue reference in its merge message. Accept that
        # integration wrapper only when it merged this exact head and is the
        # sole ticket-referencing commit outside the reviewed worktree.
        # Shared tracking issues (#3519): other tickets' shipments that only say
        # "Refs #N" are not this ticket advancing; their own lane owns them.
        span = f"{head}..{remote}"
        foreign = foreign_lane_commits(number, span) - closing_commits(number, span)
        own = [c for c in ticket_commits(number, span) if c not in foreign]
        wrappers = [c for c in own if git("show", "-s", "--format=%P", c).split()[1:] == [head]]
        if own != wrappers or len(wrappers) > 1:
            latest = next(c for c in own if c not in wrappers) if own != wrappers else latest
            print(f"issue #{number} advanced at {latest[:12]} since this worktree; "
                  "update/review the ticket before finishing")
            return 3
        latest = own[0] if own else next(iter(ticket_commits(number, head)), latest)
    marker = f"<!-- sc-finish v1 issue={number} sha={latest} -->"
    # A partial handover at the same SHA is not final acceptance evidence.
    close_marker = f"<!-- sc-close v1 issue={number} sha={latest} -->"
    deferred = ""
    if defer:
        issue = load_issue(number)
        deferred = (f"<!-- sc-await-tests v1 issue={number} sha={latest} "
                    f"acceptance={acceptance_digest(issue)} -->")
    receipt = close_marker if a.close else deferred or marker
    comments = issue_comments(number)
    if not isinstance(comments, list):
        raise td.DigestError("cannot verify prior handovers; refusing duplicate")
    already_recorded = (deferred_candidate(number, comments) if defer else None)
    if defer:
        # A receipt naming other tests is a correction, not a retry (#8734).
        exists = bool(already_recorded and receipt in already_recorded[2]
                      and f"Required tests: {a.tests.strip()}" in already_recorded[2].splitlines())
    else:
        exists = any(receipt in str(c.get("body") or "") for c in comments)
        # A later partial handover must supersede a live deferred receipt,
        # which quotes the same sc-finish marker at this SHA.
        if not a.close and deferred_candidate(number, comments):
            exists = False
    if not exists:
        body = (f"Progress: {a.done.strip()}\n"
                f"Handover: {a.next.strip()}\n"
                f"Commit: {latest}\n"
                f"Verification: {a.verification.strip() or 'not run (unverified)'}\n"
                f"Checklist: {a.checklist.strip() or 'not supplied'}\n"
                f"{marker}\n{agent_dispatch.handover_marker(agent_id(), getattr(a, 'empty', False))}"
                + (f"\n{close_marker}" if a.close else "") +
                (f"\nRequired tests: {a.tests.strip()}\n{deferred}" if defer else "") +
                (f"\n<!-- sc-satisfied v1 issue={number} sha={latest} -->" if satisfied else ""))
        posted = gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{number}/comments",
                    "-f", f"body={body}")
        if not isinstance(posted, dict) or not isinstance(posted.get("id"), int):
            raise td.DigestError("GitHub did not confirm finish handover")
    if defer:
        # The receipt remains authoritative even if advisory metadata fails.
        try:
            gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{number}/labels",
               "-f", "labels[]=awaiting-verification")
        except td.DigestError as exc:
            print(f"deferred receipt recorded; queue label unavailable: {exc}")
    if a.close:
        close_issue(number)
        print(f"closed #{number} with recorded acceptance evidence at {latest[:12]}")
    if not lease_released:
        release(number, "durable finish handover recorded.")
    # Bounded, best-effort reclamation of this ticket's now-merged duplicate
    # worktrees; it never changes the recorded finish outcome.
    reclaim_issue_worktrees(number)
    print(f"finished #{number} at {latest[:12]}; claim released")
    return 0


_AWAIT_TESTS = re.compile(
    r"(?m)^<!-- sc-await-tests v1 issue=(\d+) sha=([0-9a-f]{40}) "
    r"acceptance=([0-9a-f]{64}) -->$")
_TESTED_NOTICE = re.compile(r"(?m)^<!-- sc-tested v1 issue=\d+ sha=[0-9a-f]{40} -->$")
QUALIFY_WORKFLOW = "qualify-test.yml"
QUALIFY_PROMOTE_JOB = "Promote test or record red"
# Runs only after test was fast-forwarded (promote output promoted=true), so a
# non-skipped conclusion proves a promotion even when baseline-known lanes are red (#3697).
QUALIFY_PROMOTED_JOB = "Mark covered tickets tested"


def acceptance_digest(issue: dict) -> str:
    """Invalidate queued closure when the issue's acceptance text changes."""
    text = str(issue.get("title") or "") + "\n" + str(issue.get("body") or "")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def deferred_candidate(number: int, comments: list[dict]):
    """Only owner-authored, unsuperseded requests qualify for review."""
    for comment in sorted(comments, key=lambda c: c.get("id", 0), reverse=True):
        body = str(comment.get("body") or "")
        if _MARK.search(body) and body.startswith(("Claim:", "Released:")):
            continue
        # The qualification's "Tested:" notice (promote_test.py mark) is CI
        # bookkeeping, not a change to acceptance; only the owner token posts it.
        if (body.startswith("Tested: ") and _TESTED_NOTICE.search(body)
                and comment.get("author_association") == "OWNER"):
            continue
        match = _AWAIT_TESTS.search(body)
        if (match and int(match[1]) == number
                and comment.get("author_association") == "OWNER"
                and re.search(r"(?m)^Required tests: \S", body)):
            return match[2], match[3], body
        # Any later substantive comment may change acceptance or report a bug.
        return None
    return None


def regression_run(sha: str) -> str | None:
    """Read the public full regression gate; focused private runs do not qualify.

    The singleton qualification that promotes ``test`` is checked first: a
    PATCH-class per-push gate can pass with every suite skipped and no JUnit.
    Either way the caller still verifies the named JUnit cases.
    """
    return qualification_run(sha) or _gate_run(sha)


def qualification_run(sha: str) -> str | None:
    """A qualify-test run at ``sha`` that really ran its lanes and promoted ``test``.

    The run may be on ``develop`` or on this commit's candidate ref (#8686).

    A superseded or already-promoted head also ends "success" with its lanes
    skipped, so the run conclusion alone proves nothing: require the promote
    job and every regression suite job to have succeeded, or (baseline-relative
    promotion, #3697) every suite to have finished and the promotion marker job
    to have run while the run itself is red only on baseline-known test ids.
    """
    payload = gh(f"repos/{REPO}/actions/workflows/{QUALIFY_WORKFLOW}/runs"
                 f"?head_sha={sha}&status=completed&per_page=20")
    runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
    for run in sorted((r for r in runs or [] if isinstance(r, dict) and type(r.get("id")) is int),
                      key=lambda r: r["id"], reverse=True):
        if (run.get("head_sha") != sha
                or not closure_evidence.qualification_branch(run.get("head_branch"), sha)
                or run.get("event") not in ("push", "schedule", "workflow_dispatch")
                or run.get("status") != "completed"
                or run.get("conclusion") not in ("success", "failure")):
            continue
        jobs = gh(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100")
        rows = jobs.get("jobs") if isinstance(jobs, dict) else None
        if not isinstance(rows, list) or len(rows) >= 100:
            continue
        advisory_red = any(isinstance(job, dict)
                           and job.get("name") in closure_evidence.STAGING_ADVISORIES
                           and job.get("conclusion") == "failure" for job in rows)
        if (run["conclusion"] == "success" or advisory_red) and results_pass(
                rows, "Regressions / ", promote=True):
            return f"https://github.com/{REPO}/actions/runs/{run['id']}"
        if run["conclusion"] == "failure" and baseline_promoted(rows, "Regressions / "):
            return f"https://github.com/{REPO}/actions/runs/{run['id']}"
    return None


def snapshot_run(sha: str, run_id: int) -> str | None:
    """This qualify-test run, while it is still running, once its suites produced JUnit (#3766).

    The closure job runs inside qualification. Require exact develop or candidate identity,
    no observed acceptance suite still running, and at least one normal suite
    completion. Missing/cancelled suites prove nothing; each required selector
    must still have positive evidence in its declared platform report.
    """
    if type(run_id) is not int or run_id <= 0:
        return None
    run = gh(f"repos/{REPO}/actions/runs/{run_id}")
    if (not isinstance(run, dict) or run.get("id") != run_id or run.get("head_sha") != sha
            or not closure_evidence.qualification_branch(run.get("head_branch"), sha)
            or not str(run.get("path") or "").endswith(f".github/workflows/{QUALIFY_WORKFLOW}")
            or run.get("event") not in ("push", "schedule", "workflow_dispatch")):
        return None
    jobs = gh(f"repos/{REPO}/actions/runs/{run_id}/jobs?per_page=100")
    rows = jobs.get("jobs") if isinstance(jobs, dict) else None
    if not isinstance(rows, list) or len(rows) >= 100:
        return None
    state = {str(j.get("name")): (j.get("status"), j.get("conclusion")) for j in rows if isinstance(j, dict)}
    suites = [f"Regressions / Regression suite ({runner})" for runner in closure_evidence.PLATFORMS.values()]
    # Ticket closure can consume one completed platform or the complete browser
    # aggregate. The evidence reader checks each named selector independently.
    suites.append(closure_evidence.BROWSER_JOB)
    if any(state.get(name, (None, None))[0] not in (None, "completed") for name in suites):
        return None
    if any(state.get(name) in (("completed", "success"), ("completed", "failure")) for name in suites):
        return f"https://github.com/{REPO}/actions/runs/{run_id}"
    return None


def all_green_run(sha: str) -> int | None:
    """Id of the finished, entirely green qualification the plain sweep may review.

    The newest run at *sha* that ran a suite decides (#9313). The sweep then
    reviews it exactly as the workflow's ``--run-id`` form does, so the advisory
    macOS job name alone proves nothing: its receipt and JUnit still must.
    Attempt 1 only, as in the workflow. Any red job refuses the run, which is
    why no new failing test can be left to hold a ticket back.
    """
    payload = gh(f"repos/{REPO}/actions/workflows/{QUALIFY_WORKFLOW}/runs"
                 f"?head_sha={sha}&status=completed&per_page=20")
    runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
    for run in sorted((r for r in runs or [] if isinstance(r, dict) and type(r.get("id")) is int),
                      key=lambda r: r["id"], reverse=True):
        if (run.get("head_sha") != sha
                or not closure_evidence.qualification_branch(run.get("head_branch"), sha)
                or run.get("event") not in ("push", "schedule", "workflow_dispatch")):
            continue
        jobs = gh(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100")
        rows = jobs.get("jobs") if isinstance(jobs, dict) else None
        if not isinstance(rows, list) or len(rows) >= 100:
            return None
        results = {str(j.get("name")): j.get("conclusion") for j in rows if isinstance(j, dict)}
        linux, native, windows = (results.get(f"Regressions / Regression suite ({runner})")
                                  for runner in closure_evidence.PLATFORMS.values())
        advisory = results.get("Regressions / Native macOS advisory (2.7.0)")
        if all(state in (None, "skipped") for state in (linux, native, windows, advisory)):
            continue  # plan-only run: it says nothing about this commit
        macos = advisory if native is None else native if advisory is None else None
        green = (run.get("conclusion") == "success" and run.get("run_attempt") == 1
                 and (linux, macos, windows) == ("success",) * 3
                 and results.get(QUALIFY_PROMOTE_JOB) == "success"
                 and not any(result in ("failure", "cancelled", "timed_out")
                             for name, result in results.items()
                             if name != "Close verified tickets (advisory)"))
        return run["id"] if green else None
    return None


def plain_sweep_run(tip: str, *, pinned: bool) -> tuple[str, int] | None:
    """(sha, run id) for ``--close-tested`` without ``--run-id``; *pinned* keeps *tip*."""
    def candidates():
        yield tip
        if pinned:
            return
        git("fetch", "-q", "origin", "test", check=False)
        yield git("rev-parse", "--verify", "-q", "origin/test", check=False).strip()
        payload = gh(f"repos/{REPO}/actions/workflows/{QUALIFY_WORKFLOW}/runs"
                     "?status=success&per_page=20")
        for row in (payload.get("workflow_runs") if isinstance(payload, dict) else None) or []:
            if isinstance(row, dict):
                yield str(row.get("head_sha") or "")

    seen: set[str] = set()
    for sha in candidates():
        if sha in seen or not _SHA40.fullmatch(sha) or not _ancestor(sha, "origin/develop"):
            continue
        seen.add(sha)
        if run_id := all_green_run(sha):
            return sha, run_id
    return None


def snapshot_attempt_matches(sha: str, run_id: int, attempt: int) -> bool:
    """A run URL survives reruns; recheck the attempt before recording closure."""
    if type(attempt) is not int or attempt <= 0:
        return False
    run = gh(f"repos/{REPO}/actions/runs/{run_id}")
    return (isinstance(run, dict) and run.get("id") == run_id
            and run.get("head_sha") == sha
            and closure_evidence.qualification_branch(run.get("head_branch"), sha)
            and str(run.get("path") or "").endswith(f".github/workflows/{QUALIFY_WORKFLOW}")
            and run.get("event") in ("push", "schedule", "workflow_dispatch")
            and run.get("run_attempt") == attempt)


def _gate_run(sha: str) -> str | None:
    payload = gh(f"repos/{REPO}/actions/workflows/develop-regressions.yml/runs"
                 f"?head_sha={sha}&branch=develop&event=push&per_page=50")
    runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
    if (not isinstance(runs, list) or not runs or len(runs) > 50
            or payload.get("total_count") != len(runs)):
        return None
    if not all(isinstance(run, dict) and run.get("head_sha") == sha
               and run.get("head_branch") == "develop" and run.get("event") == "push"
               and run.get("status") == "completed" and run.get("conclusion") == "success"
               and type(run.get("id")) is int for run in runs):
        return None
    newest = max(run["id"] for run in runs)
    # A PATCH-class push gate ends "success" with every suite skipped and no JUnit
    # (#3551): only a run whose suites really ran and passed is exact-run evidence.
    return f"https://github.com/{REPO}/actions/runs/{newest}" if _suites_ran(newest) else None


def _suites_ran(run_id: int) -> bool:
    jobs = gh(f"repos/{REPO}/actions/runs/{run_id}/jobs?per_page=100")
    rows = jobs.get("jobs") if isinstance(jobs, dict) else None
    return isinstance(rows, list) and len(rows) < 100 and results_pass(rows, "")


def results_pass(rows: list, prefix: str, *, promote: bool = False) -> bool:
    """Every portable regression suite job ran and passed, and nothing failed (#3551).

    *prefix* is the reusable-workflow job prefix ("Regressions / " in qualify-test).
    The optional isolated GTK lane may be skipped (#3313); the advisory closure sweep
    and browser-journeys evidence lane (#3595) never decide it. *promote* also requires
    qualify-test's promotion job.
    """
    results = {str(j.get("name")): j.get("conclusion") for j in rows if isinstance(j, dict)}
    portable = {f"{prefix}Regression suite ({runner})" for runner in closure_evidence.PLATFORMS.values()}
    return ((not promote or results.get(QUALIFY_PROMOTE_JOB) == "success")
            and all(results.get(name) == "success" for name in portable)
            and results.get(f"{prefix}Regression suite (isolated GTK)") in (None, "success", "skipped")
            and not any(result in ("failure", "cancelled", "timed_out")
                        for name, result in results.items()
                        if name not in closure_evidence.STAGING_ADVISORIES))


def baseline_promoted(rows: list, prefix: str) -> bool:
    """A run whose red lanes were all baseline-known and which then promoted test (#3697).

    The promote step already proved "no new failing test id"; here only the shape
    is re-checked: every portable suite finished (success or failure, never
    cancelled, skipped or timed out), promotion and its marker job succeeded, and
    nothing was cancelled. Closure still needs the ticket's own named tests to pass
    in the exact-run JUnit, so a baseline-red test can never close a ticket.
    """
    results = {str(j.get("name")): j.get("conclusion") for j in rows if isinstance(j, dict)}
    portable = [f"{prefix}Regression suite ({runner})" for runner in closure_evidence.PLATFORMS.values()]
    return (results.get(QUALIFY_PROMOTE_JOB) == "success"
            and results.get(QUALIFY_PROMOTED_JOB) == "success"
            and all(results.get(name) in ("success", "failure") for name in portable)
            and not any(result in ("cancelled", "timed_out") for name, result in results.items()
                        if name not in closure_evidence.STAGING_ADVISORIES)
            # A red run with no red job is not a baseline promotion: unexplained, so no evidence.
            and any(result == "failure" for name, result in results.items()
                    if name not in closure_evidence.STAGING_ADVISORIES))


def _closure_ready(number: int, tested: str, *, own_claim: bool = False,
                   latest_refs: dict[int, str] | None = None):
    issue = load_issue(number)
    if issue.get("state", "open").lower() != "open":
        return None
    comments = issue_comments(number)
    candidate = deferred_candidate(number, comments)
    if candidate is None:
        return None
    source, digest, body = candidate
    live = active_claims(parse_events(comments), utcnow())
    if any(c["issue"] == number and (not own_claim or c["agent"] != agent_id()) for c in live):
        return None
    if acceptance_digest(issue) != digest:
        return None
    latest = (latest_refs.get(number) if latest_refs is not None and not own_claim
              else next(iter(ticket_commits(number)), None))
    # A ticket no commit names rests on the evidence commit its owner receipt
    # declares (#8712); any later commit naming the ticket supersedes that.
    if latest is None and f"<!-- sc-satisfied v1 issue={number} sha={source} -->" in body:
        latest = source
    if latest != source:
        return None
    if not _ancestor(source, tested) or not _ancestor(tested, "origin/develop"):
        return None
    return source, body


def _ancestor(older: str, newer: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", older, newer],
                          cwd=ROOT, capture_output=True).returncode == 0


SNAPSHOT_CLOSURE_LIMIT = 100
SNAPSHOT_SCAN_LIMIT = 300


def deferred_queue(*, snapshot: bool = False) -> list[int]:
    """Page the labelled queue before mutation; avoid an invisible 100-ticket ceiling.

    *snapshot* is set by every closing sweep; other reviews read one page.
    """
    numbers: list[int] = []
    endpoint = (f"repos/{ISSUE_REPO}/issues?state=open&labels=awaiting-verification"
                "&per_page=100&sort=updated&direction=asc")
    for page in range(1, (SNAPSHOT_SCAN_LIMIT // 100 if snapshot else 1) + 1):
        rows = gh(endpoint if page == 1 else f"{endpoint}&page={page}")
        if not isinstance(rows, list):
            raise td.DigestError("cannot read deferred closure queue")
        numbers.extend(row["number"] for row in rows if isinstance(row, dict)
                       and "pull_request" not in row and type(row.get("number")) is int)
        if len(rows) < 100:
            break
    else:
        if snapshot:
            print("::warning::deferred closure queue scan reached page budget; further candidates remain")
    # Recover recent receipts whose advisory label write failed.
    recent = {int(m[1]) for c in recent_comments()
              for m in _AWAIT_TESTS.finditer(str(c.get("body") or ""))
              if c.get("author_association") == "OWNER"}
    return list(dict.fromkeys(numbers + sorted(recent)))


def cmd_reconcile(a: argparse.Namespace) -> int:
    """Bounded lazy review; closing requires exact-run JUnit evidence.

    ``--close`` closes one named issue with a human attestation. ``--close-tested``
    closes every finished candidate in the sweep (a deferred-close receipt whose
    source, acceptance and lease still hold) whose named tests passed on every
    platform in the green run; the verification is that JUnit evidence.
    """
    close_tested = getattr(a, "close_tested", False)
    if close_tested and a.close:
        print("use either --close (one attested issue) or --close-tested (sweep), not both")
        return 2
    if a.close and (len(a.numbers) != 1 or not a.verification.strip()
                    or any(word in a.verification.lower() for word in ("unverified", "not run", "pending"))):
        print("reconcile --close requires exactly one issue and actual --verification results")
        return 2
    run_id = getattr(a, "run_id", 0) or 0
    hold_text = str(getattr(a, "hold", "") or "").strip()
    if run_id and not (close_tested and a.tested_sha):
        print("--run-id judges one qualification snapshot: use it with --close-tested --tested-sha")
        return 2
    if hold_text == "all":
        print("closure held: the qualification evidence could not be scoped; no ticket closed")
        return 0
    try:
        held = {int(n) for n in hold_text.replace(" ", "").split(",") if n}
    except ValueError:
        print("--hold takes comma-separated issue numbers or 'all'")
        return 2
    git("fetch", "-q", "origin", "develop")
    tested = a.tested_sha or git("rev-parse", "origin/develop").strip()
    if not _SHA40.fullmatch(tested) or not _ancestor(tested, "origin/develop"):
        print("tested SHA must be a full integrated develop commit")
        return 2
    # The plain sweep borrows the workflow form's reader, receipt and rechecks
    # whenever a finished all-green qualification exists (#9313).
    plain = (plain_sweep_run(tested, pinned=bool(a.tested_sha))
             if close_tested and not run_id else None)
    if plain:
        tested, run_id = plain

    def evidence_run() -> str | None:
        return snapshot_run(tested, run_id) if run_id else regression_run(tested)
    numbers = list(dict.fromkeys(a.numbers))
    if not numbers:
        numbers = deferred_queue(snapshot=close_tested)
    if not numbers:
        print("No deferred closure requests found; specify issue numbers for older unlabelled receipts.")
        return 0
    # A lightweight PATCH gate may be green with no JUnit. Prefer the
    # fully qualified test tip for automated closure, not the newest
    # identity-only success on a busy develop.
    run = (snapshot_run(tested, run_id) if run_id else
           qualification_run(tested) if close_tested and not a.tested_sha else regression_run(tested))
    if not run and not a.tested_sha and not plain:
        # A busy trunk advances faster than CI. A green ancestor is valid
        # for closure only if it includes the latest implementation of that
        # ticket. Never use this as a deployment verdict for a newer head.
        # test only ever names a fully qualified develop commit: try it first.
        git("fetch", "-q", "origin", "test", check=False)
        promoted = git("rev-parse", "--verify", "-q", "origin/test", check=False).strip()
        if (_SHA40.fullmatch(promoted) and _ancestor(promoted, "origin/develop")
                and (url := qualification_run(promoted))):
            tested, run = promoted, url
    if not run and not a.tested_sha and not plain:
        payload = gh(f"repos/{REPO}/actions/workflows/develop-regressions.yml/runs"
                     "?branch=develop&event=push&status=success&per_page=10")
        recent = payload.get("workflow_runs") if isinstance(payload, dict) else None
        for row in recent or []:
            sha = row.get("head_sha") if isinstance(row, dict) else None
            if not isinstance(sha, str) or not _SHA40.fullmatch(sha):
                continue
            if _ancestor(sha, "origin/develop") and (url := regression_run(sha)):
                tested, run = sha, url
                break
    reports = None
    report_error = None
    closed: list[int] = []
    # Qualification already paid for the expensive evidence. Do not spend its
    # entire closure allowance on held/stale/claimed candidates at the queue head.
    # Keep an independent hard scan bound and retain the normal interactive limit.
    snapshot_sweep = bool(run_id and close_tested and run)
    # Every closing sweep scans the whole queue; the limit counts closures, not rows.
    sweep = bool(close_tested and run)
    limit = max(1, min(a.limit, SNAPSHOT_CLOSURE_LIMIT if snapshot_sweep else 30))
    batch = numbers[:SNAPSHOT_SCAN_LIMIT if sweep else limit]
    latest_refs = None
    eligible = [number for number in batch if number not in held]
    if run and not a.close and len(eligible) > 1:
        snapshot = git("rev-parse", "origin/develop").strip()
        latest_refs = latest_ticket_commits(eligible, snapshot)
    scanned = 0
    for number in batch:
        if sweep and len(closed) >= limit:
            break
        scanned += 1
        if number in held:
            print(f"#{number}: HOLD — a new failing test in this run touches this ticket's changes")
            continue
        ready = (_closure_ready(number, tested, latest_refs=latest_refs)
                 if run else None)
        if not ready:
            if not run:
                print(f"#{number}: WAIT — no exact-SHA green CI for review")
            else:
                print(f"#{number}: REVIEW — stale receipt, changed acceptance, "
                      "new source, or active claim; inspect before explicit "
                      f"agent.py start {number}")
            continue
        source, body = ready
        print(f"#{number}: REVIEW required tests at {tested[:12]} ({run})")
        required = next(line.removeprefix("Required tests: ") for line in body.splitlines()
                        if line.startswith("Required tests: "))
        print(f"Required tests: {required}")
        evidence = ""
        if a.close or close_tested or getattr(a, "check_tests", False):
            try:
                if report_error:
                    raise closure_evidence.EvidenceError(report_error)
                if reports is None:
                    try:
                        reader = (closure_evidence.fetch_snapshot_reports if snapshot_sweep
                                  else closure_evidence.fetch_reports)
                        reports = reader(REPO, tested, int(run.rsplit("/", 1)[-1]))
                        if plain and (lost := sorted(set(closure_evidence.PLATFORMS) - set(reports))):
                            reports = None
                            raise closure_evidence.EvidenceError(
                                "run is not provably all-green: no passing evidence for " + ", ".join(lost))
                    except closure_evidence.EvidenceError as exc:
                        report_error = str(exc)
                        raise
                closure_evidence.add_browser_report(reports, REPO, tested, int(run.rsplit("/", 1)[-1]), required)
                evidence = closure_evidence.check(reports, required)
            except closure_evidence.EvidenceError as exc:
                print(f"#{number}: WAIT — {exc}")
                continue
            print(f"#{number}: JUnit verified — {evidence}")
        if not (a.close or close_tested):
            continue
        acceptance_marker = ""
        if snapshot_sweep:
            request = _AWAIT_TESTS.search(body)
            if request is None or int(request[1]) != number or request[2] != source:
                print(f"#{number}: WAIT — missing matching deferred acceptance identity")
                continue
            try:
                receipt = selective_receipt.make(repository=REPO, issue=number, source=source, snapshot=tested,
                                                 acceptance=request[3], run_id=run_id,
                                                 attempt=getattr(reports, "attempt", None),
                                                 required=required, reports=reports)
                acceptance_marker = "\n" + selective_receipt.marker(receipt)
            except closure_evidence.EvidenceError as exc:
                print(f"#{number}: WAIT — cannot record acceptance evidence: {exc}")
                continue
        verification = (a.verification.strip() if a.close else
                        f"Finished ticket; required tests passed in the "
                        f"{'qualification snapshot' if run_id else 'green run'}'s exact-SHA JUnit: {evidence}")
        # Reuse the normal claim protocol before changing an issue. No source
        # files are owned or modified during reconciliation.
        if cmd_claim(argparse.Namespace(number=number, files=",", ttl=30)):
            if a.close:
                return 3
            print(f"#{number}: SKIP — could not claim for closure")
            continue
        try:
            git("fetch", "-q", "origin", "develop")
            if (_closure_ready(number, tested, own_claim=True) != ready or evidence_run() != run
                    or (snapshot_sweep and not snapshot_attempt_matches(tested, run_id, receipt["attempt"]))):
                print(f"#{number}: closure evidence changed; retry review")
                if a.close:
                    return 3
                continue
            marker = f"<!-- sc-close v1 issue={number} sha={source} -->"
            posted = gh("-X", "POST", f"repos/{ISSUE_REPO}/issues/{number}/comments", "-f",
                        f"body=Deferred acceptance reviewed at {tested}.\n"
                        f"Verification: {verification}\n"
                        f"JUnit: {evidence}\nCI: {run}\n{marker}{acceptance_marker}")
            if not isinstance(posted, dict) or type(posted.get("id")) is not int:
                raise td.DigestError("GitHub did not confirm closure evidence")
            close_issue(number)
            closed.append(number)
            print(f"closed #{number} with reviewed exact-SHA test evidence")
        finally:
            release(number, "deferred closure review complete.")
        if a.close:
            return 0
    if close_tested:
        if sweep:
            print(f"qualification closure: scanned {scanned}/{len(numbers)} candidates; "
                  f"closed {len(closed)}/{limit} (scan cap {SNAPSHOT_SCAN_LIMIT})")
        print(f"closed {len(closed)} finished and tested ticket(s)"
              + (": " + " ".join(f"#{n}" for n in closed) if closed else ""))
        return 0
    return 3 if a.close else 0


def _worktree_issue(path: Path) -> int | None:
    """Issue number encoded in a worktree directory name, if any."""
    match = re.search(r"issue-(\d+)-", path.name)
    return int(match.group(1)) if match else None


def prune_merged_worktrees(remote: str, *, here: Path, live: set[int],
                           only_issue: int | None = None,
                           dry_run: bool = False) -> tuple[list[str], int]:
    """Remove agent.py's own clean, merged, unleased ticket worktrees.

    Shared by ``agent.py prune`` and the post-finish reclaim so both obey one
    rule: only ``smoothcast-issue-<n>-*`` worktrees outside the checkout and
    Kilo's own pool, whose HEAD is an ancestor of *remote* and whose tree is
    clean, are removed; unmerged, dirty, currently leased, the caller's own and
    Kilo/Claude/manual worktrees are always preserved. ``only_issue`` bounds the
    sweep to one ticket so a finish never touches unrelated work. Returns the
    removed paths and the preserved count.
    """
    root = ROOT.resolve()
    kilo_pool = (Path.home() / ".local" / "share" / "kilo").resolve()
    removed: list[str] = []
    kept = 0
    for block in git("worktree", "list", "--porcelain").split("\n\n"):
        line = next((entry for entry in block.splitlines() if entry.startswith("worktree ")), "")
        if not line:
            continue
        path = Path(line.split(" ", 1)[1])
        try:
            resolved = path.resolve()
        except OSError:
            kept += 1
            continue
        if (resolved in {root, here} or root in resolved.parents
                or kilo_pool in resolved.parents or not (path / ".git").exists()):
            kept += 1
            continue
        issue = _worktree_issue(path)
        if issue is None:  # never touch Kilo/Claude/manual worktrees, only agent.py's own
            kept += 1
            continue
        if only_issue is not None and issue != only_issue:
            kept += 1
            continue
        if issue in live:
            kept += 1
            continue
        head = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        if not head or subprocess.run(["git", "merge-base", "--is-ancestor", head, remote],
                                      cwd=ROOT, capture_output=True).returncode:
            kept += 1
            continue
        dirty = subprocess.run(["git", "-C", str(path), "status", "--porcelain"],
                               capture_output=True, text=True).stdout.strip()
        if dirty:
            kept += 1
            continue
        branch = subprocess.run(["git", "-C", str(path), "branch", "--show-current"],
                                capture_output=True, text=True).stdout.strip()
        # Proven test daemons still running out of the tree are stopped first;
        # any other user of it keeps the worktree (#3640).
        reaped = worktree_reaper.reap_under(path, dry_run=dry_run)
        for note in reaped.lines(dry_run=dry_run):
            print(f"  {note}")
        if reaped.blocking:
            kept += 1
            continue
        if not dry_run:
            if subprocess.run(["git", "worktree", "remove", str(path)], cwd=ROOT,
                              capture_output=True, text=True).returncode:
                kept += 1
                continue
            if branch.startswith(f"sc/issue-{issue}-"):
                # The exact branch HEAD was proven reachable from origin/develop
                # above; remove only this now-worktree-less local ticket ref.
                subprocess.run(["git", "branch", "-D", "--", branch], cwd=ROOT,
                               capture_output=True, text=True)
        removed.append(str(path))
    return removed, kept


def owner_checkout() -> Path | None:
    """The main (owner) worktree: the first entry of ``git worktree list``."""
    out = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=ROOT,
                         capture_output=True, text=True).stdout
    first = out.split("\n\n", 1)[0]
    for line in first.splitlines():
        if line.startswith("worktree "):
            return Path(line[len("worktree "):])
    return None


def sync_owner_checkout(owner: Path, remote_ref: str = "origin/develop") -> str:
    """Fast-forward the owner's clean ``develop`` to *remote_ref* (#2342).

    Never creates a merge commit, never touches a dirty tree or another branch,
    and never rewrites local-only commits: those are reported, not moved.
    Returns a one-line outcome for the handover.
    """
    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(owner), *args], capture_output=True, text=True)

    if run("branch", "--show-current").stdout.strip() != "develop":
        return "owner checkout not on develop; left alone"
    if run("status", "--porcelain").stdout.strip():
        return "owner checkout has local changes; left alone"
    if run("merge-base", "--is-ancestor", "HEAD", remote_ref).returncode:
        ahead = run("rev-list", "--count", f"{remote_ref}..HEAD").stdout.strip() or "?"
        return f"owner develop has {ahead} local-only commit(s); not fast-forwarded"
    if run("rev-parse", "HEAD").stdout == run("rev-parse", remote_ref).stdout:
        return "owner develop already current"
    done = run("merge", "--ff-only", remote_ref)
    return "owner develop fast-forwarded" if not done.returncode else "owner develop fast-forward failed; left alone"


def sync_owner_quietly(*, verbose: bool = False) -> str:
    """Best-effort ``sync_owner_checkout`` of the owner's develop (#2961).

    Uses the already fetched ``origin/develop`` (callers fetch first) and keeps
    every guard of ``sync_owner_checkout``. Never raises and never changes a
    lifecycle result. Set ``SMOOTHCAST_NO_OWNER_SYNC=1`` to disable.
    """
    if os.environ.get("SMOOTHCAST_NO_OWNER_SYNC"):
        return "owner sync disabled"
    try:
        owner = owner_checkout()
        if owner is None:
            return "no owner checkout found"
        note = sync_owner_checkout(owner)
    except (OSError, subprocess.SubprocessError, SystemExit) as exc:
        return f"owner checkout sync skipped ({type(exc).__name__})"
    if verbose or note == "owner develop fast-forwarded":
        print(f"note: {note}")
    return note


def cmd_sync(_a: argparse.Namespace) -> int:
    """Fetch origin/develop and fast-forward the owner's clean develop."""
    git("fetch", "-q", "origin", "develop")
    print(sync_owner_quietly(verbose=True))
    return 0


TIDY_PROTECTED = ("develop", "main", "release/", "backup", "owner-wip")


def cmd_tidy(a: argparse.Namespace) -> int:
    """Dry-run by default: unset origin/develop upstreams and drop merged ticket branches.

    Touches only local ``sc/issue-*`` branches. A branch is deleted only when its
    tip is an ancestor of ``origin/develop`` and it is checked out in no worktree.
    """
    apply = bool(getattr(a, "apply", False))
    git("fetch", "-q", "origin", "develop", check=False)
    remote = "origin/develop"
    if subprocess.run(["git", "rev-parse", "--verify", "-q", remote], cwd=ROOT,
                      capture_output=True).returncode:
        print("origin/develop is unavailable; nothing to tidy")
        return 2
    checked_out = set()
    for block in git("worktree", "list", "--porcelain").split("\n\n"):
        for line in block.splitlines():
            if line.startswith("branch refs/heads/"):
                checked_out.add(line.split("refs/heads/", 1)[1])
    rows = git("for-each-ref", "--format=%(refname:short)\t%(objectname)\t%(upstream:short)",
               "refs/heads/sc/issue-*").splitlines()
    unset: list[str] = []
    delete: list[str] = []
    for row in rows:
        name, tip, upstream = (row.split("\t") + ["", ""])[:3]
        if not name.startswith("sc/issue-") or name.startswith(TIDY_PROTECTED):
            continue
        merged = subprocess.run(["git", "merge-base", "--is-ancestor", tip, remote],
                                cwd=ROOT, capture_output=True).returncode == 0
        if merged and name not in checked_out:
            delete.append(name)
        elif upstream == remote:
            unset.append(name)
    verb = ("", "") if apply else ("would ", "")
    for name in delete:
        if apply:
            subprocess.run(["git", "branch", "-D", "--", name], cwd=ROOT, capture_output=True, text=True)
        print(f"{verb[0]}delete merged branch {name}")
    for name in unset:
        if apply:
            subprocess.run(["git", "branch", "--unset-upstream", name], cwd=ROOT,
                           capture_output=True, text=True)
        print(f"{verb[0]}unset upstream {remote} on {name}")
    print(f"tidy {'applied' if apply else 'dry-run'}: {len(delete)} merged branch(es) to delete, "
          f"{len(unset)} upstream(s) to unset" + ("" if apply else "; rerun with --apply"))
    return 0


def reclaim_issue_worktrees(number: int) -> None:
    """Best-effort reclaim of one ticket's merged duplicate worktrees.

    Called after a recorded finish handover and after the lease is released, so
    it must never change the finish result and deliberately makes no GitHub
    call: it is bounded to this finished issue's own worktrees. It stops a
    single ticket from leaving dozens of stale checkouts and ticket branches
    behind (observed: one issue with 47 branches), which inflate every later
    scan, claim check and re-read.
    """
    try:
        remote = git("rev-parse", "origin/develop").strip()
        removed, _ = prune_merged_worktrees(remote, here=Path.cwd().resolve(),
                                            live=set(), only_issue=number)
    except (SystemExit, OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        print(f"note: worktree reclamation skipped ({type(exc).__name__})")
        return
    if removed:
        print(f"reclaimed {len(removed)} merged duplicate worktree(s) for #{number}")
    try:
        owner = owner_checkout()
        if owner is not None and owner.resolve() != ROOT.resolve():
            print(f"note: {sync_owner_checkout(owner)}")
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"note: owner checkout sync skipped ({type(exc).__name__})")


def _fully_applied(remote: str, name: str) -> bool:
    """True when *name* has no patch missing from *remote*.

    Covers both a merged tip and a duplicate branch whose identical changes
    already landed under a different commit id (``cherry`` reports every commit
    as already upstream by patch id). A git failure is treated as "not applied"
    so an unreadable branch is always preserved rather than dropped.
    """
    proc = subprocess.run(["git", "cherry", remote, f"refs/heads/{name}"],
                          cwd=ROOT, capture_output=True, text=True)
    if proc.returncode:
        return False
    return not any(line.startswith("+") for line in proc.stdout.splitlines())


def prune_merged_issue_branches(remote: str, *, dry_run: bool = False) -> list[str]:
    """Delete local ``sc/issue-*`` branches whose work already landed.

    Hygiene guard for the duplicate-branch sprawl: a ticket branch with no
    worktree whose tip is reachable from *remote*, or whose every patch is
    already upstream under a different commit id, is dead weight that inflates
    every later scan, so it is dropped. Only agent.py's own ticket branches are
    considered; a branch checked out anywhere, unmerged with unique patches, or
    not matching that shape is always preserved.
    """
    checked_out = set()
    for block in git("worktree", "list", "--porcelain").split("\n\n"):
        for line in block.splitlines():
            if line.startswith("branch refs/heads/"):
                checked_out.add(line.split("refs/heads/", 1)[1])
    removed: list[str] = []
    listed = git("for-each-ref", "--format=%(refname:short)", "refs/heads/sc/issue-*")
    for name in listed.split():
        if name in checked_out:
            continue
        tip = subprocess.run(["git", "rev-parse", "--verify", f"refs/heads/{name}"],
                             cwd=ROOT, capture_output=True, text=True).stdout.strip()
        if not tip:
            continue
        merged = subprocess.run(["git", "merge-base", "--is-ancestor", tip, remote],
                                cwd=ROOT, capture_output=True).returncode == 0
        if not merged and not _fully_applied(remote, name):
            continue
        if not dry_run:
            subprocess.run(["git", "branch", "-D", "--", name], cwd=ROOT,
                           capture_output=True, text=True)
        removed.append(name)
    return sorted(removed)


STALE_BEAT_GRACE_MIN = 10  # a lease touched this recently may belong to a just-resumed worktree


def _git_at(path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True)


def at_released_head(task: dict, head: str, remote: str) -> bool:
    """True when HEAD is the head ship released the lease at, and it is on develop."""
    recorded = task.get("released_head")
    return bool(recorded and recorded == head and subprocess.run(
        ["git", "merge-base", "--is-ancestor", head, remote], cwd=ROOT, capture_output=True).returncode == 0)


def release_after_merge(task: dict) -> bool:
    """After ship confirmed the PR merged, release THIS agent's own lease (never another's).

    Best effort: a failure leaves the lease to expire/prune and never changes the ship
    result. The released head is recorded so ``finish`` need not re-claim; a later
    ship re-claims through ensure_live_task_claim.
    """
    if any(k in task for k in ("pending_pr", "pending_push", "pending_handover")):
        return False
    try:
        head = git("rev-parse", "HEAD").strip()
        remote = git("rev-parse", "origin/develop").strip()
        if not head or not remote or subprocess.run(
                ["git", "merge-base", "--is-ancestor", head, remote], cwd=ROOT, capture_output=True).returncode:
            return False
        release(task["issue"], f"ticket PR merged at {head[:12]}; lease released by ship.",
                as_agent=agent_id())
    except (td.DigestError, SystemExit, OSError, subprocess.SubprocessError) as exc:
        print(f"note: own lease not released after merge ({exc}); it expires or 'agent.py prune' frees it")
        return False
    newer = dict(task, released_head=head)
    if persist_private_task(newer):
        task["released_head"] = head
    print(f"released own lease on #{task['issue']} after merge")
    return True


def stale_lease_reason(path: Path, claim: dict, remote: str) -> str | None:
    """Why *claim* is a stale lease of worktree *path*, or None when it must be kept.

    Stale only if ALL hold: the claim's agent id is this worktree's own sc-agent-id and
    its issue is the task's; the tree is clean (untracked included); HEAD is an ancestor
    of *remote* and differs from the task's source_head (a fresh worktree equals
    develop); no pending_* receipt; and the lease was not touched in the last
    STALE_BEAT_GRACE_MIN minutes (a resumed worktree rewrites source_head).
    """
    if utcnow() - claim["at"] < timedelta(minutes=STALE_BEAT_GRACE_MIN):
        return None
    try:
        gitdir = Path(_git_at(path, "rev-parse", "--absolute-git-dir").stdout.strip())
        if (gitdir / "sc-agent-id").read_text(encoding="utf-8").strip() != claim["agent"]:
            return None
        task = json.loads((gitdir / "sc-agent-task.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(task, dict) or task.get("issue") != claim["issue"]
            or any(k.startswith("pending_") for k in task)):
        return None
    status, head = _git_at(path, "status", "--porcelain"), _git_at(path, "rev-parse", "HEAD")
    if status.returncode or status.stdout.strip() or head.returncode:
        return None
    sha = head.stdout.strip()
    if not sha or sha == task.get("source_head"):
        return None
    if subprocess.run(["git", "merge-base", "--is-ancestor", sha, remote], cwd=ROOT,
                      capture_output=True).returncode:
        return None
    return f"HEAD {sha[:12]} is merged into develop; clean; nothing pending"


def release_stale_leases(claims: list[dict], remote: str, *, here: Path,
                         dry_run: bool = False) -> list[tuple[int, str, str]]:
    """Release (or with dry_run only report) stale leases held by this machine's own worktrees.

    Only ``release(n, note, as_agent=<that worktree's id>)``: another agent's claim, even
    on the same ticket, is never touched. A GitHub failure skips that lease.
    """
    freed: list[tuple[int, str, str]] = []
    root = ROOT.resolve()
    kilo = (Path.home() / ".local" / "share" / "kilo").resolve()
    for block in git("worktree", "list", "--porcelain").split("\n\n"):
        line = next((e for e in block.splitlines() if e.startswith("worktree ")), "")
        if not line:
            continue
        path = Path(line.split(" ", 1)[1])
        try:
            resolved = path.resolve()
        except OSError:
            continue
        issue = _worktree_issue(path)
        if (issue is None or resolved in {root, here} or root in resolved.parents
                or kilo in resolved.parents or not (path / ".git").exists()):
            continue
        for claim in claims:
            if claim["issue"] != issue or not stale_lease_reason(path, claim, remote):
                continue
            if not dry_run:
                try:
                    release(issue, "stale lease: work merged, worktree clean (released by prune).",
                            as_agent=claim["agent"])
                except (td.DigestError, OSError, subprocess.SubprocessError) as exc:
                    print(f"note: stale lease #{issue} ({claim['agent']}) not released: {exc}")
                    continue
            freed.append((issue, claim["agent"], str(path)))
    return freed


def remote_only_commits(remote_sha: str) -> list[dict]:
    """Commits on the remote ticket branch that HEAD does not contain."""
    out = subprocess.run(["git", "log", "--format=%H%x00%s%x00%b%x01", f"HEAD..{remote_sha}"],
                         cwd=ROOT, capture_output=True, text=True).stdout
    rows = []
    for rec in out.split("\x01"):
        parts = rec.strip("\n").split("\x00")
        if len(parts) == 3 and parts[0]:
            rows.append({"sha": parts[0], "subject": parts[1], "body": parts[2]})
    return rows


def remote_divergence_report(branch: str, remote_sha: str, extra: list[dict],
                             issue: int) -> tuple[bool, list[str]]:
    """Explain a refused overwrite and print the exact safe next step; never push.

    Benign ("rebase race, own branch") only when every remote-only commit is generated
    (PATCH/changelog) or names this ticket. Force-pushing stays a manual, pinned act.
    """
    ref = rf"(?<!\d)#{issue}(?!\d)"
    benign = bool(extra) and all(
        "[sc-auto-patch]" in c["subject"] or "[sc-auto-changelog]" in c["subject"]
        or re.search(ref, c["subject"] + "\n" + c["body"]) for c in extra)
    lines = [f"  remote {branch} is at {remote_sha[:12]} with {len(extra)} commit(s) this worktree lacks:"]
    lines += [f"    {c['sha'][:12]} {c['subject'][:90]}" for c in extra[:8]]
    lines.append("  inspect first: "
                 f"git log --oneline HEAD..origin/{branch}  and  git diff HEAD...origin/{branch}")
    if benign:
        lines.append("  rebase race, own branch: only this ticket's generated version/source commits.")
        lines.append("  safe next step: rebuild your commits on the latest develop "
                     "(git fetch origin develop && git rebase origin/develop), confirm the diff, "
                     "then publish with a pinned lease, never a bare --force:")
        lines.append(f"    git push --force-with-lease=refs/heads/{branch}:{remote_sha} "
                     f"origin HEAD:refs/heads/{branch}")
        lines.append("  then rerun 'agent.py ship' (ship never force-pushes over unknown commits itself).")
    else:
        lines.append("  these commits are not provably this ticket's own generated/source work: "
                     "do not overwrite them.")
        lines.append(f"  ask the owner or the other agent; if they are yours, rebase onto them "
                     f"(git rebase origin/{branch}) instead of replacing the branch.")
    return benign, lines


def cmd_tmp_clean(a: argparse.Namespace) -> int:
    """List (dry run) or remove (--apply) idle repo-owned scratch in the temp dir; see ci/tmp_clean."""
    return tmp_clean.main(a)


def cmd_prune(a: argparse.Namespace) -> int:
    """Remove agent.py worktrees already merged into develop that hold no local work.

    Only ``smoothcast-issue-<n>-*`` worktrees outside the checkout and Kilo's own
    pool are considered, whose HEAD is an ancestor of ``origin/develop`` and whose
    working tree is clean; unmerged, dirty, currently leased, or the caller's own
    worktree are always preserved. Kilo/Claude/manual worktrees are never touched.
    """
    git("fetch", "-q", "origin", "develop")
    remote = git("rev-parse", "origin/develop").strip()
    claims = active_claims(parse_events(recent_comments()), utcnow())
    dry = bool(getattr(a, "dry_run", False))
    freed = release_stale_leases(claims, remote, here=Path.cwd().resolve(), dry_run=dry)
    for issue, holder, path in freed:
        print(f"{'would release' if dry else 'released'} stale lease #{issue} ({holder}) of {path}")
    common = Path(git("rev-parse", "--git-common-dir").strip())
    for c in agent_leases.dead_ship_leases(claims, ROOT / common / "sc-ship-pids"):
        if not dry:
            try:
                release(c["issue"], "ship lease owner process is dead (released by prune).", as_agent=c["agent"])
            except (td.DigestError, OSError, subprocess.SubprocessError) as exc:
                print(f"note: dead ship lease #{c['issue']} not released: {exc}")
                continue
        freed.append((c["issue"], c["agent"], "dead ship process"))
    if (local := _local_lease_table()) is not None:
        for issue, holder in local.orphans(local_agent_ids()):
            if not dry:
                local.release(issue, holder)
            print(f"{'would release' if dry else 'released'} orphan host lease #{issue} ({holder}); "
                  "no worktree records it and its creating process is dead")
    gone = {(issue, holder) for issue, holder, _ in freed} if not dry else set()
    live = {c["issue"] for c in claims if (c["issue"], c["agent"]) not in gone}
    removed, kept = prune_merged_worktrees(remote, here=Path.cwd().resolve(),
                                           live=live, dry_run=dry)
    if not dry:
        subprocess.run(["git", "worktree", "prune"], cwd=ROOT, capture_output=True)
    dead = prune_merged_issue_branches(remote, dry_run=dry)
    print(f"{'would prune' if dry else 'pruned'} {len(removed)} merged clean "
          f"worktrees; preserved {kept}")
    for path in removed:
        print(f"  {'would remove' if dry else 'removed'} {path}")
    print(f"{'would drop' if dry else 'dropped'} {len(dead)} merged sc/issue branch(es)")
    for name in dead:
        print(f"  {'would delete' if dry else 'deleted'} branch {name}")
    return 0


class _JoinValues(argparse.Action):
    """Keep every repeated value on one line: a dropped one silently weakens closure (#8686)."""

    def __call__(self, parser, namespace, values, option_string=None):
        joined = f"{getattr(namespace, self.dest, '')} {values}"
        setattr(namespace, self.dest, " ".join(joined.splitlines()).strip())


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("board").set_defaults(fn=cmd_board)
    scope_check = sub.add_parser("scope-check", help="read-only: are these files under a live lease?")
    scope_check.add_argument("files", help="comma-separated paths you plan to edit")
    scope_check.set_defaults(fn=cmd_scope_check)
    fleet = sub.add_parser("fleet", help="preview all forty advisory dispatch lanes and blockers")
    fleet.add_argument("--lane", default="")
    fleet.add_argument("--later", action="store_true")
    fleet.add_argument("--include-skipped", action="store_true")
    fleet.set_defaults(fn=cmd_fleet)
    start = sub.add_parser("start", help="claim ticket, prepare private worktree and scoped context")
    start.add_argument("number", nargs="?", type=int, help="explicit issue or pick highest unclaimed")
    start.add_argument("--files", default="", help="comma-separated anticipated source paths")
    start.add_argument("--new", metavar="TITLE", default="",
                       help="create an issue with this title, then claim it (no auto-pickup of another ticket)")
    start.add_argument("--new-label", default="P1", help="comma-separated labels for --new")
    start.add_argument("--ttl", type=int, default=None, help="lease minutes (default 30/45/60 by scope)")
    start.add_argument("--recover-pending", action="store_true",
                       help="recover an existing local pending delivery only; never start new coding")
    start.add_argument("--fresh", action="store_true",
                       help="fork a new worktree even when an unmerged one can be resumed")
    start.add_argument("--lane", default="", help="limit automatically chosen tickets to a subsystem")
    start.add_argument("--worker-slot", type=int, choices=range(1, WORKER_SLOTS + 1), default=1,
                       help=f"prefer an independent ready ticket for worker 1–{WORKER_SLOTS}")
    start.add_argument("--later", action="store_true")
    start.add_argument("--include-skipped", action="store_true")
    start.add_argument("--limit", type=int, default=1)
    start.set_defaults(fn=cmd_start)
    n = sub.add_parser("next")
    n.add_argument("--limit", type=int, default=5)
    n.add_argument("--lane", default="", help="only tickets touching this path prefix/substring (e.g. src/portal, mesh)")
    n.add_argument("--later", action="store_true", help="also consider the `later` tier")
    n.add_argument("--include-skipped", action="store_true")
    n.add_argument("--explain", action="store_true", help="list every skipped ticket with its reason")
    n.add_argument("--owner-queue", action="store_true", help="list done-but-open, decision and hardware-only tickets")
    n.set_defaults(fn=cmd_next)
    c = sub.add_parser("claim")
    c.add_argument("number", type=int)
    c.add_argument("--files", default="", help="comma-separated files you will edit (default: from the ticket)")
    c.add_argument("--ttl", type=int, default=None, help="lease minutes (30-180; default by scope)")
    c.add_argument("--phase", choices=("work", "exclusive"), default="exclusive",
                   help="work = advisory scope; exclusive = legacy file lock")
    c.set_defaults(fn=cmd_claim)
    scope = sub.add_parser("scope", help="relinquish unused production paths in a private task")
    scope.add_argument("--files", required=True, help="comma-separated subset of current paths")
    scope.add_argument("--ttl", type=int, help="override the private task lease duration in minutes")
    scope.set_defaults(fn=cmd_scope)
    progress = sub.add_parser("progress", help="post durable work evidence and next steps")
    progress.add_argument("number", type=int)
    progress.add_argument("--done", required=True, help="what was actually completed")
    progress.add_argument("--next", required=True, help="specific remaining work; 'none' if complete")
    progress.add_argument("--commit", default="not pushed", help="actual pushed SHA or 'not pushed'")
    progress.add_argument("--verification", default="not run (unverified)")
    progress.add_argument("--files", default="", help="file paths touched")
    progress.add_argument("--release", action="store_true", help="also release the short-lived lease")
    progress.set_defaults(fn=cmd_progress)
    h = sub.add_parser("heartbeat")
    h.add_argument("number", type=int)
    h.set_defaults(fn=cmd_heartbeat)
    r = sub.add_parser("release")
    r.add_argument("number", type=int)
    r.add_argument("--note", default="no work in progress.")
    r.set_defaults(fn=cmd_release)
    s = sub.add_parser("ship")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--urgent", action="store_true", help="take the next free ship slot ahead of queued ships")
    s.add_argument("--message", default="", help="commit tracked edits in a private worktree with this message")
    s.add_argument("--files", default="", help="explicit named paths to stage, including newly created files")
    s.add_argument("--next", default="", help="durable next action after PR integration")
    s.add_argument("--queue", action="store_true", help="deprecated compatibility flag; all shipments use the serial coordinator")
    s.add_argument("--assign-patch", action="store_true",
                   help="deprecated compatibility flag; ticket shipping never allocates PATCH")
    s.add_argument("--skip-checks", action="store_true",
                   help="publish the ticket branch without optional checks (UNVERIFIED)")
    s.set_defaults(fn=cmd_ship)
    rec = sub.add_parser("recover", help="non-force recovery: merge the pushed remote ticket branch into this worktree")
    rec.add_argument("number", type=int)
    rec.set_defaults(fn=cmd_recover)
    adopt = sub.add_parser("adopt", help="take over an idle open ticket PR this host has no worktree for")
    adopt.add_argument("number", type=int, help="issue number")
    adopt.add_argument("--why", required=True, help="recorded on the PR")
    adopt.set_defaults(fn=cmd_adopt)
    d = sub.add_parser("done")
    d.add_argument("number", type=int)
    d.add_argument("--why", required=True)
    d.add_argument("--checklist", required=True)
    d.add_argument("--verification", default="not run (unverified)")
    d.add_argument("--close", action="store_true")
    d.set_defaults(fn=cmd_done)
    finish = sub.add_parser("finish", help="persist progress, release claim, optionally close with evidence")
    finish.add_argument("number", nargs="?", type=int, help="defaults to issue in private worktree")
    finish.add_argument("--done", required=True, help="completed work and acceptance evidence")
    finish.add_argument("--next", required=True, help="precise remaining work; 'none' if complete")
    finish.add_argument("--verification", default="", help="actual checks and outcomes")
    finish.add_argument("--checklist", default="", help="acceptance criteria satisfied")
    closure = finish.add_mutually_exclusive_group()
    closure.add_argument("--close", action="store_true", help="close only with full explicit evidence")
    closure.add_argument("--defer-close", action="store_true",
                         help="all implementation done; queue review after automated tests")
    finish.add_argument("--empty", action="store_true",
                        help="this slice shipped nothing; two distinct agents doing so stops redispatch")
    finish.add_argument("--satisfied-by", default="",
                        help="full develop SHA that satisfied a ticket no commit names")
    finish.add_argument("--tests", default="", action=_JoinValues,
                        help="required regression paths/node IDs for deferred closure; repeats accumulate")
    finish.set_defaults(fn=cmd_finish)
    reconcile = sub.add_parser("reconcile", help="review deferred closure candidates against exact-SHA CI")
    reconcile.add_argument("numbers", nargs="*", type=int, help="explicit issues; default recent queue")
    reconcile.add_argument("--limit", type=int, default=10, help="maximum candidates per review (1-30) or closures per CI snapshot (1-100)")
    reconcile.add_argument("--tested-sha", default="", help="exact tested develop SHA; default current")
    reconcile.add_argument("--check-tests", action="store_true",
                           help="download exact-run JUnit once and check named cases for the sweep")
    reconcile.add_argument("--close", action="store_true", help="close one reviewed candidate after evidence")
    reconcile.add_argument("--verification", default="", help="actual required test results, including skips")
    reconcile.add_argument("--close-tested", action="store_true",
                           help="close every finished candidate whose required tests passed in the green run")
    reconcile.add_argument("--run-id", type=int, default=0,
                           help="CI only: judge --tested-sha by this still-running qualification's own JUnit")
    reconcile.add_argument("--hold", default="",
                           help="CI only: comma-separated tickets a new failing test implicates, or 'all'")
    reconcile.set_defaults(fn=cmd_reconcile)
    sub.add_parser("sync", help="fast-forward the owner's clean develop to origin/develop").set_defaults(fn=cmd_sync)
    tidy = sub.add_parser("tidy", help="unset origin/develop upstreams on ticket branches; drop merged ones")
    tidy.add_argument("--apply", action="store_true", help="make the changes (default is a dry run)")
    tidy.set_defaults(fn=cmd_tidy)
    prune = sub.add_parser("prune", help="remove merged, clean agent worktrees; keep unmerged, dirty or leased ones")
    prune.add_argument("--dry-run", action="store_true",
                       help="report what would be reclaimed without removing anything")
    prune.set_defaults(fn=cmd_prune)
    tmpc = sub.add_parser("tmp-clean", help="list idle sc-e2e-*/sc-base-*/sc-ratchet-base-*/pytest-N scratch in the temp dir; --apply removes")
    tmpc.add_argument("--apply", action="store_true", help="remove the listed dirs (default is a dry run)")
    tmpc.add_argument("--hours", type=float, default=tmp_clean.DEFAULT_MIN_AGE_HOURS,
                      help="only dirs idle longer than this (default 2)")
    tmpc.set_defaults(fn=cmd_tmp_clean)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return ship_telemetry.run(args.cmd, globals(), args.fn, args)
    except td.DigestError as exc:
        print(f"GitHub unavailable: {exc}")
        return 6


if __name__ == "__main__":
    raise SystemExit(main())
