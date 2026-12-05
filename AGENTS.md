# SmoothCast — agent essentials

Python 3.10+, GTK4/libadwaita, Cast/DLNA. Route:
`python3 scripts/agent_context.py route <task-or-path>` and the
[handbook](docs/agents/README.md); [GitHub Issues](docs/ISSUES.md) are
authoritative ([reference](docs/AGENT_REFERENCE.md)).

## Transport and lifecycle (P0)

Only `develop` receives agent changes; never push it. Hosted agents use the
GitHub connector ([sandbox networking](docs/agents/sandbox-network.md)).
`main` is owner-controlled: never force-push, auto-promote, tag or publish main, or
update another agent's branch. Refresh only your own PR branch with
`--force-with-lease` after rebasing on `develop`.

```sh
python3 scripts/agent.py start --worker-slot N  # stable unique slot 1–40
# cd into the printed private detached worktree; read the task brief
python3 scripts/agent.py ship --message "fix: concrete result"
python3 scripts/agent.py finish --done "landed" --next "remaining checks" --verification "not run (unverified)"
```

Use private ticket worktrees; claim one ticket, scope edited files, prefer
30-minute slices; release promptly with SHA, checks and next action. File
overlap is advisory; honour legacy locks and leases; stage named files and ship
only the ticket branch (exit 5/7: rerun). See [workflow](docs/agents/workflow.md)
and [coordination](docs/COORDINATION.md) (fleet advisory); close only on
demonstrated acceptance (`finish --defer-close` if only tests remain; then
`reconcile --close-tested`). `scripts/ticket_digest.py --next` skips claimed
work. Recover pending PRs; never hold a lease waiting for optional CI.

## Branch authority (#3829)

Live updates track official remote `develop` behind local integrity, ancestry,
health and rollback gates, never hosted qualification or `test` (CI-owned
staging for `main`): [coordination](docs/COORDINATION.md).

## Version and journal (P0)

Canonical SemVer lives in `src/version.py`. Every integrated ticket PR advances
exactly one PATCH, allocated exclusively by the serial integration coordinator.
All native and hosted ticket agents submit source-only PRs with the
`sc-integration-ready` label. Classic allocation and independent merge are
permanently retired (#3910); no flag, environment or outage may revive them.
Builds record Git commit SHA, date and mnemonic (`smoothcast --version`).
Hosted agents and version races: [coordination](docs/COORDINATION.md). Main and
MINOR/MAJOR are owner-directed. Journal: [CHANGELOG](docs/CHANGELOG.md).

## Product and quality (P0)

UX first: users choose media and targets; SmoothCast handles discovery,
routing, workers, recovery and cleanup. Keep controls responsive: bounded
off-thread I/O, coalescing, no redundant polls. Preserve input, playback,
ownership, privacy and consent. Never fake readiness, hide failure or weaken
security. See [UX](docs/agents/preferences.md#ux-and-orchestration) and
[architecture](docs/agents/architecture.md).

Ship small ticket PRs; do not wait for optional checks and record skipped
ones as UNVERIFIED. `worddone` means source integrated, not CI or hardware
passed; proven baseline red is nonblocking but recorded, new
regressions block checked shipments; MINOR/MAJOR require full regression. Lease/branch/version guards apply. **Never launch the real GUI** or control real receivers in tests. Use
`scripts/test_gui_isolated.py`; full suite `python3 -m pytest -q tests`. See
[testing](docs/agents/testing.md). Follow
[Ponytail](.kilo/skills/ponytail/SKILL.md) and
[Caveman](.kilo/skills/caveman/SKILL.md) ([efficiency](docs/agents/efficiency.md)).
Default one agent/ticket, no subagents; escalate only on specific blockers.
Correctness, safety and evidence override brevity.