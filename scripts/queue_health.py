"""Integration-queue health for ``agent.py fleet`` and ``board`` (#3356).

A stalled serial coordinator (for example standing down under CPU load) must be
visible within minutes. Read-only, best effort, never raises. Age is measured
from PR creation, which bounds how long a ready PR has waited.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone

from ci import hold_ledger
import queue_explain

LABEL = "sc-integration-ready"
STALL_MINUTES = 15
UNIT = "smoothcast-integration"


@dataclass(frozen=True)
class Health:
    count: int
    oldest_minutes: float | None

    @property
    def stalled(self) -> bool:
        return self.oldest_minutes is not None and self.oldest_minutes > STALL_MINUTES


def summarize(rows: list[dict], now: datetime) -> Health:
    ages, count = [], 0
    for r in rows:
        if not isinstance(r, dict) or "pull_request" not in r:
            continue
        if LABEL not in {label.get("name") for label in r.get("labels") or [] if isinstance(label, dict)}:
            continue
        count += 1
        try:
            made = datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))
            ages.append((now - made).total_seconds() / 60)
        except (KeyError, ValueError):
            continue
    return Health(count, max(ages) if ages else None)


def coordinator_reason() -> str | None:
    """Last log line of the local coordinator unit, if one runs here."""
    try:
        out = subprocess.run(["journalctl", "--user", "-u", UNIT, "-n", "1", "--no-pager", "-o", "cat"],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    text = out.stdout.strip().splitlines()
    if out.returncode or not text:
        return None
    return re.sub(r"^.*?\w+\[\d+\]:\s*", "", text[-1]).strip()[:160] or None


def lines(health: Health, reason: str | None, explained: bool = False) -> list[str]:
    if not health.count:
        out = ["integration queue: empty"]
    else:
        age = f", oldest {int(health.oldest_minutes)} min" if health.oldest_minutes is not None else ""
        out = [f"integration queue: {health.count} ready PR{'s' * (health.count != 1)}{age}"]
    if health.stalled and not explained:  # explained reports judge only unblocked PRs (#10012)
        out.append(f"WARNING: oldest queued PR has waited over {STALL_MINUTES} min; "
                   "the coordinator may be stalled (CPU load or crashed)")
    if reason:
        out.append(f"  coordinator: {reason}")
    return out


UNEXPLAINED = "queued; coordinator outcome not established"
CONFLICTS_NAME = "sc-integration-conflicts.json"  # integration_queue's own memo (#3544)
DUPLICATES_NAME = "sc-integration-duplicates.json"


# The installed coordinator keeps its memos in its own clone, not in whichever checkout runs the
# report; reading the caller's clone showed every held PR as "outcome not established" (#8387).
SERVICE_STATE_DIR = Path.home() / ".local/share/smoothcast-integration/repo/.git"


def _memo_path():
    service = SERVICE_STATE_DIR / CONFLICTS_NAME
    if service.exists():
        return service
    try:
        out = subprocess.run(["git", "rev-parse", "--git-common-dir"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    common = out.stdout.strip()
    return Path(common).resolve() / CONFLICTS_NAME if out.returncode == 0 and common else None


def _format_conflicts(now: datetime, memo: object,
                      current_conflicts: dict[int, str] | None = None) -> list[str]:
    if not isinstance(memo, dict):
        return []
    rows = []
    for number, entry in memo.items():
        if not isinstance(entry, dict) or not str(number).isdigit():
            continue
        since = entry.get("since")
        when = (datetime.fromtimestamp(since, timezone.utc) if isinstance(since, (int, float))
                and not isinstance(since, bool) else None)
        rows.append((when or now, int(number), entry))
    out = []
    for when, number, entry in sorted(rows, key=lambda r: r[0]):
        if current_conflicts is not None and current_conflicts.get(number) != entry.get("head"):
            continue
        mins = int((now - when).total_seconds() // 60)
        paths = ", ".join((entry.get("paths") or sorted(entry.get("blobs") or {}))[:3])
        head = str(entry.get("head", ""))[:12]
        out.append(f"  waiting on owner rebase: #{number} since {when:%H:%M}Z ({mins // 60}h {mins % 60:02d}m) "
                   f"at {head}: {paths}")
    return out


def conflict_lines(now: datetime, path: Path | None = None) -> list[str]:
    """Read the local coordinator conflict memo without claiming its entries are current."""
    path = path or _memo_path()
    try:
        memo = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        memo = {}
    return _format_conflicts(now, memo)


def report(fetch, now: datetime | None = None, *, explain: bool = False) -> list[str]:
    """``fetch(path)`` returns decoded GitHub JSON (agent.py's ``gh``).

    ``explain`` spends a few more reads per unexplained PR to say whose turn it is (#10012);
    fleet and board keep the cheap report, the standalone command explains.
    """
    try:
        rows = fetch(f"repos/gmanldn/smoothcast/issues?labels={LABEL}&state=open&per_page=100")
        if not isinstance(rows, list):
            raise ValueError("unexpected response")
        now = now or datetime.now(timezone.utc)
        health = summarize(rows, now)
        explainer = queue_explain.Explainer(fetch, now.timestamp()) if explain else None
        recovery, conflicts, blocked = _recovery_snapshot(fetch, now, explainer=explainer)
        explained = bool(explainer and explainer.turns)
        turns = queue_explain.summary(explainer.turns, explainer.waits, STALL_MINUTES) if explained else []
        if explainer and explainer.skipped:
            turns.append(f"  {explainer.skipped} more queued PRs were not explained (read budget)")
        return (lines(health, coordinator_reason() if health.count else None, explained)
                + turns + conflicts + recovery + blocked + latency_lines(fetch, now))
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break fleet/board
        return [f"integration queue: unavailable ({type(exc).__name__})"]


def _duplicate_receipts(path: Path | None) -> dict:
    if path is None:
        return {}
    try:
        if path.stat().st_size > 1_000_000:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and len(data) <= 1000 else {}


def _duplicate_matches(entry, branch, head, base, row, labels):
    """An observation is not closure authority; require both live snapshot identities."""
    return (isinstance(entry, dict) and entry.get("branch") == branch
            and entry.get("head") == head and isinstance(base, str)
            and re.fullmatch(r"[0-9a-f]{40}", base) is not None
            and entry.get("base") == base and type(entry.get("observed")) is int
            and entry["observed"] >= 0 and row.get("draft") is False
            and "auto_merge" in row and row["auto_merge"] is None and LABEL in labels)


def _recovery_snapshot(fetch, now: datetime, path: Path | None = None, *, max_pages: int = 10,
                       explainer=None) -> tuple[list[str], list[str], list[str]]:
    """One bounded open-PR read for both the inventory and exact-head conflict lines."""
    try:
        path = path or _memo_path()
        try:
            memo = json.loads(path.read_text(encoding="utf-8")) if path else {}
        except (OSError, ValueError):
            memo = {}
        if not isinstance(memo, dict):
            memo = {}
        holds = hold_ledger.load(path.with_name(hold_ledger.HOLDS_NAME) if path else None)
        duplicates = _duplicate_receipts(path.with_name(DUPLICATES_NAME) if path else None)
        found = []
        current_conflicts = {}
        for page in range(1, max_pages + 1):
            rows = fetch(f"repos/gmanldn/smoothcast/pulls?state=open&base=develop&per_page=100&page={page}")
            if not isinstance(rows, list):
                return ["PR recovery inventory: unavailable"], [], []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                head, base = row.get("head"), row.get("base")
                if not isinstance(head, dict) or not isinstance(base, dict):
                    continue
                source = head.get("repo")
                if not isinstance(source, dict):
                    continue
                repository = source.get("full_name")
                branch = head.get("ref")
                sha = head.get("sha")
                n = row.get("number")
                if (not isinstance(repository, str) or repository.casefold() != "gmanldn/smoothcast"
                        or base.get("ref") != "develop" or type(n) is not int or n <= 0
                        or not isinstance(branch, str)
                        or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)):
                    continue
                raw_labels = row.get("labels")
                if not isinstance(raw_labels, list):
                    continue
                labels = {label["name"] for label in raw_labels if isinstance(label, dict)
                          and isinstance(label.get("name"), str)}
                valid_branch = re.fullmatch(r"sc/issue-[1-9][0-9]*-[a-zA-Z0-9._-]+", branch)
                if not valid_branch and LABEL not in labels:
                    continue  # unrelated open PRs are not coordinator work
                entry = memo.get(str(n))
                hold = holds.get(str(n))
                if not valid_branch:
                    reason = ("invalid ticket branch; requeue same source SHA on "
                              "sc/issue-<number>-<slug>")
                elif row.get("draft") is True:
                    reason = "draft; review blocker before admission"
                elif isinstance(entry, dict) and entry.get("head") == sha:
                    reason = "exact-head conflict; owner recovery required"
                    if LABEL in labels:
                        current_conflicts[n] = sha
                elif _duplicate_matches(duplicates.get(str(n)), branch, sha, base.get("sha"), row, labels):
                    reason = "exact-head/base duplicate proven; closure reconciliation pending"
                elif isinstance(entry, dict) and LABEL in labels:
                    reason = "queued; head changed since last block; coordinator will retry"
                elif isinstance(hold, dict) and hold.get("head") == sha and LABEL in labels:
                    reason = "queued; " + hold_ledger.describe(hold, now.timestamp())
                elif LABEL in labels:
                    reason = UNEXPLAINED
                else:
                    reason = "not queued; review handoff (missing sc-integration-ready)"
                try:
                    made = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
                    age = max(0, int((now - made).total_seconds() // 60))
                except (KeyError, ValueError, TypeError):
                    age = None
                if explainer is not None and reason == UNEXPLAINED:
                    reason = explainer(n, sha) or reason
                explained = explainer is not None and n in explainer.turns
                if (age is not None and not explained and (not valid_branch
                        or reason.startswith(("not queued;", "exact-head conflict;", "queued;",
                                              "exact-head/base duplicate proven;")))):
                    # PR creation age is a triage signal, not the age of this exact head.
                    if age >= 30:
                        reason = "ESCALATE: " + reason
                    elif age >= 10:
                        reason = "INVESTIGATE: " + reason
                found.append((age, n, sha, reason))
            if len(rows) < 100:
                break
        else:
            return ["PR recovery inventory: incomplete (pagination bound)"], [], []
        out = [f"PR recovery inventory: {len(found)} open ticket PRs (oldest first)"]
        for age, n, sha, reason in sorted(found, key=lambda item: (-(item[0] if item[0] is not None else -1), item[1])):
            age_text = f"{age} min" if age is not None else "age unknown"
            out.append(f"  #{n} {sha[:12]} {age_text}: {reason}")
        owner = sorted(n for _age, n, sha, _reason in found
                       if hold_ledger.awaits_owner(holds.get(str(n))) and holds[str(n)].get("head") == sha)
        if owner:  # last, so the per-PR rows keep their positions (#10026)
            out.append("  needs the owner: " + " ".join(f"#{n}" for n in owner)
                       + " (python3 scripts/approve_visual.py <number>)")
        return out, _format_conflicts(now, memo, current_conflicts), blocked_age_lines(found)
    except Exception as exc:  # diagnostics must not interrupt dispatch
        return [f"PR recovery inventory: unavailable ({type(exc).__name__})"], [], []


def blocked_age_lines(found: list[tuple]) -> list[str]:
    """Open-PR wait since creation, grouped by blocking reason (not merge latency)."""
    groups: dict[str, list[int]] = {}
    for age, _n, _sha, reason in found:
        if age is not None:
            groups.setdefault(re.sub(r"^[A-Z]+: | \(this head for \d+ min\)$", "", reason), []).append(age)
    if not groups:
        return []
    out = ["blocked age by reason (open PRs, since creation):"]
    for reason, ages in sorted(groups.items(), key=lambda kv: (-max(kv[1]), kv[0])):
        out.append(f"  {len(ages)} x {reason}: max {max(ages)} min")
    return out


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Nearest-rank percentile of a non-empty ascending list."""
    rank = max(1, -(-len(sorted_values) * pct // 100))
    return sorted_values[int(rank) - 1]


def latency_lines(fetch, now: datetime, *, window: int = 100) -> list[str]:
    """p50/p95/max create-to-merge latency of the last ``window`` closed develop PRs (one REST page).

    Qualification age is a different clock and is deliberately not mixed in.
    """
    try:
        rows = fetch(f"repos/gmanldn/smoothcast/pulls?state=closed&base=develop"
                     f"&sort=updated&direction=desc&per_page={min(window, 100)}")
        if not isinstance(rows, list):
            return ["integration latency: unavailable"]
        mins = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("merged_at"):
                continue
            labels = row.get("labels")
            if not isinstance(labels, list) or LABEL not in {
                    label.get("name") for label in labels if isinstance(label, dict)}:
                continue
            try:
                made = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
                done = datetime.fromisoformat(str(row["merged_at"]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            mins.append(max(0.0, (done - made).total_seconds() / 60))
        if not mins:
            return ["integration latency: no recent integrated PRs"]
        mins.sort()
        return [f"integration latency (create to merge, last {len(mins)} integrated of {len(rows)} closed PRs): "
                f"p50 {_percentile(mins, 50):.0f} min, p95 {_percentile(mins, 95):.0f} min, "
                f"max {mins[-1]:.0f} min"]
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break fleet/board
        return [f"integration latency: unavailable ({type(exc).__name__})"]


def recovery_lines(fetch, now: datetime, path: Path | None = None, *, max_pages: int = 10) -> list[str]:
    """Bounded, read-only inventory; a local memo is evidence only for its exact head."""
    return _recovery_snapshot(fetch, now, path, max_pages=max_pages)[0]


def _gh_api(path: str) -> object:
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(out.stdout) if out.stdout.strip() else None


def main(fetch=None, out=print, *, explain: bool = True) -> int:
    """Standalone entry: the fleet/board report, plus whose turn each unexplained PR is."""
    out("\n".join(report(fetch or _gh_api, explain=explain)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
