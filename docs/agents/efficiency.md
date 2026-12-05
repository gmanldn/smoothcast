# Agent efficiency — selective context and measurable cost

Compare **provider tokens** and billed cost before claiming a measured saving;
smaller files alone do not prove token efficiency.

**First use the tiny built-in router**, which only processes the words passed
to it (no network calls, GUI startup or repository-wide reads):

```sh
python3 scripts/agent_context.py route src/cast_av.py subtitles
python3 scripts/agent_context.py list
python3 scripts/agent_context.py read architecture
python3 scripts/agent_context.py symbols cast_queue
```

`route` recommends one small guide; `read` opens a single topic and refuses an
oversized document rather than truncating instructions. `symbols` ranks tracked
Python definitions with approximate call hints, bounded by `--max-bytes` (bytes,
not tokens). Never feed the historical archive into every session. [Handbook
index](README.md) is the fallback for ambiguous tasks.

## Bundled skills — Caveman and Ponytail

Both are **static repository files**, versioned with the code and present in
every worktree; Kilo also discovers them by name. No plugin, package, proxy or
setting is required.

- [Ponytail](../../.kilo/skills/ponytail/SKILL.md) — choose and write the
  smallest complete diff.
- [Caveman](../../.kilo/skills/caveman/SKILL.md) — report results, handovers and
  reviews in short factual prose.

`agent.py start` links both skills in its brief.
`python3 scripts/agent_context.py skills` prints their paths.

**Precedence:** correctness, safety, explicit scope, tests and evidence beat
brevity. Never compress negations, versions, paths, commands, errors, security
warnings or failing output; use normal prose for risky or irreversible work.
These are instruction adapters, not the upstream proxy/plugin or its hooks and
telemetry. Do not install those from this repository.

## Reliable token-saving practices

1. **Scope before reading.** Restate goal, affected files, constraints,
   acceptance checks. Find symbols and immediate callers, then read relevant
   file ranges. Batch independent reads and searches; skip unchanged files.
   Avoid large recursive scans or opening full directories.
2. **Progressive disclosure.** Load root `AGENTS.md` (always), **one** topic
   document (when relevant), then specific sources; open
   [archived notes](../AGENT_REFERENCE.md) only for historical edge cases.
   Do not add more long global agent instructions.
3. **Limit noisy command output.** Prefer focused tests for changed behavior;
   patches take the fast lane and `pytest -q -n auto` runs only for MINOR/MAJOR
   bumps. Prefer bounded `git log`, `git diff --stat`, `rg -n` and
   `git show --stat`; never repeat a shown log, cite its path or command.
   Keep complete errors and logs accessible; never discard exact stderr,
   source or security checks. Ticket comment history is the largest remaining
   cold-start read: use `python3 scripts/ticket_digest.py --show N --history 6`
   (newest durable records, byte-capped, with kept/omitted counts).
   `gh issue view --comments` and `--comments` are diagnostic-only and
   unbounded — measured at 5–29 KB and growing with every receipt.
4. **Avoid unnecessary agent work.** Start with existing helpers and a
   focused test; don't spawn an agent for a tiny single-file task. Stop
   researching once acceptance is clear; use specialised agents only for
   substantial, narrow, evidence-backed investigations.
5. **Keep changes focused.** Use the bundled skills for a small, complete
   diff and concise evidence. Preserve validation, tests, compatibility,
   protocol ownership and safety.
6. **Manage conversation context.** Start fresh for an unrelated task, compact
   long sessions and avoid repeated model swaps when prompt caching matters.
   These are client behaviours, not runtime operations.

## Keep implementation and verification separate

Automatic `agent.py start` / `next` excludes tickets labelled
`awaiting-verification` and current owner-authored deferred receipts visible in
the existing claim feed, even if the advisory label write failed; no extra
per-ticket history request is needed. Dependencies stay open until verified
closure. Use `python3 scripts/agent.py reconcile --check-tests` to reuse
exact-SHA CI evidence across a bounded review batch. If acceptance, source or
receipt is stale, inspect the issue and explicitly `agent.py start N` to resume
implementation; `next --include-skipped` is an inspection override. Never rerun
completed implementation just for a fresh test result; stale labels need
reconciliation or explicit selection.

## Measurement, not estimated promises

Advisory control-plane CI skips dependency setup and fleet tests when the
cumulative diff from a successful ancestor is only generated PATCH metadata.
Manual runs, missing ancestors and changes to coordinator inputs or version
logic run the focused suite. Version history and exact-SHA release gates run
independently.

