# SmoothCast issue tracker — authoritative development backlog

**Canonical work queue:** [SmoothCast GitHub Issues](https://github.com/gmanldn/smoothcast/issues).
This is the **only live backlog** for improvements, feature requests, bugs and
outstanding verification. Pull requests are code changes, not new backlog items.
There is intentionally **no root `IMPROVEMENTS.md`**.

## Fast agent path — live claims before work

GitHub Issues are authoritative; see the one-screen
[coordinator guide](COORDINATION.md). Agents should **finish**, not just claim
tickets. Use the small-ticket/near-complete lanes first after P0 safety issues.

```sh
python3 scripts/agent.py board           # short lease + hot-file snapshot
python3 scripts/agent.py next            # available, prioritised ticket and handover
python3 scripts/agent.py start N         # claim, private ticket branch/worktree, bounded context
# cd into printed worktree; implement a complete narrow acceptance slice
python3 scripts/agent.py ship --message "fix: actual behaviour" --next "remaining acceptance"
python3 scripts/agent.py finish --done "what landed" --next "remaining acceptance" \
    --verification "actual targeted checks" --checklist "acceptance evidence" --close
```

`ship` pushes only the ticket branch, creates or reuses a PR into `develop`,
and requests automatic merge. Agents never push ticket code directly to
`develop`. `--skip-checks` skips optional local tests, **not** claim or version
integrity checks; record skipped checks as UNVERIFIED and never claim unrun
tests passed.

PATCH and changelog are allocated only by the dedicated serial release lane;
ticket PRs never allocate them and the legacy `--assign-patch` option is
retired. MINOR and MAJOR remain owner-directed. The exact development identity
is also the Git SHA (`smoothcast --build-id`); `main` remains entirely
owner-controlled. A repository ruleset requires PRs for `develop` updates, and
raw ticket-branch pushes bypass lease and version preflight, so use the
coordinator.

`python3 scripts/ticket_digest.py --next --label agent-ready` is only a read-only
fallback: it cannot fully detect concurrent structured comment leases.
The coordinator's current issue labels (`now`, `next`, `later`, `icebox`)
prioritise finite, unblocked work. `needs-human`, `needs-split` and `epic`
are not small-agent pickups.

Measured on 18 November 2026 (113 open issues): all open metadata
(`number,title,labels,assignees,updatedAt,url`) is about 36 KB, with bodies
about 143 KB; `ticket_digest.py --limit 30` is about 2.6 KB and one `--show N`
body about 1.2 KB. These are byte counts, **not** provider-billed tokens; the
digest does not prove a financial saving without an A/B usage measurement.

### Query budget

- Never request `body` (or comment bodies) for a list. Use the digest, then one
  `gh issue view` for the selected issue.
- Use `--json` plus explicit fields/`--jq`; do not dump raw issue JSON into a
  prompt. Summarise the fields the task needs.
- Keep full test logs on disk and summarise failures; preserve exact errors,
  commands, paths and uncertainty.
- If the digest is unavailable, a bounded GitHub search is cheaper than listing
  everything: `gh issue list --search 'is:open "[P0]" in:title' --limit 20`.

## Where work lives

| What | Location / rule |
| --- | --- |
| Unfinished improvements and bugs | [Open issues](https://github.com/gmanldn/smoothcast/issues?q=is%3Aissue+is%3Aopen) |
| All issues, including completed work | [Closed and open issues](https://github.com/gmanldn/smoothcast/issues?q=is%3Aissue) |
| Highest priority | Search the Issues tab for `is:issue is:open in:title "[P0]"` |
| Next priority | Search for `is:issue is:open in:title "[P1]"`, then `[P2]` |
| A specific migrated idea | Search the Issues tab for `SC-058`, substituting its original number |
| Changes awaiting review/merge | [Pull requests](https://github.com/gmanldn/smoothcast/pulls) targeting `develop` |
| Integration branch | `develop` is the only active branch; `main` is owner-only and merged manually |
| Automated validation | [Manual Verify SmoothCast diagnostics](https://github.com/gmanldn/smoothcast/actions/workflows/verify.yml) |
| Current instructions for code agents | Root [AGENTS.md](../AGENTS.md), followed by this document |
| Historic original 50 ideas | [Verbatim snapshot](IMPROVEMENTS_ORIGINAL_50_20261118.md), **not** a current work queue |
| Migration and historical evidence | [18 November 2026 migration reference](ISSUES_MIGRATION_20261118.md) |

**Identifiers are separate:** `SC-058` is a *stable legacy proposal ID*,
not GitHub issue `#58`. For example, `SC-001` is
[issue #8](https://github.com/gmanldn/smoothcast/issues/8).
Always resolve via the issue title or GitHub search; do not assume the
issue number is the legacy number. The migrated range is `SC-001`–`SC-132`.

The stable title format is **`[P0][SC-058] Short action or outcome`** for
migrated work. Future proposals use informative titles, priority and scope;
choose new identifiers only deliberately (never reuse a legacy ID).

## Labels and the safe pick command

Use **`python3 scripts/agent.py next`** to pick lease-aware work and see
bounded prior progress. Confirm the selected issue's live claim/comments and
shipped commits before changing code. `ticket_digest.py --next` is a
read-only metadata fallback: it excludes stale `in-flight`/assignee items,
so it must **not** be used as the final ownership check. See
[coordination](COORDINATION.md) and the **Agent brief** (#511).

### Model lane (advisory)

`agent.py next`/`start` print a `lane:` recommendation (`low`, `standard`,
`high`, `blocked`) from priority, named files, risk vocabulary, lease state and
recorded failures; it selects no model automatically. Escalate to `high` for
updater/trust/concurrency/security/release work, plan-first or multi-module
changes, repeated failures at one acceptance (two by default) or unclear scope;
unknown risk always escalates. `blocked` means a live lease or open dependency —
wait or coordinate. Low cost never justifies skipping claims, tests, security or
release qualification, and no token/cost saving may be claimed before matched
verified-ticket metrics exist (AGENT-EFF-01).

## Priorities, classification and status

- **P0:** correctness, broken playback, data/process safety, serious
  regressions, cross-device ownership or major unsupported receiver protocols.
  Start here when an item can be completed safely.
- **P1:** powerful functional improvements, compatibility edge cases,
  efficiency, AV accuracy, usability or maintainability.
- **P2:** refinements and optional capabilities with lower immediate impact.
- The migrated issues use `bug` for the 51–100 bug-audit group and
  `enhancement` for feature proposals and the recovered ideas.
  **Priority is encoded in the issue title**, because priority labels are
  not a prerequisite for the workflow. Do not infer priority from the
  GitHub issue number or the order issues were created.
- **Open** means software work or tests remain. **Closed (completed)**
  requires automated evidence that the stated criteria are satisfied;
  real-device checks are tracked in #208, not required to close.
  **Closed (not planned/duplicate)** requires a clear reason and
  link to the superseding issue, if any. Never silently delete work.
- `IMPLEMENTED`, `CI PENDING`, `beta` and similar phrases in an old proposal
  are historical status notes, **not proof of final qualification**. For a
  nearly finished item, finish the missing runtime checks instead of
  rewriting functioning code.

## 3.0.0 release triage — 30 November 2026

Owner-approved direction: [strategy #511](https://github.com/gmanldn/smoothcast/issues/511)
and [3.0.0 architecture #1227](https://github.com/gmanldn/smoothcast/issues/1227).
This is policy, not a second live backlog. A dated baseline of 200 open issues
(57 P0, 86 P1, 8 P2, 41 P3, 8 without a priority title) includes coordination
epics and unfinished verification; do not interpret it as 200 new features.

### Scheduling and release scope

Priority in the title describes severity/importance; scheduling labels describe
when work is useful. Use exactly one scheduling label for implementation issues
when triaging: [now](https://github.com/gmanldn/smoothcast/issues?q=is%3Aissue+is%3Aopen+label%3Anow),
[next](https://github.com/gmanldn/smoothcast/issues?q=is%3Aissue+is%3Aopen+label%3Anext),
[later](https://github.com/gmanldn/smoothcast/issues?q=is%3Aissue+is%3Aopen+label%3Alater),
or [icebox](https://github.com/gmanldn/smoothcast/issues?q=is%3Aissue+is%3Aopen+label%3Aicebox).
Preserve all unrelated labels, especially needs-human, needs-split, verification
and live-claim information. Old wave-1/wave-2 labels are historical guidance.
Epics coordinate; never select them as implementation tickets. A now label
does not override a dependency, live lease, or required native/hardware evidence.

- NOW: production mesh integration, current cast/upload/queue defects, release
  qualification, safe updates and essential platform/distribution work.
- NEXT: dependent warm-path and diagnostic improvements, further architectural
  work and polishing as capacity permits; promote only a bounded unblocked slice.
- LATER: optional receivers, new playback effects, broader reach and discretionary
  features. Keep existing supported paths working; safety regressions can bypass.
- ICEBOX: P3 household extensions. Keep history; reactivate explicitly. The
  partition-healing proposal #421 cannot permit competing authoritative room writes.

### Order and resource guidance

| Focus | Suggested share | Principal tickets |
| --- | ---: | --- |
| Mesh integration | 40% | #1228–#1236, #1242–#1246, #1311, #1328 |
| Cast responsiveness and reliability | 25% | #202, #324, #568, #570–#573, #768, #769, #900, #1171 |
| Verification and safety | 15% | #208, #209, #699, #700, #702, #961, #1236, #1246 |
| Rolling updates | 10% | #579–#582, #626, #711, #1245 |
| UI and installation polish | 10% | #350, #635, #708–#710, #265, #529–#538 |

Shares are planning guidance, not measured labour or mutually exclusive ticket
counts. Keep the existing core-playback, Windows distribution/licensing and
release-evidence gates in #511. P0 safety and current regressions override
allocation. Avoid speculative features and duplicate tickets.

Dependency order: authority contract and election (#1228, #1229, #1311);
durable quorum journal, independent supervised coordinator, fenced executor
(#1231–#1233); canonical UI feed and latest-intent execution (#1234, #1242);
worker budgets, physical-link pacing, durable media and safe rolling upgrades
(#1235, #1243–#1245). Control isolation (#1230), baseline measurement (#1236),
model checking (#1246), guest upload/queue fixes and CI can proceed in parallel.
Warm paths and diagnostics (#1247, #1248) follow dependencies. Never activate
competing writers; no quorum means no authoritative shared mutation.

Release targets on the defined healthy LAN baseline: p95 visible pending ACK
under 50 ms, control receipt under 100 ms, committed state rendered on every
healthy subscribed surface under 250 ms. Pending, committed and receiver-confirmed
are distinct. Verify fault recovery, mixed versions, active playback and native
platforms on exact SHAs. The owner alone approves 3.0.0 and main promotion.

### Burn-down and reconciliation

Use the lease-aware coordinator, not raw direct pushes or an old static
strategy table. Pick finite ready work; split larger tickets before claiming
and hand back durable evidence promptly. Prefer finishing an existing ticket
over opening a new one. Reconcile created, completed, reopened, not-planned
and net open counts; separately report actionable now/next, epics, needs-human,
needs-split and verification debt. A PR merged or PATCH incremented is not
a completed ticket. Run SHA-bound verification and review acceptance before
closing; record native/physical gaps separately. No automatic closure merely
from labels or a commit. When triaging, avoid editing active work briefs or
invalidating pending verification receipts without necessity.

## Required issue content

Each improvement issue should contain:

1. **Outcome and scope:** what problem is solved, for which user, source,
   file, receiver or platform. Avoid a vague suggestion with no acceptance test.
2. **Reproduction / existing behaviour:** for bugs, a deterministic reproducer
   and observed vs expected behaviour; for features, relevant constraints and
   existing code that must not be duplicated.
3. **Acceptance checklist:** measurable normal, failure, boundary and
   security paths, including ownership during asynchronous playback.
4. **Verification class:** distinguish portable unit/integration CI,
   isolated GTK/Xvfb smoke, and optional physical receiver or OS testing
   (deferred device checks are tracked in #208).
5. **Provenance and links:** legacy `SC-nnn` when relevant; reference
   tests, dependent issues, PRs, logs, source commits and known limitations.
6. **Work-unit sizing:** use `Normalized units: 1` for one independently
   implementable, reviewable and validatable slice. Split before implementation
   when parts have separate owners, failure domains, rollback boundaries or
   validation environments. Dependencies do not justify bundling; use explicit
   `Depends on:` links. Coordination/epic issues are not implementation units.

New requests go straight to
[New issue](https://github.com/gmanldn/smoothcast/issues/new/choose),
using the provided template. Do not add a parallel Markdown feature list. If a
new request duplicates an issue, update/comment there and preserve any
additional requirements rather than creating competing tasks.

## Agent workflow: claim → implement → validate → close

1. Read `AGENTS.md`, this file and the specific issue **before editing**.
   Search for another owner, branch or open PR. Prefer P0 safety and high-value
   tasks, but don't collide with work someone else has claimed. Start with
   `scripts/agent.py board` and `next`, not a full-backlog download.
2. **Claim a bounded slice** with `scripts/agent.py claim N --files src/x.py`.
   The 90-minute default lease is a structured issue comment; GitHub assignees
   and `in-flight` labels are advisory and may be stale. Exit 3 means another
   live claim won. Use `heartbeat N` only when real work is ongoing. Read
   earlier handover comments and `develop` before restarting unfinished work.
3. Use the **isolated ticket branch worktree** created by `agent.py start`
   (see [workflow](agents/workflow.md)). Never work directly on or push to
   `develop`. Do not force-reset a colleague's checkout; preserve stashes and
   uncommitted user work. Keep commits small and push them through the PR.
4. Implement the **smallest complete change**: production code, callers,
   error handling, cleanup, tests and docs. Avoid feature claims without a real
   protocol adapter. Refuse shortcuts that lose subtitle, track, seek, session
   or network-safety invariants.
5. Validate with headless, focus-safe commands. Patch work uses the fast lane
   (`compileall`, `ruff`, `mypy`); `python3 -m pytest -q tests` is required
   only for MINOR/MAJOR bumps. Ordinary CI must never
   launch the user's actual GTK window or send commands to their TV. GTK tests
   require the **explicit** isolated Xvfb runner
   `python3 scripts/test_gui_isolated.py`. Optional device checks use a
   separately authorised, controlled environment and are tracked in #208.
6. Publish through the ticket PR targeting `develop` and record a durable
   `agent.py progress N --done "..." --next "..."
   --commit SHA --verification "..." --release` comment. Identify actual
   passed/unrun checks, outstanding acceptance criteria, blockers and touched
   files so a successor can continue without duplicating code. Keep the issue
   open for remaining work. PR bodies use `Refs #N` so GitHub does not
   auto-close the issue before acceptance evidence is recorded. If CI later
   goes red, prioritise a fix or safe revert.
7. Comment final evidence and close as **completed** once the specified
   software and CI criteria pass; record device checks in #208. Use a compact, parseable close comment:
   `Implementation: <SHA>`, `Why: <outcome>`, `Files: <paths>`,
   `Checklist: <pass/fail/pending per item>`,
   `Verification: portable=…; isolated GTK=…; device=…`.
   If superseded, close as duplicate/not planned with a link, not by deleting
   history. Reopen regressions rather than reintroducing a second backlog.

## Backlog maintenance and audit

- Sort/filter the live GitHub Issues list by priority and recent updates.
  Check claims and open PRs before planning a new batch.
- Periodically reconcile **issues, source code and CI**: merged code with
  green automated evidence is the completion signal; pending device checks
  belong in #208.
- Every proposal must remain discoverable in a GitHub issue or an explicitly
  linked, closed duplicate. Preserve paid research, original acceptance
  statements and provenance when splitting/merging tasks.
- The former source file is available in Git history, but **must not be
  recreated as a second canonical backlog**.
- For migration verification use the canonical IDs `SC-001` through
  `SC-132`; each must resolve to exactly one *open or completed* primary
  issue. See the [migration reference](ISSUES_MIGRATION_20261118.md) for the
  excluded duplicates and source revision.
- Tests such as `tests/test_backlog_regressions.py` protect playback safety
  and issue-workflow documentation instead of requiring a deleted Markdown
  backlog.

If GitHub Issues is temporarily unavailable, commit a repair or document the
blocker on a branch and reconcile it with the original issue when access
returns. Do not silently start a second permanent issue store.
