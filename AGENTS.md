# SmoothCast — agent essentials

Python 3.10+, GTK4/libadwaita, Cast/DLNA. Route tasks via
`python3 scripts/agent_context.py route <task-or-path>` and the
[handbook](docs/agents/README.md); [GitHub Issues](docs/ISSUES.md) are authoritative
with the full [reference](docs/AGENT_REFERENCE.md).

## Transport and lifecycle (P0)

Only `develop` receives agent changes; never push it. Offline/hosted agents use
the GitHub connector; see [sandbox networking](docs/agents/sandbox-network.md).
`main` is owner-controlled: never force-push, auto-promote, tag or publish main,
or update another agent's branch. A ticket agent may refresh only its own PR
branch with `--force-with-lease` after rebasing on `develop`.

```sh
python3 scripts/agent.py start --worker-slot N  # stable unique slot 1–20
# cd into the printed private detached worktree; read the task brief
python3 scripts/agent.py ship --message "fix: concrete result"
python3 scripts/agent.py finish --done "landed" --next "remaining checks" --verification "not run (unverified)"
```

Work only in private per-ticket worktrees (never `develop` or the owner
checkout); claim only files you edit, prefer 30-minute slices and release
promptly with SHA, checks and next action. Honour live leases; stage named files
and ship only the ticket branch (exit 5/7: rerun ship here). See
[workflow](docs/agents/workflow.md) and [coordination](docs/COORDINATION.md);
close only on demonstrated acceptance (`finish --defer-close` if only tests
remain; then run `reconcile --close-tested`). `scripts/ticket_digest.py --next` is not claim-aware. Use `agent.py fleet` for
one advisory allocation snapshot; do not manually race other slots. Recover
pending PRs instead of rebuilding, narrow scope, and pick the next ticket
after a durable handover. Never hold a lease while waiting for optional CI.

## Version and journal (P0)

Canonical SemVer lives in `src/version.py`. Every integrated ticket PR advances
exactly one PATCH, the final version-only commit by `agent.py ship` after checks. Hosted agents use the same `shipment_source(base, source_SHA)`
and subject (see workflow). A unique source SHA allocation fence prevents
concurrent identical bumps silently merging. Rebase/reallocate only the agent's
generated tail after a race. Each build records its Git commit SHA, commit date
and a two-word mnemonic; a running install prints its version with
`smoothcast --version`. Main and MINOR/MAJOR remain owner-directed. Generate the
journal with `python3 scripts/ci/changelog.py --revision origin/develop`.

## Product and quality (P0)

UX first: users choose media and targets; SmoothCast handles discovery, routing,
workers, recovery and cleanup. Keep GTK/browser controls responsive with bounded
off-thread I/O, coalesced updates and no redundant polls. Preserve input,
playback, ownership, privacy and consent. Never fake readiness, hide failure or
weaken security. See [UX](docs/agents/preferences.md#ux-and-orchestration) and
[architecture](docs/agents/architecture.md).

Ship small ticket PRs with lazy verification; do not wait for optional checks.
Record skipped checks as UNVERIFIED. `worddone`
means source integrated, not CI or hardware passed; proven baseline red is
nonblocking but recorded, new regressions block checked shipments; MINOR/MAJOR require full regression; PATCH does not. Lease, branch and version-history guards still
apply. **Never launch the real GUI** or control real receivers in tests. Use
`scripts/test_gui_isolated.py`; full suite `python3 -m pytest -q tests`. See
[testing](docs/agents/testing.md). Follow
[Ponytail](.kilo/skills/ponytail/SKILL.md) and
[Caveman](.kilo/skills/caveman/SKILL.md); [efficiency](docs/agents/efficiency.md).
Both skills apply by default.
Correctness, safety and evidence override brevity.