Run `python3 scripts/ci/fleet_flow.py --days 2` once per fleet review (not
per worker). The read-only bounded REST report distinguishes daily issue
open/latest closure counts, merged ticket PRs, distinct tickets, pending
PR age and verification/serial-queue labels. `--json` supports comparison;
`--max-pages` increases the refusal bound. Current snapshots are not an event
ledger or qualification evidence; reopen history and repeated slices do not
establish duplicate work. Pair with the usage report below.

`python3 scripts/ci/usage_report.py --input usage.jsonl [--cohort A]
[--baseline B] [--json]` aggregates supplied redacted JSONL usage records
offline (schema in its docstring): billed tokens across **all** attempts per
unique `completed` ticket, missing values reported as unavailable, never zero.
Details and the A/B protocol:
[COORDINATION](../COORDINATION.md#usage-report-details).

## Why the root file stays small

Gloaguen et al., ["Evaluating AGENTS.md"](https://arxiv.org/abs/2602.11988),
found repository context files added over 20% inference cost without raising
task success; repository overviews did not help, non-standard practices did.
So roots hold commands, hard rules and pointers; structure lives in the
handbook, read on demand.

## Sources (retrieved 18–19 November 2026)

These practices draw on [Anthropic's project memory](https://code.claude.com/docs/en/memory),
[efficient sessions](https://claude.com/resources/articles/maximizing-the-value-of-your-claude-code-sessions)
and [agent configuration](https://claude.com/resources/articles/steering-claude-code-skills-hooks-rules-subagents-and-more),
[agents.md](https://agents.md), [HumanLayer's CLAUDE.md guidance](https://www.humanlayer.dev/blog/writing-a-good-claude-md),
[OpenAI's AGENTS.md guidance](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
and [Codex best practices](https://learn.chatgpt.com/docs/learn/best-practices),
and [GitHub's AI usage guidance](https://docs.github.com/en/copilot/tutorials/optimize-ai-usage).

## GitHub CLI in Claude Code web sessions

`gh issue list|view|edit|create` may return HTTP 403 (GraphQL). `ticket_digest.py`
falls back to REST; direct `gh api` needs the repository attached with push
access. Use short field lists, refresh stale auth with `gh api user`, and add
`--paginate` beyond 100 issues.

## Complexity budget (#516)

`python3 scripts/ci/complexity_report.py` prints source size, the largest
modules and functions, startup imports and the bytes an agent reads first.
`--with-issue-digest` additionally measures the UTF-8 output of `python3
scripts/ticket_digest.py --next` through a bounded authenticated GitHub read;
otherwise that field is `None`. The nightly workflow supplies a read-only token
for it, and a failed fetch is reported as unmeasured, not zero bytes.
`docs/complexity-baseline.json` is a ratchet: `tests/test_complexity_budget.py`
fails only on unexplained growth (total +25%, a module +25%, a new module
over 1,200 lines). If growth is justified, refresh with `--write-baseline` and
say why in the commit message. Prefer extending or deleting code over adding a
module; see the strategy in #511.

### Baseline raises (owner decision 2026-12-05, #3756)

Raised by hand, only these entries; each is feature growth, not drift. All five
are trim candidates for a follow-up ticket (extract helpers, then lower).

| Module | From | To | Why |
| --- | --- | --- | --- |
| `cast_receiver_port.py` | 233 | 300 | Headless web volume and mute with acknowledged state (#3764, #2007). |
| `entry_name.py` | 109 | 213 | Portless entry-name redirect, mDNS retry and bounded port recovery (#3733, #3816, #3846, #3858). |
| `portal_update_runner.py` | 80 | 235 | Headless daemon updater wiring and live-update authority (#3429, #3802, #3848). |
| `portal_update_status.py` | 77 | 128 | Update status, discovery cadence and deferred state for the web UI (#2285, #3802, #3832, #3848). |
| `headless_discovery.py` | 280 | 364 | Continuous Cast/DLNA discovery with a real mesh catalogue (#3849) and DLNA receiver selection (#3335). |

Open PRs (#3852, #3853, lane R's link-acquisition guard) may push
`portal_update_runner.py` and `link_acquisition.py` higher; each needs its own
justified bump, not a pre-raise here.

## Advisory issue-body budget (#516)

`python3 scripts/ci/issue_body_budget.py --fetch` reports open, non-epic issues
whose **body alone** exceeds 6,000 UTF-8 bytes. The nightly workflow runs it
with read-only `issues: read`; the report prints only numbers and byte counts,
never issue-body text. It is **advisory**, not a CI failure or a substitute for
engineering briefs.

For offline review pass `--input export.json` (a JSON array shaped like
GitHub's `/issues` response) or `--json` for compact output. The live fetch
needs `GITHUB_TOKEN`; no issue is changed and a fetch failure is reported, never
invented as clean. Move detail into a short agent brief comment and link design
docs; do not delete research merely to cut byte counts.
