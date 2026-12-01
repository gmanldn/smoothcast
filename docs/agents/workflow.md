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
   the owner checkout. For four concurrent CLI workers, give each a different
   `start --worker-slot 1` through `start --worker-slot 4`. Numbered workers
   prefer independent production scopes from the same bounded ready-ticket
   ranking. This is advisory, not a reservation; normal live claims and bounded
   contention fallback still apply. Explicit issue and `--files` override it.
   Automatic `start` already ranks work, so do not repeat `board`/`next` before
   every successful pickup.
2. Keep the change small, stage **named files** and commit via
   `python3 scripts/agent.py ship --message "fix: concrete outcome (Refs #N)"`.
   **Lazy, risk-weighted CI**: optional checks may be skipped when they delay a
   coherent slice; report those checks as UNVERIFIED. Correctness, safety and
   mandatory integrity checks remain required. A reproduced baseline failure is
   recorded as unresolved (including its test ID), not a blocker for unrelated
   integration, even without a quarantine owner. New or unclassified failures
   still block checked shipments. Triage baseline failures independently; never
   count them as passing acceptance or qualify a red build. A failing check prints a bounded
   summary (exit status, pytest tally, failing node ids, exact error lines,
   omitted-byte count); the full **unredacted** output stays private in
   `<git dir>/sc-agent-logs/`, which you may delete to clear — it is never
   committed, and identical output reuses one file.
3. `ship` pushes only the issue branch, creates or reuses its PR, and requests
   automatic merge into `develop`, fenced to the exact reviewed head SHA. It never pushes `develop`. GitHub merges the
   PR when repository merge rules permit; if checks or a conflict prevent
   immediate merge, the PR and worktree remain available for recovery. Rerun
   `ship` after resolving the stated blocker.
4. Once the PR is merged, record the handover with `agent.py finish`. Close an
   issue only with demonstrated acceptance evidence; a merged PR alone is not
   acceptance. Keep real-device checks in #208.

## Lazy test-to-close reconciliation

Keep coding while tests run; do not keep leases merely to poll CI.

- Partial implementation: normal `finish --next "specific remaining work"`.
- Fully implemented and acceptance already tested: `finish --close` with
  actual passing commands/results, checklist and `--next none`.
- Fully implemented, **only automated tests remain**: use
  `finish --defer-close --next none --checklist "criteria and implementation" --tests "tests/test_feature.py::test_case"`
  with `--done` and honest `--verification`. The issue stays open, gains an
  owner-authored SHA-bound receipt and advisory awaiting-verification label;
  the lease is released. Do not queue missing features, hardware acceptance,
  native installer checks or owner decisions as if they only need CI.

At the start/end of an engineering cycle, spend one bounded pass reviewing the
queue instead of repeatedly checking every job:

```sh
python3 scripts/agent.py reconcile --limit 10 --check-tests
python3 scripts/agent.py reconcile 123 --tested-sha FULL_TESTED_SHA
# Review the checklist; --close also verifies every named JUnit case.
python3 scripts/agent.py reconcile 123 --tested-sha FULL_TESTED_SHA --close \
  --verification "tests/test_feature.py::test_case passed; relevant JUnit reviewed"
```

The default sweep checks current develop or a recent verified ancestor.
Reconciliation checks the exact run's Linux, macOS and Windows JUnit files once
per sweep with `--check-tests` (mandatory with `--close`). Required selectors
are whitespace-separated pytest paths/node IDs; quote parameterised IDs if
needed. All three platforms are required by default; prefix a selector with
`linux:`, `macos:` or `windows:` only when acceptance explicitly permits that
platform restriction. Missing, skipped, ambiguous or failed cases prevent
closure. The reviewer still confirms the full acceptance checklist; the
command never infers feature completeness from CI alone. It requires a
successful public exact-SHA run containing the latest ticket commit. It rechecks under a short
lease before writing closure evidence. An edited issue, subsequent substantive
comment, newer ticket commit or another active claim invalidates the receipt.
If the label is missing, recent receipts or explicit issue numbers still work.
If a receipt is stale, review and issue a fresh one. If posting closure evidence
succeeds but closing fails, review the posted evidence and retry closure
manually rather than treating the issue as completed. Do not auto-close from
commit messages or use a private runner result as a public deployment verdict.


## Versions and changelog

Canonical SemVer lives in `src/version.py`. Every ticket PR advances exactly
one PATCH relative to current develop; private work-in-progress commits do
not allocate public versions. Source work never edits release metadata.
`ship` rebases, runs optional checks, then appends one version-only commit
with subject `chore(version): advance shipment PATCH [sc-auto-patch]`.
The exact file is generated by
`scripts/ci/ship_patch.py:shipment_source(old, source_SHA)`, where old is
the current base version file and source_SHA is the full SHA of the
immediately preceding source commit. Hosted agents must do the same on
their private branch. The generated BUILD_ALLOCATION marker binds the
increment to that exact source. Concurrent same-PATCH candidates conflict
rather than merge silently. Recover only a provably generated unmerged
tail, rebase and reallocate; never resolve by selecting an old version.
Every integrated slice gets a fresh PATCH, even for the same issue.
The old batched writer is manual recovery only. Never regenerate the tracked
changelog in a ticket PR; generate the journal on demand with
`python3 scripts/ci/changelog.py --revision origin/develop`.

### Required integration identity

The PR identity check requires current develop ancestry, exact source-bound
PATCH and non-regressing committer timestamp. The owner must enable
**Fresh develop and release identity** as a strict required status check,
require up-to-date branches and remove ordinary bypass; exact-head merging
alone cannot prevent legacy clients from integrating unversioned changes.
Full SHA is immutable identity. Actual UTC commit times can tie within the same
second; strictly increasing versions distinguish such builds. Consecutive
PATCH releases always change the mnemonic; the vocabulary is finite.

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
