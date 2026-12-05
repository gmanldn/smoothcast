# Agent sandbox networking and connector workflow

Hosted ChatGPT execution containers may be offline for native Git, `gh`, curl
and downloads. Treat this as an environment constraint. On network-enabled
machines, use the native `scripts/agent.py` workflow. If a hosted agent cannot
access a connector capable of creating a branch and PR, preserve its work and
report the blocker; never fall back to a direct `develop` update.

## Required hosted path

Hosted work follows the same isolation rule as native work: one ticket, one
branch, one PR into `develop`. Use GitHub operations to create a branch from
the exact current `develop` SHA, create immutable commits on that branch,
create or reuse a source-only PR with base `develop`, label it
`sc-integration-ready` (no independent auto-merge), and verify
the PR is merged before recording integration. Use `Refs #N` in the PR body
instead of `Fixes #N`; issue closure remains an evidence-based `finish` action.

The hosted connector transport in `scripts/connector_ship.mjs` that updates
the `develop` ref directly is retired and deliberately fails closed. Do not
use its former manifests, PATCH candidates, changelog candidate or `update_ref`
path to publish ticket code. No connector call may move the `develop` ref for
an agent. Follow [workflow](workflow.md#versions-and-changelog): the coordinator alone
appends the source-bound PATCH. Do not write version or changelog metadata.
If develop advances or the coordinator is unavailable, leave source safely
queued; never allocate or merge independently. Resolve real source conflicts
only on your own branch after the coordinator requests it (#3910).

## Native network diagnosis

On a new network-related failure on a machine expected to have internet
access, diagnose once before retrying. Skip this in known offline containers.
From the repository root run the bounded, read-only diagnostic:

```sh
python3 scripts/agent_network.py
```

Interpret DNS, transport/TLS, authentication/authorization and missing-ref
failures separately. A connector read does not prove native Git works. Do not
print credentials, rewrite host DNS, disable TLS, hard-code GitHub IPs, change
SmoothCast networking or alter the user's virtual environment to work around
an agent sandbox outage.

After an uncertain ticket branch push, rerun `agent.py ship` in the same
worktree. It checks the issue branch and PR state; it never assumes a push to
`develop`. Preserve the exact SHA, worktree, branch, PR URL and actual error in
the handover. Label skipped network-dependent checks UNVERIFIED.

## Private native verification (owner-authorised only)

If native checks are unavailable locally and existing public evidence is
insufficient, use the owner's separate private runner repository. Read its
current README and request manifest; submit a PR changing only the manifest
to an exact reviewed, merged develop SHA and the narrowest appropriate test
mode. Do not edit workflow code merely to submit a request, duplicate an
existing request or displace unrelated active work. Inspect the run's jobs
and SHA-bound JUnit artifact; missing or pending results are UNVERIFIED.
Use full mode only when focused coverage is insufficient. No public trigger,
private credentials, real GUI or receiver access; private Linux feedback
never substitutes for public cross-platform deployment qualification.
