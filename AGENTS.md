# SmoothCast — agent essentials

Python 3.10+, GTK4/libadwaita, Cast/DLNA. Route via
`python3 scripts/agent_context.py route <task-or-path>` and the
[handbook](docs/agents/README.md); [GitHub Issues](docs/ISSUES.md) are
authoritative ([reference](docs/AGENT_REFERENCE.md)).

## Transport and lifecycle (P0)

Only `develop` receives agent changes; never push it. Hosted agents use the
GitHub connector ([sandbox networking](docs/agents/sandbox-network.md)).
`main` is owner-controlled: never force-push, promote, tag or publish it, or
update another agent's branch. Refresh only your own PR branch with
`--force-with-lease` after rebasing on `develop`.

```sh
python3 scripts/agent.py start --worker-slot N  # stable unique slot 1–20
# cd into the printed private detached worktree; read the task brief
python3 scripts/agent.py ship --message "fix: concrete result"
python3 scripts/agent.py finish --done "landed" --next "remaining checks" --verification "not run (unverified)"
```

Work only in private per-ticket worktrees (never `develop` or the owner
checkout); claim only files you edit, prefer 30-minute slices and release
promptly with SHA, checks and next action. Honour live leases; stage named files
and ship only the ticket branch (exit 5/7: rerun). See
[workflow](docs/agents/workflow.md) and [coordination](docs/COORDINATION.md);
close only on demonstrated acceptance (`finish --defer-close` if only tests
remain; then run `reconcile --close-tested`). `scripts/ticket_digest.py --next`
is not claim-aware. `agent.py fleet` gives one advisory allocation snapshot; do
not race other slots. Recover pending PRs instead of rebuilding. Never hold a lease while waiting for optional CI.

## Version and journal (P0)

Canonical SemVer lives in `src/version.py`. Every integrated ticket PR advances
exactly one PATCH, the final version-only commit by `agent.py ship` after checks.
Hosted agents use the same `shipment_source(base, source_SHA)` (see workflow);
a source SHA fence stops concurrent identical bumps merging. After a
race rebase/reallocate only your generated tail. Builds record commit SHA, date
and a two-word mnemonic; `smoothcast --version` prints them. Main and MINOR/MAJOR remain owner-directed. Generate the journal with `python3 scripts/ci/changelog.py --revision origin/develop`.

## Product and quality (P0)

UX first: users choose media and targets; SmoothCast handles discovery,
routing, workers, recovery and cleanup. Keep GTK/browser controls responsive: bounded off-thread I/O,
coalesced updates, no redundant polls. Preserve input,
playback, ownership, privacy and consent. Never fake readiness, hide failure or weaken security. See [UX](docs/agents/preferences.md#ux-and-orchestration) and
[architecture](docs/agents/architecture.md).

Ship small ticket PRs; do not wait for optional checks and record skipped
ones as UNVERIFIED. `worddone` means source integrated, not CI
or hardware passed; proven baseline red is nonblocking but recorded, new
regressions block checked shipments; MINOR/MAJOR require full regression. Lease, branch and version guards apply. **Never launch the real GUI** or control real receivers in tests. Use
`scripts/test_gui_isolated.py`; full suite `python3 -m pytest -q tests`. See
[testing](docs/agents/testing.md). Follow
[Ponytail](.kilo/skills/ponytail/SKILL.md) and
[Caveman](.kilo/skills/caveman/SKILL.md) ([efficiency](docs/agents/efficiency.md)).
Both skills apply by default; correctness, safety and evidence override brevity.