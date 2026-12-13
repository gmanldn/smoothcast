# SmoothCast — agent essentials

Python 3.10+, Cast/DLNA. Route: `python3 scripts/agent_context.py route <task-or-path>`.
[Handbook](docs/agents/README.md) · [GitHub Issues authority](docs/ISSUES.md) ·
[Reference](docs/AGENT_REFERENCE.md).

## Transport and lifecycle (P0)

Only `develop` receives agent changes; never push it. Hosted: [connector](docs/agents/sandbox-network.md).
`main` is owner-controlled: never auto-promote, tag or publish main. Never edit
others' branches or force-push, except `--force-with-lease` on your own PR branch.

```sh
python3 scripts/agent.py start --worker-slot N  # stable unique slot 1–40
# cd into the printed private detached worktree; read the task brief
python3 scripts/agent.py ship --message "fix: concrete result"
python3 scripts/agent.py finish --done "landed" --next "remaining checks" --verification "not run (unverified)"
```

One ticket/worktree; 30-min slices. Re-read authority after context loss.
Honour locks/leases; stage named files; release with SHA, checks, next action.
Rerun ship on 5/7. Overlap advisory; recover pending PRs; no lease wait for
optional CI. Close only on demonstrated acceptance (`finish --defer-close`,
`reconcile --close-tested`). `scripts/ticket_digest.py --next` skips claims.
[Workflow](docs/agents/workflow.md) · [Coordination](docs/COORDINATION.md).

## Branch authority (#3829)

Live updates follow official `develop` with local integrity, ancestry, health
and rollback gates, not hosted qualification or `test`:
[coordination](docs/COORDINATION.md).

## Version and journal (P0)

SemVer: `src/version.py`. Serial coordinator alone allocates one PATCH per
integrated ticket and merges source-only `sc-integration-ready` PRs (#3910).
Builds identify Git commit SHA, date, mnemonic (`smoothcast --version`).
MINOR/MAJOR are owner-directed.
[Journal](docs/CHANGELOG.md).

## Clean installation (P0, owner #4595)

All agents own `sc.py --clean` (Linux/macOS/Windows): verify latest official
develop, stop owned workers before locks, rebuild runtime, prove live SHA.
No manual uninstall, stale fallback or passive wait. Preserve user data,
unrelated processes and checkout. [Acceptance](docs/agents/preferences.md#clean-install-and-restart-contract).

## Product and quality (P0)

UX first: automatic discovery, routing, recovery, cleanup. Bounded off-thread
I/O, coalescing, no redundant polls. Preserve input, playback, ownership,
privacy and consent; no fake readiness or weakened security. [UX](docs/agents/preferences.md#ux-and-orchestration) ·
[Architecture](docs/agents/architecture.md).

Elegance first: simplest coherent design, explicit ownership, bounded work;
protect correctness and efficiency with tests.
[Design principle](docs/GRANITE_1.md#elegance-before-optimisation).

Small PRs; skipped checks UNVERIFIED. `worddone` means integrated, not
CI/hardware passed. Record baseline red; new regressions block checked
shipments; MINOR/MAJOR need full regression. Lease/branch/version guards apply. **Never launch the real GUI or control real
receivers in tests.** Use `scripts/test_gui_isolated.py`; full suite
`python3 -m pytest -q tests`. [Granite 1](docs/GRANITE_1.md) · [Testing](docs/agents/testing.md) ·
[Canonical](docs/CANONICAL_TEST_SYSTEM.md).
Follow [Ponytail](.kilo/skills/ponytail/SKILL.md) and
[Caveman](.kilo/skills/caveman/SKILL.md) ([efficiency](docs/agents/efficiency.md)).
One agent/ticket, no subagents; escalate specific blockers.
Correctness, safety and evidence override brevity.