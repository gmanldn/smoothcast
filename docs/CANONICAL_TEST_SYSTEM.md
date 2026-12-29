# CI2 — canonical test and release-candidate system (P0, #7065, #7074, #7578)

The private runner's **snapshot cycle** is the system of record for "did this build pass".
A release candidate exists only as a passed snapshot there; a MINOR release is cut only by the
runner's `promote.py`. Hosted CI, `batch_certify`, the promotion latch (#6549) and the `test`
staging branch remain useful signals but are **not release evidence**. Nothing else may create a
`vX.Y.0` tag or bump MINOR, and `main` stays owner-only.

## New-agent decision table (read first)

| Situation | Required path |
| --- | --- |
| Implement any ticket | Isolated worktree, Ring1 and changed tests, source-only PR, serial coordinator; never push develop directly. |
| Need integration evidence | Ring2 affected hosted checks; absent evidence is UNVERIFIED. |
| Need full qualification or a release candidate | Private runner Ring3 snapshot cycle; not legacy `qualify-test` dispatch or latch. |
| Snapshot failure | Runner-owned CI_BLOCKED P0; repair via develop, regression and earlier class guard; resume only with evidence. |
| Release MINOR | Owner-authorised runner `promote.py`; main stays owner-controlled. |

No agent may substitute a hosted green check, `test` branch, legacy promotion marker or merged PR for a passed CI2 snapshot. Preserve all tests and unique hosted/native/browser obligations until equivalent coverage is verified. Installed develop updates remain independently governed by #3829.

## 2.8 release convergence (owner decision 16 Dec 2026, #5056)

Freeze new feature scope; finish existing commitments. Prefer eligible CI_BLOCKED P0 repairs and release-critical defects in agent dispatch; this is ranking, not a bypass of leases, dependencies, pending PRs, explicit deferrals or verification-only work. Review remaining must-ship tickets against evidence; propose individually justified 2.9 deferrals for owner approval. No automatic scope reduction, test removal or release publication. The full exact-SHA qualification and owner promotion gates remain mandatory.

## How a cycle runs
1. The runner pins a develop SHA as a **snapshot** and runs one test id per `tests/test_*.py` file in
   a separate worktree. Develop carries on and can never disturb the snapshot.
2. A confirmed failure blocks qualification, not independent testing. Independent tests continue;
   only when no runnable tests remain and failures are unresolved is the snapshot stalled.
   A new failing test raises one **CI_BLOCKED P0** ticket with agent-ready detail (test, evidence,
   reproduction, snapshot SHA, obligations). A test with an open blocker reuses it.
3. The obligations on the fixing agent: fix on develop through the normal ticket flow; add a
   regression test; ask whether a fast gate can catch the **whole class** of bug (add it, or record
   why not); show nothing else regressed.
4. The fix commit message must contain `Refs #<blocker>` and one line:
   `Fast-gate: added <path>` or `Fast-gate: not-applicable <reason>`.
5. The runner applies the fix diff to the snapshot (the version file is left alone), re-runs the failed
   test and the test files the fix changed, and resumes only when all five criteria hold: fix in
   develop, regression test, failed test green, fast-gate class checked, no new failures.
6. When every test has passing evidence the snapshot may become an incremental **candidate build**,
   published as `candidates/v<version>-<sha8>` (never force-pushed; never deleted automatically).
   Carried passes cannot authorise a MINOR release. Exhaustive execution on the exact final head
   with no carried passes is mandatory before owner-authorised promotion. Tickets the runner
   raises carry the `CI2` label.
7. Files run in chunks of 20 per pytest process; every failure is re-run alone and a lone failure must
   repeat before it stalls the run. Ticket evidence is redacted and fenced (public repo).

## Promotion
After exhaustive exact-head qualification and completion of the required release safeguards,
the owner alone may run `promote.py --apply`. It verifies the candidate, tags the exact passed snapshot as the
next MINOR (for example `v2.8.0`) and publishes `release/v2.8.0` plus the tag in one atomic push. It
opens a PR into develop (merge commit, never squash): the merge carries 2.8.0 and one PATCH commit
moves develop to 2.8.1, so tickets newer than the release continue as the next PATCH. `develop`
is never pushed directly (ruleset) and the version guard accepts the range. After the PR lands the
runner closes the released tickets (`Refs #N` since the previous release).

