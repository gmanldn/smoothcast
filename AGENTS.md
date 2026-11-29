# SmoothCast — agent essentials

Python 3.10+, GTK4/libadwaita, Cast/DLNA. Route tasks via
`python3 scripts/agent_context.py route <task-or-path>` and the
[handbook](docs/agents/README.md). [Archive](docs/AGENT_REFERENCE.md) is history,
not policy. [GitHub Issues](docs/ISSUES.md) are authoritative.

## Transport and lifecycle (P0)

Only `develop` receives agent changes; never push it. Hosted ChatGPT: assume
offline for Git/gh/curl and use the GitHub connector. See
[sandbox networking](docs/agents/sandbox-network.md). Native Git is preferred
when connected. `main` is owner-controlled: never force-push,
auto-promote, tag or publish main, or update another agent's branch. A ticket
agent may refresh only its own PR branch with `--force-with-lease` after
rebasing on `develop`.

```sh
python3 scripts/agent.py start
# cd into the printed private detached worktree; read the task brief
python3 scripts/agent.py ship --message "fix: concrete result"
python3 scripts/agent.py finish --done "landed" --next "remaining checks" --verification "not run (unverified)"
```

Work only in private per-ticket branch worktrees, not `develop` or the owner
checkout. Claim only production files edited; prefer 30-minute slices and
release promptly with durable SHA, checks and next action. Use
`agent.py scope --files src/one.py` to relinquish unused scope. Never bypass
live leases. Stage named files and ship only the ticket branch; on exit 5/7
rerun ship in the same worktree. See [workflow](docs/agents/workflow.md) and
[coordination](docs/COORDINATION.md). Close only with demonstrated acceptance.
Fully implemented but awaiting automated tests: `finish --defer-close` with
named tests and checklist; review `agent.py reconcile --limit 10` once per
engineering cycle and close only with actual test evidence.
`scripts/ticket_digest.py --next` is not claim-aware.

## Version and journal (P0)

Canonical SemVer lives in `src/version.py` and changes only in a dedicated,
serialised release PR based on current `develop`. Ticket PRs never allocate
PATCH or regenerate `CHANGELOG.md`; `--assign-patch` is a retired compatibility
flag. `python3 sc.py --version` prints the running version. Each integrated
build is identified by its immutable Git commit SHA, timestamp and codename.
Generate the current journal with
`python3 scripts/ci/changelog.py --revision origin/develop`. MINOR/MAJOR are
owner-directed; `main` remains manual. See [journal rules](docs/CHANGELOG.md).


## Product and quality (P0)

UX first: users choose media and targets; SmoothCast handles discovery, routing,
workers, recovery and cleanup. Keep GTK/browser controls responsive with bounded
off-thread I/O, coalesced updates and no redundant polls. Preserve input,
playback, ownership, privacy and consent. Never fake readiness, hide failure or
weaken security. See [UX](docs/agents/preferences.md#ux-and-orchestration) and
[architecture](docs/agents/architecture.md).

Ship small slices through ticket PRs with lazy verification, so `develop` keeps
moving. Do not wait for optional local tests or slow qualification before
opening a PR; record skipped checks as UNVERIFIED and let CI catch up. `worddone`
means source integrated, not CI or hardware passed; only exact-SHA green
evidence qualifies deployment. Lease, branch and version-history guards still
apply. **Never launch the real GUI** or control real receivers in tests. Use
`scripts/test_gui_isolated.py`; full suite `python3 -m pytest -q tests`. See
[testing](docs/agents/testing.md). Follow
[Ponytail](.kilo/skills/ponytail/SKILL.md) and
[Caveman](.kilo/skills/caveman/SKILL.md); [efficiency](docs/agents/efficiency.md).
Smallest correct diff, terse evidence; correctness wins.
