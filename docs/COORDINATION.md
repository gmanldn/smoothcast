# Agent coordination — isolated tickets and automatic integration

## Required path

Agents must not work directly on `develop` or push to it. A ticket starts in
its own private worktree and `sc/issue-N-*` branch. `ship` pushes that branch,
creates or reuses a PR targeting `develop`, and requests merge automatically.
GitHub merges it as soon as its repository rules allow. If a conflict or
required check keeps it open, the agent preserves the branch, worktree and
lease, reports the PR, and resumes that same ticket. No direct-push fallback is
allowed.

```sh
python3 scripts/agent.py board
python3 scripts/agent.py next
python3 scripts/agent.py start N --ttl 30
# cd into the printed private ticket worktree
python3 scripts/agent.py ship --message "fix: concrete result"
python3 scripts/agent.py finish --done "landed" --next "remaining checks" \
  --verification "actual results, or not run (unverified)"
python3 scripts/agent.py prune
```

`start` arbitrates a structured issue-comment lease, creates a private ticket
branch from current `origin/develop`, records the branch and issue in the Git
admin journal, and writes a scoped brief. Worktrees live in the user-data pool,
not beside the owner checkout. Stage named files. Never use `main`.

## PR integration and delivery recovery

- Every nonempty ticket slice is published to its issue branch and integrated
  through a PR. `ship` uses merge commits so the source commits remain in
  `develop` history and issue attribution is preserved.
- `ship --skip-checks` means the source was not locally verified; it does not
  bypass lease checks, version-history validation, PR creation or merge rules.
- A successful branch push is not a merged PR. Exit 7 means the PR or issue
  handover remains pending. Retry `ship` in the same worktree; do not create a
  second branch or assume integration.
- An uncertain branch push is checked against that exact ticket branch. Agents
  never reinterpret a branch push as a `develop` push.
- `finish --close` may close only after acceptance evidence and only when the
  ticket's source commit is present in `origin/develop`. A merged PR alone is
  not proof that acceptance criteria passed.
- `prune` removes only clean ticket worktrees already merged into
  `origin/develop` with no active issue lease. It preserves dirty, unmerged,
  leased, owner, Kilo, Claude and manual worktrees.

## Version and changelog lane

Every integrated ticket PR advances exactly one PATCH. `ship` appends the
source-bound version-only commit after checks; private WIP does not allocate
versions. Hosted agents follow [workflow](agents/workflow.md). Never edit
`CHANGELOG.md` in ticket PRs or revive the retired batch release writer for
normal shipments. MINOR/MAJOR remain owner-directed; exact-SHA qualification
is separate from integration. After a version race, resume the same source
branch and reallocate only its generated version tail.

## Claims and evidence

Structured leases expire after 30–180 minutes (90 by default); heartbeat only
while real work continues. Assignees and `in-flight` labels are advisory.
Claims include anticipated production files; overlapping live leases block a
second ticket. Shared release metadata, docs and tests are not exclusive paths.

Use `finish` for durable progress, verification and optional evidence-based
closure. Legacy `done` remains evidence-only. Never say an unrun test passed.
Keep exact errors and pending delivery receipts in the worktree journal.

## Resume and handover (#857)

`start` rebuilds a compact resume record from the latest durable comment's
existing `Progress`/`Handover`/`Commit`/`Verification`/`Files` lines — no new
marker or history dump. It reports the lease (free or held), the recorded SHA,
and whether that SHA is on `develop`: a SHA that is **not** on `develop` marks
prior test evidence **STALE**, so re-read the changed files and re-run instead
of trusting green from an older tree. Contradictory comments resolve to the
newest; full evidence stays in the issue comment history. A held lease is
reported so a successor waits or coordinates rather than duplicating work.

## Hosted connector

Hosted agents follow the same branch → PR → merge path. The old connector
transport that writes directly to `develop` is retired and must fail closed;
use GitHub branch, PR and merge operations. No connector or workflow may push
ticket code directly to `develop`.

## Lease identity, related work and the `now` label (#2315)

Agent identity is stored per ticket worktree, so `agent.py release N` looks up the live claim holders on ticket N and releases every holder whose id exists on this machine (the calling worktree and its siblings); a claim whose id is not stored here is never released. `agent.py start N` prints open PRs, recent develop commits and similar open issues that mention the ticket before claiming; it is advisory and never blocks. Keep the `now` label for about ten tickets at a time and relabel the rest `next`, so the queue stays a real priority order.