**Required identity-gate reconciliation (#7741).** The trusted-base guard
has a separate, fail-closed MINOR admission path for the canonical
`release/vX.Y.0` head (exact qualified candidate merge followed by one PATCH).
It does not change ordinary ticket or high-water recovery rules. The same-repo
PR must preserve all tests, newer develop content and the exact synthetic merge
tree. The guard reads the annotated tag and live shared lease from the remote
before and after the existing structural verifier.

If a previously published reconciliation is stale, do not force-push it or
move the qualified tag. Reconstruct against the freshly pinned develop base on
`release/vX.Y.0-reconcile-<full develop SHA>`. This recovery branch is accepted
only for the next MINOR followed by its first PATCH and the same authenticated
identity check; the original tag remains `vX.Y.0`. The exact base in the
branch name must match the event and attestation. The existing
`reconstruct_release.py` supports this name without changing any refs. Reuse a
valid already-published attempt for the same base, or refuse conflicting
objects; never overwrite an attempt. The owner Runner must journal the
replacement branch/head separately from the original publication, verify the
same candidate/tag and receipts, and reconcile the superseded PR only after
the replacement is verified. Existing Runner receipt readers must be updated
and tested before live adoption; this is not permission to invoke the legacy
publisher or to change a live ref.

The owner command that does this is `scripts/ci/admit_release.py`; the order of steps is in
[release flow](RELEASE_FLOW.md#from-promotepy---apply-to-a-published-release). It takes the
coordinator's lease directly while the coordinator is stopped, instead of using the mailbox.

Owner-side adoption is mandatory before attempting the release. The
repository-admin-controlled Actions variable `SC_RELEASE_ADMISSION` is the
transport for one short-lived owner attestation, NOT a candidate-supplied PR
body, label or qualification substitute. Restrict its writers and protect the
required workflow itself from candidate modification. Provision it only after
authenticating the exact Runner qualification receipt, publication intent and
coordinator mailbox acknowledgement. Its strict schema is:

- `schema`: integer 1.
- `base`, `head`, `candidate`, `tag_object`, `lease_sha`: exact 40-character
  lowercase object IDs; `head` is the reconstructed reconciliation PATCH, not
  the tagged release; `tag_object` directly annotates `candidate`.
- `request_id`: the existing mailbox request's 32-character hexadecimal nonce;
  `issued`, `deadline`, `lease_expires`: the integer timestamps of that
  request and verified acknowledgement, not a newly invented grant.
- `qualification_sha256`: the SHA-256 of the independently verified immutable
  exhaustive candidate evidence. The hosted guard checks its binding as an
  owner attestation, not the underlying private evidence itself.

Provision before triggering the exact-head check; a missing, stale, malformed,
fork-supplied or moved grant fails closed. Require at least 45 seconds of live
budget, including after structural verification. Immediately before protected
merge the Runner must reauthenticate the same receipt, verify the exact grant
and remote base/head, and require the exact-head passing check plus strict
server-side fresh-base/head fencing. Merge-group events do not carry the
canonical source branch and cannot admit a release. Clear the variable after
success or refusal; no independent release writer, stale-approval reuse,
tag movement or bypass. This is not live deployment proof; owner-side wiring,
strict protection, actual hosted rehearsal and exhaustive candidate evidence
must still be confirmed.

The earlier PR #7748 Portal Security Regressions failure was three cases in
`tests/test_portal_guest_ux.py` (stale-tab restart, guest-visible copy and
rejoin probe). The same required check passed on merged PR #7758 head
`f976f1e885e726ec148622db5c9e45d4d04bdb29` after intervening portal changes;
the #7748 failure is historical evidence, not a current red. This does not
resolve the required identity-gate reconciliation above.

## Opt-in coordinator promotion handoff (CI2)

The serial coordinator can poll an owner-provisioned same-host mailbox before each sweep
and between completed ticket operations. Default is **disabled**. Set the service environment
`SC_PROMOTION_MAILBOX` to an absolute, owner-controlled POSIX directory (0700) containing
a 32-byte random regular file named `secret` (0600). Never commit or print the secret.
The runner and service must use the same trusted account and directory; key access is authority
to request a handoff, not release certification. Do not enable until the owner-side exact
candidate preparation, acknowledgement verification and protected merge fences are wired.

A single fresh authenticated request can transfer the existing lease; the coordinator stops
new admissions immediately, observes the exact granted lease and resumes after verified
release or expiry. Invalid, expired, multiple or moved-base requests leave normal integration
running. A lost grant acknowledgement causes bounded local standby; a lost ticket mutation
acknowledgement inhibits further handoffs for that process (operator must reconcile before
restart). Uncertain claims are not retried. Preserve claim files through the replay window;
the owner must archive expired records before the 512-entry scan budget is exceeded.
No extra scheduler, release tag writer or bypass of protected develop is introduced.
This is not yet a complete atomic release transaction; cross-host adoption, owner-side
execution and live rehearsals are still required.

## What agents must do
- Never tag `vX.Y.0`, bump MINOR or MAJOR, or promote; those belong to the runner and the owner.
  `scripts/ci/check_release_authority.py` rejects a MINOR/MAJOR bump unless the PR branch is `release/vX.Y.0`.
- Working a CI_BLOCKED ticket: follow steps 3 and 4 above. Do not edit the snapshot, and do not
  bypass or weaken the failing test.
- Every other ticket is unchanged: `agent.py start`, `ship`, `finish`.

## Legacy retirement (owner direction 15 Dec, #7074)
The legacy latch and `test` qualification path are not release authority or the normal agent route. Hosted checks remain supporting evidence while unique obligations and read-only consumers migrate. Retire operational entry points only after exact coverage and evidence equivalence is verified; preserve admitted work, branch history, tests and owner-only protections. See [inventory and migration](PROMOTION_SHIELD.md).

## Test rings

- **Ring1** gives fast feedback on every ticket: compile, lint, static ratchets
  and deterministic unit tests. Keep cheap assertions separate from expensive fixtures.
  `agent.py ship` runs the maintained bounded test set in `scripts/ci/fast_gate.py`
  and tests changed by the author. Selected Ring1 guards are never skipped by the
  local import-closure pass cache: repository-wide and non-Python inputs are not
  fully represented by its key. Ordinary test reuse remains subject to positive
  case evidence. The inferred `pytest -m unit` selection is broad
  and has not met the under-60-second budget; keep it outside the ship gate until
  classification and total wall time are bounded.
- **Ring2** runs affected integration and browser tests on hosted PRs. Move a
  heavy author check out of local ship only when its hosted PR coverage is wired.
  Use fakes at external boundaries and retain tests of actual browser and protocol behavior.
- **Ring3** qualifies one pinned snapshot at a time. Run independent shards in
  parallel and checkpoint results. Reuse passing evidence only when the applicable
  inputs are proven unchanged. Pending, skipped or incomplete checks do not prove acceptance.

### Permanent regression coverage

These are complementary layers, not separate release authorities. Every regression
fix and every Ring 2/3 failure must identify the violated invariant and add an
additional Ring 1 test that detects the underlying defect class wherever feasible.
Execute real production decisions or handlers; fake external providers, transport,
devices, clocks or storage as needed. Assert outcomes, state and observable side
effects, including negative paths. A test that only confirms a mock was called
is not sufficient evidence. Demonstrate red-before-green or an equivalent targeted
negative control where reproducible; report unexecuted checks as UNVERIFIED.

Register suitable new or existing deterministic tests in the maintained
`fast_gate.EARLY_WARNING_TESTS` and demonstrate the added gate cost is bounded.
Keep expensive tests in their original ring; never remove, weaken or replace
existing coverage. If a cheap equivalent is not feasible, record a concrete
reason and the retained check in the ticket and use the existing `Fast-gate:`
commit declaration for CI_BLOCKED fixes. A missing or unverified result is not
an exception or a pass. Full qualification retains the complete test inventory.

- **Ring3 local Wine MSI (#8201):** `SMOOTHCAST_WINE_LOCAL_ISOLATED=1 SMOOTHCAST_WINE_EXPECTED_SHA=<40-hex> DISPLAY=:N python3 scripts/ci/smoke_wine_msi.py --local --candidate-dir D --report R [--time-budget 900]`
  runs every wine command under `bwrap` (read-only host, only prefix and report dir writable), needs a dedicated Xvfb and 2 GiB headroom, and records origin, expected SHA, MSI SHA-256 and wine version. Refusal or budget expiry is UNVERIFIED, never a pass.