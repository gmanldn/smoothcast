# SmoothCast — agent essentials

Python 3.10+, Cast/DLNA. Route:
`python3 scripts/agent_context.py route <task-or-path>` and the
[handbook](docs/agents/README.md); [GitHub Issues](docs/ISSUES.md) are
authoritative ([reference](docs/AGENT_REFERENCE.md)).

## Transport and lifecycle (P0)

Only `develop` receives agent changes; never push it. Hosted agents use the
[GitHub connector](docs/agents/sandbox-network.md). `main` is owner-controlled: never
auto-promote, tag or publish main, force-push or edit another agent's branch. Rebase
only your own PR branch with `--force-with-lease`.

```sh
python3 scripts/agent.py start --worker-slot N  # stable unique slot 1–40
# cd into the printed private detached worktree; read the task brief
python3 scripts/agent.py ship --message "fix: concrete result"
python3 scripts/agent.py finish --done "landed" --next "remaining checks" --verification "not run (unverified)"
```

Claim one ticket/worktree; 30-min slices. Re-read authority on context loss.
Honour locks/leases, stage named files; release with SHA, checks, next action.
Rerun ship on exit 5/7. Overlap is advisory. Recover pending PRs; no lease
waiting for optional CI. Close only on demonstrated acceptance
(`finish --defer-close`, then `reconcile --close-tested`).
`scripts/ticket_digest.py --next` skips claims.
[Workflow](docs/agents/workflow.md) · [Coordination](docs/COORDINATION.md).

## Branch authority (#3829)

Live updates track official remote `develop` behind local integrity, ancestry,
health and rollback gates, never hosted qualification or `test` (CI-owned
staging for `main`): [coordination](docs/COORDINATION.md).

## Version and journal (P0)

Canonical SemVer: `src/version.py`. Only the serial coordinator allocates one
PATCH per integrated ticket; source-only PRs labelled `sc-integration-ready`.
No independent merge/allocation (#3910). Builds identify Git commit SHA, date and mnemonic
(`smoothcast --version`). Main and MINOR/MAJOR are owner-directed.
[Journal](docs/CHANGELOG.md).

## Clean installation (P0, owner #4595)

All agents own `sc.py --clean` on Linux/macOS/Windows: verified latest official
develop, force-stop owned workers before locks, fresh app/runtime, exact live
SHA. No manual uninstall, stale fallback or passive wait. Preserve user data,
unrelated processes and checkout. [Acceptance](docs/agents/preferences.md#clean-install-and-restart-contract).

## Product and quality (P0)

UX first: automatic discovery, routing, recovery and cleanup. Responsive UI:
bounded off-thread I/O, coalescing, no redundant polls. Preserve input,
playback, ownership, privacy and consent; never fake readiness or weaken
security. [UX](docs/agents/preferences.md#ux-and-orchestration) ·
[Architecture](docs/agents/architecture.md).

Elegance first: simplest coherent design, explicit ownership and bounded work;
optimise measured bottlenecks, protect correctness and efficiency with tests.
[Design principle](docs/GRANITE_1.md#elegance-before-optimisation).

Small ticket PRs; no optional CI wait. Record skipped checks as UNVERIFIED.
`worddone` means integrated, not CI/hardware passed. Record baseline red;
new regressions block checked shipments; MINOR/MAJOR need full regression.
Lease/branch/version guards apply. **Never launch the real GUI or control real
receivers in tests.** Use `scripts/test_gui_isolated.py`; full suite
`python3 -m pytest -q tests`. [Granite 1 rules](docs/GRANITE_1.md) · [Testing](docs/agents/testing.md).
Follow [Ponytail](.kilo/skills/ponytail/SKILL.md) and
[Caveman](.kilo/skills/caveman/SKILL.md) ([efficiency](docs/agents/efficiency.md)).
One agent/ticket, no subagents; escalate specific blockers.
Correctness, safety and evidence override brevity.