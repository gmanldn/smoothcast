# SmoothCast issue tracker — authoritative development backlog

**Canonical work queue:** [SmoothCast GitHub Issues](https://github.com/gmanldn/smoothcast/issues).
This is the **only live backlog** for improvements, feature requests, bugs and
outstanding verification. There is intentionally **no root `IMPROVEMENTS.md`**.

## Fast agent path — live claims before work

**2.8 scope is frozen (owner, 11 Dec 2026, #5617):** new findings take `release-2.9.0`; only `bug`, `regression` or `2.8-must-ship` tickets take `release-2.8.0`.

The owner has lifted release freeze #4787, but reaffirmed the 2.8 feature freeze on 16 Dec 2026 (#5056). Qualification and release-critical defects take priority over other approved work. Existing must-ship requirements remain until demonstrated acceptance or explicit owner-approved deferral to 2.9. No automatic relabelling or closure.

See the [coordinator guide](COORDINATION.md). **Finish**, not just claim, tickets; prefer near-complete slices after P0 safety.

```sh
python3 scripts/agent.py board           # short lease + hot-file snapshot
python3 scripts/agent.py next            # available, prioritised ticket and handover
python3 scripts/agent.py start N         # claim, private ticket branch/worktree, bounded context
# cd into printed worktree; implement a complete narrow acceptance slice
python3 scripts/agent.py ship --message "fix: actual behaviour" --next "remaining acceptance"
python3 scripts/agent.py finish --done "what landed" --next "remaining acceptance" \
    --verification "actual targeted checks" --checklist "acceptance evidence" --close
```

`ship` pushes only the source ticket branch and hands off a PR targeting `develop` to the serial coordinator using `sc-integration-ready`; agents never push ticket code to `develop` directly or independently merge. `--skip-checks` skips
optional local tests, **not** claim or version integrity checks; record skipped
checks as UNVERIFIED.

The serial coordinator allocates exactly one source-bound PATCH in the final version-only commit for each integrated ticket; never edit the tracked changelog in a
ticket PR. Generate the changelog on demand. MINOR and MAJOR remain owner-directed. The exact development identity
is also the Git SHA (`smoothcast --build-id`); `main` remains entirely
owner-controlled. A repository ruleset requires PRs for `develop` updates; raw
ticket-branch pushes bypass lease and version preflight, so use the coordinator.

`python3 scripts/ticket_digest.py --next --label agent-ready` is only a
read-only fallback: it cannot fully detect structured comment leases. The
coordinator's labels (`now`, `next`, `later`, `icebox`) prioritise finite,
unblocked work; `needs-human`, `needs-split` and `epic` are not pickups.

Byte counts, **not** provider-billed tokens ([history](ISSUES_REFERENCE.md#issue-size-history)). Use `--show N --history K`; see [efficiency](agents/efficiency.md).

### Before filing a new issue

Search first: `gh issue list --search 'is:open <keywords> in:title,body' --limit 10`;
if an open issue has the same acceptance, comment there. Priority rubric: **P0**
data loss, security, a crash or hang of core casting, or a broken release/update;
**P1** user-visible bug or core gap; **P2** improvement; **P3** cleanup. Never
duplicate a closed fix.

**P0 definition (owner reset, 24 Dec 2026, #9200; this list wins over the rubric
wording above and below).** P0 is only: (a) playback fails or stops for a
supported file and receiver; (b) user data or queue state is lost; (c) a
security or privacy promise in [PRODUCT.md](PRODUCT.md) is broken; (d) install
or update leaves the app unusable; (e) a `CI_BLOCKED` or `release-blocker` item.
Features and hardening are P1 at most. `now` is reserved for `CI_BLOCKED` items,
roadmap tickets marked `now` and P0 items already in flight. Every new issue
takes one of the ten [roadmap milestones](https://github.com/gmanldn/smoothcast/milestones).
Check with `python3 scripts/priority_triage.py` (read-only; `--apply
approved.csv` changes labels from an owner-approved file).

### Query budget

- Never request `body` (or comment bodies) for a list. Use the digest, then one
  `gh issue view` for the selected issue.
- Use `--json` plus explicit fields/`--jq`; do not dump raw issue JSON into a
  prompt. Summarise the fields the task needs.
- Keep full test logs on disk; summarise failures with exact errors and paths.
- If the digest is unavailable, use a bounded search:
  `gh issue list --search 'is:open "[P0]" in:title' --limit 20`.

## Where work lives

| What | Location / rule |
| --- | --- |
| Unfinished improvements and bugs | [Open Issues](https://github.com/gmanldn/smoothcast/issues?q=is%3Aissue+is%3Aopen) |
| All issues, including completed work | [Closed and open](https://github.com/gmanldn/smoothcast/issues?q=is%3Aissue) |
| Priority order to read | Issues tab `is:issue is:open in:title "[P0]"`, then `[P1]`, `[P2]` |
| A specific migrated idea | Issues tab `SC-058` (substitute the legacy number) |
| Changes awaiting review/merge | [Pull requests](https://github.com/gmanldn/smoothcast/pulls) targeting `develop` |
| Integration branch | `develop` is the only active branch; `main` is owner-only, merged manually |
| Automated validation | [Manual Verify](https://github.com/gmanldn/smoothcast/actions/workflows/verify.yml) |
| Agent instructions | Root [AGENTS.md](../AGENTS.md), then this document |
| Historic original 50 ideas | [Verbatim snapshot](IMPROVEMENTS_ORIGINAL_50_20261118.md), **not** a live queue |
| Migration evidence | [18 Nov 2026 migration](ISSUES_MIGRATION_20261118.md) |

**Legacy IDs differ from issue numbers.** `SC-058` is not #58; `SC-001` is [#8](https://github.com/gmanldn/smoothcast/issues/8). Resolve by title/search; range `SC-001`–`SC-132`.

Migrated title format: **`[P0][SC-058] Short action or outcome`**. New proposals need priority and scope; never reuse legacy IDs.

## Labels and the safe pick command

Use **`python3 scripts/agent.py next`** for lease-aware work; verify claims and shipped commits before editing. `ticket_digest.py --next` excludes stale `in-flight`/assignee items; never use it as the final ownership check. See [coordination](COORDINATION.md), Agent brief #511.

### Model lane (advisory)

`agent.py next`/`start` print a `lane:` recommendation (`low`, `standard`,
`high`, `blocked`) from priority, named files, risk vocabulary, lease state and
recorded failures; it selects no model automatically. `high` covers
updater/trust/concurrency/security/release work and plan-first, multi-module or
unclear-scope changes; unknown risk escalates; `blocked` means a live lease or
open dependency. Low cost never justifies skipping claims, tests, security or
release qualification, and no saving may be claimed before matched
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
  **Priority is encoded in the issue title**; labels are optional. Do not
  infer priority from the issue number or creation order.
- **Open** means software work or tests remain. **Closed (completed)**
  requires automated evidence that the stated criteria are satisfied;
  real-device checks are tracked in #208, not required to close.
  **Closed (not planned/duplicate)** requires a clear reason and
  link to the superseding issue, if any. Never silently delete work.
- `IMPLEMENTED`, `CI PENDING`, `beta` and similar phrases in an old proposal
  are historical status notes, **not proof of final qualification**. For a
  nearly finished item, finish the missing runtime checks instead of
  rewriting functioning code.

## 3.0.0 release triage (dated 30 November 2026)

Owner-approved direction: [strategy #511](https://github.com/gmanldn/smoothcast/issues/511)
and [3.0.0 architecture #1227](https://github.com/gmanldn/smoothcast/issues/1227).
The full scheduling rules, allocation shares, dependency order, release targets
and burn-down guidance are archived in [ISSUES_REFERENCE.md](ISSUES_REFERENCE.md);
read it there when triaging.

Scheduling labels (`now`, `next`, `later`, `icebox`) say *when* work is useful;
the title's priority says *how severe* it is. Use exactly one scheduling label,
preserve unrelated labels (needs-human, needs-split, verification, live claims),
never pick an epic as an implementation ticket, and never let a `now` label
override a dependency, a live lease or required native/hardware evidence.

A merged PR or incremented PATCH is **not** a completed ticket: verify against the SHA first.

## Required issue content

Each improvement issue should contain:

1. **Outcome and scope:** what problem is solved, for which user, source,
   file, receiver or platform; not a vague suggestion with no acceptance test.
2. **Reproduction / existing behaviour:** a deterministic reproducer and
   observed vs expected behaviour for bugs; for features, relevant constraints
   and existing code that must not be duplicated.
3. **Acceptance checklist:** measurable normal, failure, boundary and security
   paths, including ownership during asynchronous playback.
4. **Verification class:** portable unit/integration CI vs isolated GTK/Xvfb
   smoke vs optional physical receiver/OS testing (device checks are tracked in
   #208).
5. **Provenance and links:** legacy `SC-nnn` when relevant; tests, dependent
   issues, PRs, logs, source commits and known limitations.
6. **Work-unit sizing:** `Normalized units: 1` for one independently
   implementable, reviewable and validatable slice. Split before implementation
   when parts have separate owners, failure domains, rollback boundaries or
   validation environments; dependencies do not justify bundling — use explicit
   `Depends on:` links. Coordination/epic issues are not implementation units.

New requests use
[New issue](https://github.com/gmanldn/smoothcast/issues/new/choose) and the
provided template; never a parallel Markdown feature list. If a request
duplicates an issue, comment there and preserve its extra requirements instead
of creating a competing task.

## Agent workflow: claim → implement → validate → close

The full seven-step procedure is archived verbatim in
[ISSUES_REFERENCE.md](ISSUES_REFERENCE.md); the compact contract is:

1. **Read before editing:** `AGENTS.md`, this file and the specific issue; check
   for another owner, branch or open PR. Prefer P0 safety and high-value work
   without colliding with a live claim.
2. **Claim a bounded slice:** `scripts/agent.py claim N --files src/x.py`.
   The 90-minute lease is a structured issue comment; assignees and `in-flight`
   labels are advisory and may be stale (exit 3 means another claim won).
3. **Isolate:** work only in the ticket worktree from `agent.py start`; never
   work on or push `develop`; never force-reset another agent's checkout.
4. **Implement the smallest complete change**, including callers, error handling,
   cleanup, tests and docs; refuse shortcuts that lose subtitle, track, seek,
   session or network-safety invariants.
5. **Validate headlessly.** Patch work uses the fast lane (`compileall`, `ruff`,
   `mypy`); `python3 -m pytest -q tests` is only required for MINOR/MAJOR bumps.
   Never launch the user's GTK window or command their TV; GTK tests require
   `python3 scripts/test_gui_isolated.py`, and device checks are tracked in #208.
6. **Publish through the ticket PR** (`Refs #N` so it does not auto-close) and
   record durable evidence with `agent.py ship`/`finish`: actual passed/unrun
   checks, outstanding acceptance, blockers and touched files.
7. **Close only with evidence:** record the checklist and verification, reopen
   regressions rather than starting a second backlog, and never delete history.

## Backlog maintenance and audit

- Reconcile **issues, source code and CI** regularly: merged code with green
  automated evidence is the completion signal, and pending device checks belong
  in #208. Check claims and open PRs before planning a batch.
- Keep every proposal discoverable in a GitHub issue or an explicitly linked
  closed duplicate; preserve research, acceptance statements and provenance
  when splitting or merging.
- Migration IDs are `SC-001`–`SC-132`; each resolves to exactly one *open or
  completed* primary issue. See the
  [migration reference](ISSUES_MIGRATION_20261118.md) for excluded duplicates
  and the source revision. The former source file stays only in Git history and
  **must not** be recreated as a second canonical backlog.
- `tests/test_backlog_regressions.py` protects playback safety and this workflow.

If GitHub Issues is unavailable, document the blocker on a branch and reconcile
it with the original issue later; never start a second permanent issue store.
