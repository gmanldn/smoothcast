# Agent coordination — isolated tickets and automatic integration

> **Canonical system (#7065):** release candidates come from the runner snapshot cycle and only its `promote.py` cuts MINOR releases; the latch/`test` flow below is a supporting signal. See [canonical test system](CANONICAL_TEST_SYSTEM.md).

CI_BLOCKED fix commits cite `Refs #<blocker>` and a `Fast-gate: added|not-applicable <why>` line.

## Evidence-gated CI_BLOCKED recovery (#6861)

A latch clears automatically only from independent evidence, never a timer.
`scripts/ci/promotion_evidence.py` builds a receipt solely from a completed
run's own JUnit on a develop descendant of the blocked SHA, and only for the
latched lane. `promotion_recovery_policy.refusal` still refuses (owner
approval required) when the failing ids are not all proved green, the evidence
is the blocked run itself, an id is skipped or failing in any same-lane report,
a same-lane report is unreadable or its artifact expired, or another lane or
run also failed. One attempt per blocker and SHA. The event-triggered workflow
job and `evidence_attempts` persistence are still open on #6861.

## Release status

The owner has lifted the 2.7.0 release freeze; normal prioritization and integration may resume, including approved 2.8 work. Keep strict exact-SHA qualification, source-only ticket PRs, coordinator-only PATCH allocation, and owner-only `main` promotion/publication. Do not bypass an admitted qualification or publish tags automatically.

## Required path

Agents must not work directly on `develop` or push to it. A ticket starts in
its own private worktree and `sc/issue-N-*` branch. `ship` pushes that branch,
creates or reuses a source-only PR targeting `develop`, and labels it
`sc-integration-ready`. The serial coordinator exclusively allocates and
requests the exact-head merge. If a conflict or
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
- GitHub's "CONFLICTING" badge on a queued PR is expected noise: it compares the PR head with
  its generated PATCH tail, which the coordinator drops and regenerates. Rebase only when the
  coordinator comments. It comments once per (head, conflict set) with the files and the exact
  rebase command. Then it skips that head until the head or develop's blobs of those paths
  change, so after you push the next sweep retries (#3544).
- An uncertain branch push is checked against that exact ticket branch. Agents
  never reinterpret a branch push as a `develop` push.
- `finish --close` may close only after acceptance evidence and only when the
  ticket's source commit is present in `origin/develop`. A merged PR alone is
  not proof that acceptance criteria passed.
- `prune` removes only clean ticket worktrees already merged into
  `origin/develop` with no active issue lease. It preserves dirty, unmerged,
  leased, owner, Kilo, Claude and manual worktrees.

### Adopting a PR from another host (#8968)

`agent.py adopt N --why "reason"` is for an open develop `sc/issue-N-*` PR with no
local worktree (for example, opened by a hosted session). It refuses on any live
claim; a source commit, push, claim or progress comment in the last 30 minutes
(coordinator merge and PATCH commits excluded); a fork, several PRs, an existing
worktree or differing local branch; or unreadable state. It claims, creates a
private worktree at the PR head and records who and why on the PR. It never
pushes or rewrites; review, then use `ship`.

## Version and changelog lane

Every integrated ticket PR advances exactly one PATCH. Only the coordinator
appends the source-bound version-only commit using `shipment_source`.
Native and hosted agents submit source-only PRs; no classic mode or fallback
exists (#3910). Preserve legacy receipts for explicit handoff. Builds record
Git commit SHA, date and a two-word mnemonic; MINOR/MAJOR remain owner-directed.
Never edit the changelog in ticket PRs. Exact-SHA qualification is separate.

## Claims and evidence

Structured leases expire after 30–180 minutes (default 30 for zero/one production
path, 45 for two/three, 60 for broader scope); heartbeat only
while real work continues. Assignees and `in-flight` labels are advisory.
Worktree claims include anticipated production files as advisory scope. Only
same-ticket ownership or an explicit legacy/manual file lock blocks a claim.
New claims use phase=work, an empty files= field and scope= paths; old readers
still fence the issue without treating the scope as a lock. Ordinary docs and tests count towards advisory scope and short shipment
leases, just like source files. Only explicitly named shared/generated
metadata is exempt. Git's fresh-base, exact-head
PR merge and serial queue arbitrate publication; source conflicts preserve work.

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

## Reconciliation details

The default sweep checks current develop, then the `test` tip (always a fully
qualified commit from `qualify-test.yml`), then a recent verified ancestor.
Reconciliation checks the exact run's Linux, macOS and Windows JUnit files once
per sweep with `--check-tests` (mandatory with `--close`). Required selectors
are whitespace-separated pytest paths/node IDs; quote parameterised IDs if
needed. All three platforms are required by default; prefix a selector with
`linux:`, `macos:` or `windows:` only when acceptance explicitly permits that
platform restriction (opt-in browser journeys need `linux:`; see
[TESTING](TESTING.md#browser-journey-closure-evidence-3595)). Missing, skipped, ambiguous or failed cases prevent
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

## Fleet operating contract

`agent.py fleet` is advisory; its 40 slots are capacity, not a process target.

- Each CLI session keeps a unique numbered slot across cycles. Use `start`
  before reading broad context; a successful claim is the permission to edit.
- Read the generated brief and existing source/PR evidence; never redo a
  merged slice or duplicate a pending PR. Resume delivery first. Prefer independent work; overlapping advisory scopes do not forbid work on
  separate tickets.
- Narrow claimed production paths with `agent.py scope --files ...` once the
  actual edit set is known. Narrowing a live claim always succeeds, unless a
  same-ticket rival holds it: dropped paths are never re-checked for overlap
  (#3417). Paths outside the current lease are still refused. Test, doc and
  release-metadata paths are reported and filtered out, so passing the full
  `git diff --name-only` list works. Report dependencies and blockers in the issue;
  do not change another worker's branch, lease, or integration metadata.
- Use the live serial integration lane when available; never compete over
  version metadata manually. Finish with SHA, checks and specific remaining
  work; defer test-only closure and release before picking the next slot task.
- Forty slots; prefer disjoint fallback scope unions, then use distinct known
  overlapping tickets to fill spare slots; at most one unknown discovery lane
  per snapshot (labelled `(scope discovery only)` in `agent.py fleet`), idle
  surplus slots. A ticket that is the sole open prerequisite for N others shows
  `unlocks N` and gains 15 rank points per ticket (cap 60); blocked tickets are
  listed, never assigned. Establish a concrete advisory scope before editing.
  Snapshots can diverge; live claim arbitration remains authoritative.
  On uncertain claims stop and resolve ownership; on definite contention
  choose the next assigned alternative or refresh the snapshot. Do not spin.

## Usage report details

`python3 scripts/ci/usage_report.py --input usage.jsonl [--cohort A]
[--baseline B] [--json]`
aggregates explicitly supplied redacted JSONL usage records offline (full
schema in the script docstring). `input_tokens` is the provider-billed input
total including any cache categories; cache and reasoning fields are
informational subsets, never added again (no double counting).
Missing values report as unavailable (`null` with a count), never zero;
invalid records exit 2 with the line number. KPI: total billed tokens across
**all** attempts / unique `completed` tickets; failed and abandoned attempts
stay in spend. Outcomes also report `first_pass_acceptance_rate` (issues with
exactly one attempt, completed) and `rework_rate` (issues with several
attempts) over supplied issues; both are `null` with no records.
A/B protocol: pair issues of similar acceptance size, same model and
verification gates; report sample size, median, distribution and costs per
currency. Initial targets (not claims): -50% billed tokens/ticket, -65%
initial context, -80% repeated reads, -75% redundant output.

A smaller file or quieter log does not prove an equal token reduction. **Do
not** add logging proxies, persistent token collectors, new app dependencies,
user credential routing or background telemetry. Keep desktop tests headless per
[testing](testing.md).

## Lease hygiene (#2526)

After a confirmed merge `ship` releases the caller's own lease and records `released_head` in the private task file; `finish` skips its claim check only when HEAD equals that head and is on `origin/develop`, and a later `ship` re-claims through `ensure_live_task_claim`. `prune` and `board` call a lease stale only when ALL hold: the claim's agent id equals that worktree's `sc-agent-id`; the worktree is clean; HEAD is an ancestor of `origin/develop` and differs from `source_head`; no `pending_*` receipt; the lease is older than ten minutes. `prune` then releases with `release(n, note, as_agent=<that id>)`; `board` only reports. Foreign leases, even on the same ticket, are never touched. A `ship` refused because the remote ticket branch has commits absent locally prints the commits, says "rebase race, own branch" when they are only generated PATCH/changelog or this ticket's own commits, and prints the pinned `--force-with-lease=<branch>:<remote sha>` command for the owner of the branch to run by hand.

## Short ship-time leases (#3048)

Work needs no file lease: the worktree holds only an advisory `phase=work` scope, which never blocks anyone. Overlap is checked at ship time against the files really in the diff (after rebasing on `origin/develop`), not against predicted scope, so a stale scope cannot refuse a shipment.

`ship` then takes a `phase=ship` lease for just the lease-worthy diff files (ordinary docs and tests included; named shared/generated metadata excluded; none means no lease), TTL 8 minutes (bounds 3-15). It retries a conflict briefly (3 tries, 15 s) and otherwise exits 3 with the worktree preserved. A background beat re-posts it every 3 minutes while ship runs. It is released after the source-only PR handoff to the serial coordinator, and on any exit including SIGTERM (atexit and signal hook). `ship` writes `sc-ship-pids/<agent>.json` in the git common dir; `prune` releases a live ship lease whose recorded local process is dead. Foreign leases without a local pid record are never touched, and a killed `-9` process simply expires within minutes. Logic lives in `scripts/agent_leases.py`; version integrity, never-push-develop and source-SHA fences are unchanged.

At ship time `ensure_live_task_claim` is given the real diff (`git diff origin/develop...HEAD`) instead of the task's predicted scope: a foreign lease blocks only if it is unexpired (TTL from GitHub timestamps) and its files overlap that diff, so legacy claims with empty or stale scope never refuse a shipment. Foreign leases are never edited or released. Measured with `scripts/ci/ship_report.py` over 23 ships: `ship.total` p50 153 s, p95 430 s (that is now the lease hold, checks included) versus the previous 30-60 minute TTLs held for the whole worktree session.

### Fair bounded wait for overlapping leases (#3513)

On 4 Dec 2026, 55 of 426 ships on one host exited 3. In 49 of those, another ticket's live lease overlapped the real diff, and the worker then had to rerun. Now, before that claim check and again before taking its own ship lease, `ship` waits for other tickets' live exclusive or ship leases on its diff files to clear. Each time the set of leases in its way changes, it prints each holder and its remaining TTL.

Waiters on one host queue in FIFO order per overlapping file in `<git common dir>/sc-ship-queue.json`. That file is lock-protected (flock), and entries whose process is dead, or that are older than 2 h, are pruned. A ship leaves the queue once it holds its own lease or exits for any reason.

The wait is bounded by `SC_SHIP_LEASE_WAIT` seconds (default 600, max 3600; `0` restores the immediate exit). When the budget runs out, ship exits 3 and names every holder and waiter still in the way.

The wait only reads the comment ledger. It never edits, extends or releases another agent's lease, same-ticket rivals still go to `ensure_live_task_claim`, and lease formats are unchanged.

## Advisory work leases and local lease table (#3269)

`phase=work` claims are advisory with a 10-15 minute TTL (`agent_leases.clamp_work_ttl`; older 30-180 minute work claims are clamped when read). They lapse unless the worker's own `heartbeat` or ship renews them, and a lapsed claim is re-claimed by the normal race arbitration without a human release. On one host `cmd_claim` first takes a flock-serialised entry in `<git common dir>/sc-local-leases/issue-N.json` (`agent_leases.LocalLeaseTable`): a live foreign entry is an immediate conflict with no GitHub round trip, TTL expiry frees it, only the owner releases it, and any I/O trouble falls back to the comment protocol (the comment remains the cross-host record). `SC_LOCAL_LEASES=0` disables the table (tests set it).

## Dispatch rules (#3270)

`agent_dispatch.py`: a ticket is not dispatched when the last two handovers by distinct agents were `finish --empty` (marker `<!-- sc-handover v1 agent=A empty=1 -->`); at most one live ticket may edit any single hot file (`hot_blocked`, enforced in `ranked_candidates`); candidates overlapping other live claims' files rank lower (`spread_penalty`); `agent.py next --explain` prints every skipped ticket with its reason.

## Re-handing a rebased queued PR (#3426)

If a PR handed to the serial queue conflicts, its owner rebases its own ticket branch and pushes it with `--force-with-lease`; then reruns `agent.py ship` in the same worktree. Ship re-points the queued receipt (`sha`, `remote_sha`) to the new head and re-hands the PR only when the worktree is clean, the receipt names the PR, local HEAD equals both the remote ticket branch and the open same-repo PR's head to `develop`, and the net change against `develop` is still source-only (no `src/version.py` or `CHANGELOG.md`, not a generated PATCH head). Anything else exits 7 with the receipt untouched. The coordinator always integrates the PR's live head, so it needs no change. If the coordinator merged the rebased PR before ship was rerun, `finish` (or ship) re-points the receipt too (#3461): the PR is merged, the remote ticket branch equals its head, and that head is local HEAD or the coordinator's integration of exactly HEAD (one version-only `[sc-auto-patch]` commit, optionally on its `chore(integration): merge current develop into source` merge); the source-only check runs against the merge's develop parent. Anything else still exits 7 with the receipt untouched.

## Real diff at every ship entry, and host lease rollback (#3417)

Every ship entry point gives `ensure_live_task_claim` the real diff (`branch_diff()`): the fresh ship, the pending-PR resume and the queued-PR resume. A renewal near expiry, or a re-claim after expiry, covers only those files (an empty diff never falls back to paths scraped from the issue body). Scope expansion at ship records the diff's production files instead of re-asserting stale predictions. A failed `cmd_claim` rolls back any host lease it created in `sc-local-leases`. `prune` releases a host lease whose agent id no worktree records and whose creating process (pid recorded at acquire) is dead. Older entries without a pid just expire.

`finish` re-checks the claim against the same real diff (#3438). The work claim that `start` makes covers predicted paths only, so a foreign ship lease on one of them prints an advisory note and does not refuse the claim. A same-ticket rival or a legacy exclusive lock still refuses it. A ship lease on a file in the real diff is refused at ship and at finish.

## Baseline red at the exact base (#3449)

When a selected pytest check fails at ship, every failing node id is judged against the exact base commit (`git merge-base HEAD origin/develop`, never the moving ref) by `regression_attribution.attribute`. Exact-SHA results cached in `<git common dir>/sc-baseline-results.json` answer first; the rest run once in a temporary detached worktree at that SHA, waiting up to 600 s for a host test permit. A test that fails there with the same short-summary failure is **baseline red**: printed, recorded in the receipt and PR body (`baseline red (nonblocking, same failure at the exact base)`), and it does not block. A test that passes, is absent, or fails differently at base (for example a ratchet made worse) blocks as `YOUR failures` with the reason. If the base result cannot be established (no permit, timeout, worktree failure, test not reported) ship blocks under `BASELINE UNPROVEN`, naming each test and why; rerun ship later. Only definitive outcomes are cached.

## Branch authority (owner ruling 5 December 2026, #3829)

Installed live updates always select the official remote `develop` tip and
apply local integrity, ancestry, health and rollback gates. They never wait
for hosted qualification or read `test`. `test` is CI-owned release-candidate
staging for owner-reviewed integration into `main`, never a deployment source
or updater dependency. Keep full exact-SHA release qualification separate.
