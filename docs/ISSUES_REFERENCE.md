# ISSUES.md archive — dated 3.0.0 triage policy and the full agent workflow

**Not a backlog.** The only live backlog is
[GitHub Issues](https://github.com/gmanldn/smoothcast/issues); [ISSUES.md](ISSUES.md)
is the agent front door. This file preserves the dated release-triage policy and
the long-form agent workflow **verbatim**, so the front door stays small without
losing owner-approved content (the same pattern as
[AGENT_REFERENCE.md](AGENT_REFERENCE.md)). Nothing here overrides current
`AGENTS.md`, `docs/agents/*` or an issue's live claim and latest commit.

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

## Agent workflow: claim → implement → validate → close (full form)

[ISSUES.md](ISSUES.md) keeps the compact checklist; this is the long form.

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
   (see [workflow](../docs/agents/workflow.md)). Never work directly on or push
   to `develop`. Do not force-reset a colleague's checkout; preserve stashes and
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

## Issue size history

Historical byte counts (113 issues, 18 Nov 2026): metadata ≈36 KB, bodies ≈143 KB, `--limit 30` ≈2.6 KB, `--show N` ≈1.2 KB. These are byte counts, **not** provider-billed tokens.
