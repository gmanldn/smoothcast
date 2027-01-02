# Merge queue for `develop` (#3889) — owner checklist

The repository is prepared; **no ruleset has been changed**. The owner flips it.
Nothing here bypasses a rule: the queue adds a second run of the same required
checks on the combined commit.

## What is ready

| Workflow | Required check name | `merge_group` | Notes |
| --- | --- | --- | --- |
| `pr-identity.yml` | `Fresh develop and release identity` | yes | Same job and name for `pull_request` and `merge_group`. |
| `portal-security.yml` | `Auth, uploads and room control (headless)` | yes | Unallocated-PATCH precheck stays PR-only. |
| `verify.yml`, `agent-control-plane.yml` | n/a | no | Not PR gates (manual/reusable and post-merge push); do not require them. |

Until the owner flips it, the serial coordinator holds the merge itself: it waits for both
workflows above on the exact allocated head, whatever the ruleset requires. Missing or running
means wait, red means the PR is held with the failing tests named, and a room check that has
not started ten minutes after the identity check is held too. The pending head stays first.

Identity guard in the queue (`github.event.merge_group.*`):

- The checked-out commit must equal `head_sha`, have exactly two parents, and
  parent 1 must equal `base_sha`. Parent 2 is the PR head and is validated by
  the unchanged trusted guard (`scripts/ci/check_pr_identity.py` from `base_sha`).
- Freshness: the current remote `develop` tip must be an ancestor of `base_sha`
  (an earlier queue entry may be the base). A develop that moved outside the
  queue fails the check.
- The queue ref does not name the source branch, so every entry is checked
  under the ticket rules. `sc/release-*` PRs are never relaxed and would be
  refused in the queue: merge those by the existing owner path, not the queue.
- Each ticket PR must still carry its own source-bound PATCH on the current
  base; a PR whose PATCH is stale for the queued base is refused and must be
  re-shipped. The queue does not regenerate versions.

## Owner steps (Settings > Rules > the `develop` ruleset)

1. Enable **Require merge queue**.
2. **Merge method: Merge commit.** Squash or rebase produce a single-parent
   commit and the identity guard refuses it.
3. **Maximum entries to build: 1** and **Maximum entries to merge: 1** (the
   PATCH is sequential, so batching gains nothing); **Minimum entries to
   merge: 1**, wait time 0.
4. **Build concurrency: 1** for the first week; raise only after observing no
   spurious identity refusals.
5. **Status checks timeout: 15 minutes** (slowest required job is 10 min).
   **Only merge non-failing pull requests** (ALLGREEN).
6. Keep both required checks above in the ruleset's required status checks.
   Keep "Require branches to be up to date" if currently on; it is what the
   queue replaces, so it may be turned off once the queue is verified.
7. Leave bypass lists unchanged. Do not add the agents' identities.
8. Verify with one low-risk ticket PR: both checks must run for `pull_request`
   and again for `merge_group` before it lands.

## Rollback

1. Ruleset: disable **Require merge queue** (the required checks stay).
2. Re-enable "Require branches to be up to date" if it was turned off.
3. Entries already queued are dequeued by GitHub; re-run `agent.py ship` for
   each affected PR.
4. The `merge_group` triggers are inert without a queue and can remain.
