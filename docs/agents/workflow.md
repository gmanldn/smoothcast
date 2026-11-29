# SmoothCast agent workflow — ticket branches and automatic PR integration

**Authority:** [GitHub Issues](../ISSUES.md). `develop` is the only active development
branch and the only integration branch. Agents never check out, commit to, or
push to `develop`; every ticket gets a private worktree on its own
`sc/issue-N-*` branch and a PR targeting `develop`. `main` remains
owner-controlled.

## Start and work

1. Read root `AGENTS.md`, inspect `python3 scripts/agent.py board` and
   `python3 scripts/agent.py next`, then claim with
   `python3 scripts/agent.py start [ISSUE]`. The command creates a ticket
   branch and private worktree from the latest `origin/develop`, writes a
   scoped brief and records the lease. Do not run ticket implementation from
   the owner checkout.
2. Keep the change small, stage **named files** and commit via
   `python3 scripts/agent.py ship --message "fix: concrete outcome (Refs #N)"`.
   **Lazy, risk-weighted CI**: optional checks may be skipped when they delay a
   coherent slice; report those checks as UNVERIFIED. Correctness, safety and
   mandatory integrity checks remain required. A failing check prints a bounded
   summary (exit status, pytest tally, failing node ids, exact error lines,
   omitted-byte count); the full **unredacted** output stays private in
   `<git dir>/sc-agent-logs/`, which you may delete to clear — it is never
   committed, and identical output reuses one file.
3. `ship` pushes only the issue branch, creates or reuses its PR, and requests
   automatic merge into `develop`. It never pushes `develop`. GitHub merges the
   PR when repository merge rules permit; if checks or a conflict prevent
   immediate merge, the PR and worktree remain available for recovery. Rerun
   `ship` after resolving the stated blocker.
4. Once the PR is merged, record the handover with `agent.py finish`. Close an
   issue only with demonstrated acceptance evidence; a merged PR alone is not
   acceptance. Keep real-device checks in #208.

## Versions and changelog

Canonical SemVer lives in [`src/version.py`](../../src/version.py) and changes
only in a dedicated release PR, not in ticket PRs.
Keep `pyproject.toml` aligned with `python3 scripts/ci/sync_pyproject.py`.
Ordinary `ship` never allocates PATCH or regenerates `CHANGELOG.md`.
The legacy flag `--assign-patch` has no effect. A release writer must base
the next PATCH on the latest integrated version and merge one release PR at
a time; stale release candidates must be recalculated rather than conflict
resolved. The version-history guard still runs for every shipment. The SHA,
datetime and codename distinguish builds sharing a version. Generate the
journal on demand with `python3 scripts/ci/changelog.py --revision origin/develop`.

MINOR and MAJOR remain owner-directed. Exact-SHA CI results qualify deployment;
they do not retroactively gate integration. Agents never push to `develop` or
`main`, tag, publish, force-update another branch, or rewrite a colleague's
ticket branch. `ship` may use `--force-with-lease` only on its own ticket branch
when rebasing an open PR onto current `develop`.

## Main — manual owner action only

`main` is release-only. No automatic `develop → main` promotion, tagging or
publishing happens from agent work; the owner promotes and tags manually.
**Never lose work**: keep branches, worktrees and delivery receipts until their
content is merged and accepted.

## Claims, recovery and cleanup

- Structured issue-comment leases arbitrate duplicate tickets and overlapping
  production files. Assignees and `in-flight` labels are advisory.
- On resume, `start` prints a compact `Resume state` built from the newest
  durable comment: lease (free/held) and next action. A recorded SHA that is
  not on `develop` marks prior test evidence STALE — re-read the changed files
  and re-run; never trust green from an older tree.
- Keep the private worktree after failed pushes, PR creation failures, merge
  conflicts, uncertain outcomes or pending handovers. Never discard a delivery
  receipt without checking the remote branch and PR state.
- `python3 scripts/agent.py prune` removes only clean issue worktrees whose
  branch head is already merged into `origin/develop` and whose issue has no
  active claim. It preserves dirty, unmerged, leased, owner, Kilo, Claude and
  manual worktrees.
- The hosted GitHub connector must follow the same branch → PR → merge path.
  Connector code that attempts to update `develop` directly is retired and
  must fail closed.

See [coordination](../COORDINATION.md), [testing](testing.md), and
[sandbox networking](sandbox-network.md) for detailed claim, check and
transport behavior.
