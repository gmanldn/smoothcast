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

Ponytail bounds the change; Caveman bounds the report.
`agent.py start` repeats this in every private brief;
`python3 scripts/agent_context.py skills` prints the paths.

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
5. **Constrain changed code, not correctness.** Apply
   [Ponytail](../../.kilo/skills/ponytail/SKILL.md) for the smallest complete
   diff and [Caveman](../../.kilo/skills/caveman/SKILL.md) for succinct
   reports. Retain validation, tests, compatibility, protocol ownership and
   safety.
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

Run `python3 scripts/ci/fleet_flow.py --days 2` once per fleet review (not
per worker). The read-only bounded REST report distinguishes daily issue
open/latest closure counts, merged ticket PRs, distinct tickets, pending
PR age and verification/serial-queue labels. `--json` supports comparison;
`--max-pages` increases the refusal bound. Current snapshots are not an event
ledger or qualification evidence; reopen history and repeated slices do not
establish duplicate work. Pair with the usage report below.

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
fails only on unexplained growth (total +10%, a module +10%, a new module
over 1,200 lines). If growth is justified, refresh with `--write-baseline` and
say why in the commit message. Prefer extending or deleting code over adding a
module; see the strategy in #511.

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
