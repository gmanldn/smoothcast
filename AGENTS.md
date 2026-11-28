# SmoothCast — agent essentials

Python 3.10+, GTK4/libadwaita, Cast/DLNA. Route tasks via
`python3 scripts/agent_context.py route <task-or-path>` and the
[handbook](docs/agents/README.md). [Archive](docs/AGENT_REFERENCE.md) is history,
not policy. [GitHub Issues](docs/ISSUES.md) are authoritative.

## Transport and lifecycle (P0)

Hosted ChatGPT containers: assume offline for native Git/gh/curl/downloads.
Use the GitHub connector for branch/PR operations; the direct-develop transport
is retired. See [sandbox networking](docs/agents/sandbox-network.md).
Native Git remains preferred on connected machines.
Only reviewed ticket PRs integrate into `develop`; agents must never push to
`develop`. `main` is owner-controlled. Never force-push `develop`, `main`, or
another agent's branch. A ticket agent may update only its own PR branch with
`--force-with-lease` after rebasing it on current `develop`.

```sh
python3 scripts/agent.py start
# cd into the printed worktree; read the task brief
python3 scripts/agent.py ship --message "fix: concrete result"
python3 scripts/agent.py finish --done "landed" --next "remaining checks" --verification "not run (unverified)"
```

Work only in private per-ticket branch worktrees, not `develop` or the owner checkout. Claim only
production files edited, prefer 30-minute slices and release promptly with
durable SHA, checks and next action. Use `agent.py scope --files src/one.py`
to relinquish unused scope. Never bypass overlapping live leases. Stage named
files; ship only to the ticket branch, using `--force-with-lease` only to refresh
that branch after a rebase. On exit 5/7 rerun ship in the same worktree.
See [workflow](docs/agents/workflow.md) and [coordination](docs/COORDINATION.md).
Close only with demonstrated acceptance. `scripts/ticket_digest.py --next` is not
claim-aware.

## Version and journal (P0)

`src/version.py` is canonical (`--version`); Git commit SHA identifies every
build. `ship` allocates +1 PATCH and refreshes the root
[CHANGELOG.md](CHANGELOG.md) on the ticket branch when possible. PATCH
allocation failure alone falls back to an unchanged valid version and does not
block the source PR. MINOR/MAJOR remain owner-directed. Never hand-edit or
lease the log.
See [journal rules](docs/CHANGELOG.md). Packaging: `packaging/SmoothCast.spec`.

## Product and quality (P0)

UX first: users choose media and targets; SmoothCast handles discovery, routing,
workers, recovery and cleanup. Keep GTK/browser controls responsive: bounded
off-thread I/O, coalesced updates, no redundant polls/redraws. Preserve input,
playback, ownership, privacy and consent. Never fake readiness, hide failure or
weaken security. [UX](docs/agents/preferences.md#ux-and-orchestration) and
[architecture](docs/agents/architecture.md).

Ship small slices promptly through ticket PRs. Use lazy verification to keep
`develop` moving. Do not wait for optional local tests or slow qualification
before opening a PR. Record skipped checks as UNVERIFIED and let CI catch up.
Agents may mark implementation `worddone` and move on after merge; `worddone`
means the source change is integrated, not that CI or hardware passed. Only
exact-SHA green evidence qualifies deployment. Lease, branch and version-history
guards still apply. **Never launch the real GUI** or
control real receivers in tests. Use `scripts/test_gui_isolated.py`; full suite
`python3 -m pytest -q tests`. See [testing](docs/agents/testing.md).
Follow [Ponytail](.kilo/skills/ponytail/SKILL.md) and
[Caveman](.kilo/skills/caveman/SKILL.md); [efficiency](docs/agents/efficiency.md).
Smallest correct diff, terse evidence; correctness wins.
