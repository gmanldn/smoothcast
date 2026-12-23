# SmoothCast — agent essentials

`python3 scripts/agent_context.py route <task-or-path>`.
[Guide](docs/agents/README.md) · [GitHub Issues](docs/ISSUES.md) ·
[Reference](docs/AGENT_REFERENCE.md).

## CI2 — mandatory first read (P0)
[Canonical CI2](docs/CANONICAL_TEST_SYSTEM.md): Ring1 fast static/unit/category,
Ring2 affected integration/browser, Ring3 runner snapshot qualification.
Continue independent tests; fix on develop; earliest feasible regression;
retain higher-ring tests.
Only passed runner snapshots certify candidates; owner-directed
`promote.py` cuts MINOR. Legacy latch, `test` and hosted CI are evidence only.

## Transport (P0)

Keep moving (owner 2026-12-23): don't idle on CI, the coordinator, test permits or
claims; run focused tests, ship, take the next item. No bypasses; unrun stays UNVERIFIED.

Only `develop` receives agent changes; never push it. Hosted: [connector](docs/agents/sandbox-network.md).
`main` is owner-controlled: never auto-promote, tag or publish main. Never edit
others' branches or force-push, except `--force-with-lease` on your own PR branch.

```sh
python3 scripts/agent.py start --worker-slot N  # stable unique slot 1–40
# cd into private detached worktree
python3 scripts/agent.py ship --message "fix: concrete result"
python3 scripts/agent.py finish --done "landed" --next "remaining checks" --verification "not run (unverified)"
```

One ticket/worktree; 30-min slices; re-read authority after context loss.
Honour locks/leases; stage named files; release SHA, checks, next action.
Ship 5/7: rerun; recover pending PRs. Close only on proven acceptance (`finish --defer-close`,
`reconcile --close-tested`). `scripts/ticket_digest.py --next` skips claims.
[Workflow](docs/agents/workflow.md) · [Coordination](docs/COORDINATION.md).

Live updates follow official `develop`: local integrity, ancestry, health,
rollback gates, not hosted qualification or `test`.

## Version/journal (P0)

SemVer: `src/version.py`; `smoothcast --version`. Only the coordinator allocates
one PATCH per ticket and merges source-only `sc-integration-ready` PRs.
Git commit SHA/date/mnemonic identify builds; owner directs MINOR/MAJOR.
[Journal](docs/CHANGELOG.md).

## Clean install (P0)

All agents own `sc.py --clean` (Linux/macOS/Windows): verify official develop,
stop owned workers before locks, rebuild runtime, prove live SHA.
No manual uninstall, stale fallback or passive wait. Keep user data,
unrelated processes and checkout. [Contract](docs/agents/preferences.md#clean-install-and-restart-contract).

## Product and quality (P0)

Guest parity for shared controls; host-only moderation; keep machine security.
UX first: discovery, routing, recovery, cleanup; bounded off-thread I/O/polls.
Preserve input, playback, ownership, privacy, consent and security. [UX](docs/agents/preferences.md#ux-and-orchestration) ·
[Architecture](docs/agents/architecture.md).

[Elegance](docs/GRANITE_1.md#elegance-before-optimisation): simplicity, explicit ownership, bounded work.

Small PRs; integrated ≠ qualified. Record baseline
red; block new regressions. Never launch the real GUI or touch real receivers
in tests. Use `scripts/test_gui_isolated.py`; `python3 -m pytest -q tests`.
[Granite 1](docs/GRANITE_1.md) · [Testing](docs/agents/testing.md).
Use [Ponytail](.kilo/skills/ponytail/SKILL.md) and
[Caveman](.kilo/skills/caveman/SKILL.md) ([efficiency](docs/agents/efficiency.md)).
One agent/ticket; no subagents. Correctness, safety and evidence override brevity.
