# Changelog — publication contract

Git history is the authoritative append-only commit journal. The tracked
root [CHANGELOG.md](../CHANGELOG.md) is a historical snapshot, not a file
to update in a ticket PR. No provisional or fabricated entries are needed
for new builds.

From the repository root:

```sh
git fetch origin develop
python3 scripts/ci/changelog.py --revision origin/develop
# Optional: save a local export outside the worktree
python3 scripts/ci/changelog.py --revision origin/develop > /tmp/SmoothCast-changelog.md
```

The generator pins a commit SHA, reads complete reachable history including
merge and release commits, and renders actual committer UTC timestamps and
immutable links. It never edits the checkout. Use `--limit 300` for a bounded
recent view. Shallow repositories are rejected. The historical snapshot stays
intact; malformed old anchors do not affect new generation.

## Release lane

One explicit release writer at a time allocates the next PATCH from current
develop, opens a dedicated release PR and verifies the resulting version on
develop. Never resolve competing release bumps by choosing one side of a
conflict: recreate the stale candidate against the integrated version.
Ordinary ticket branches do not touch the version number or journal.
Version-history integrity remains mandatory; exact build SHA determines
deployment qualification. Main and MINOR/MAJOR promotion remain owner-directed.
