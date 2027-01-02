# SmoothCast versions and owner-only main integration

> **CI2 is authoritative (#7065, #7074, #7578):** read [canonical CI2](CANONICAL_TEST_SYSTEM.md) first. Release candidates come only from the passed runner snapshot cycle, and only owner-authorised runner `promote.py` cuts MINOR releases. Legacy hosted latch/`test` procedures below are retained for compatibility and evidence migration, not agent instructions or release authority.

**Normal development uses `develop` only.** No agent, automated test, updater
or GitHub Action merges, promotes or synchronises `main`. The project owner
alone decides when to integrate a CI2-qualified release into `main`;
there is no automatic release PR. Owner ruling #3829 (5 December 2026):
installed updates follow official `develop` without waiting for `test` or
hosted qualification. `test` is a legacy supporting-evidence branch.

## Day-to-day versioning

- `src/version.py` is the **canonical release SemVer**. New versions are made in
  `develop` and merged there; no agent, test or CI promotes `main`.
- Every development slice is also identified by its Git SHA (`smoothcast
  --build-id`); `smoothcast --version` remains the semantic baseline.
- `agent.py ship` works from a private per-ticket branch, opens/reuses a PR into
  `develop`, and hands it to the serial coordinator. Agents never push ticket code
  directly to `develop`.
- Only the serial coordinator allocates the final source-bound PATCH and
  requests the exact-head merge. Agents never allocate versions or request
  independent merge. The queue remains mandatory through outages (#3910).
  Full regressions remain lazy; MINOR and MAJOR are owner-directed.
- Source checkout, downloaded, installed and running processes can differ;
  changing a file on disk does not activate a running build.

## Commit display identity (critical canonical tracking)

Every pushed commit—patch release or ordinary commit—has a stable display
identity shown next to the brand in the web room, screen and nodes pages:

```
vX.Y.Z - YYYY-MM-DD HHMMSS - Codename
```

- `vX.Y.Z` remains the SemVer in `src/version.py`; the badge never replaces it.
- `YYYY-MM-DD HHMMSS` is the actual Git committer date/time normalized to
  UTC, to second precision. Legacy markers with minute precision stay honest.
- The adjective derives from the full SHA; the weapon index advances with
  PATCH. Consecutive PATCH releases always change the two-word mnemonic.
  The vocabulary is finite; the full SHA and strict SemVer remain canonical.
- Dates are actual Git times, not fabricated logical timestamps. Same-second
  integrations can legitimately tie; the strictly advancing PATCH orders them.
- Reading is offline and bounded: loose and non-delta packed commit objects are
  parsed directly, with no Git subprocess, network, GUI or receiver work.
  Missing, malformed, oversized, delta-packed or unreadable provenance is
  marked `Unknown` in the badge; never invent a date, time or word. A legacy
  date-only marker does not supply a commit time, so its time is `Unknown`.
- Installed source copies carry the commit date and time in `src/.smoothcast-build`
  beside their SHA. Legacy date-only markers remain valid; no time is fabricated. Frozen distributions without embedded provenance report
  SemVer only; the Git SHA remains authoritative (`smoothcast --build-id`).

## What installed copies consume

Installed SmoothCast copies select the latest official `develop` commit
from GitHub over HTTPS; they never read the local checkout or its `develop`
folder (#1695, #3829). Test promotion and hosted regression evidence are not
installed-update prerequisites. See [details](UPDATE_ARCHITECTURE.md).
`test` is legacy CI-owned evidence; `main` stays owner-only.

## Legacy hosted regression evidence and rolling deployment (compatibility)

Every pushed develop head runs [Develop regression gate](../.github/workflows/develop-regressions.yml).
A cheap classify step checks the cumulative unqualified version history and
classifies the same range. The full Linux/macOS/Windows suite and native package qualification
run only within the scheduled qualification workflow. A per-push gate
whose cumulative unqualified range changes MAJOR or MINOR records a deferred
(non-green) deployment verdict, even if the tip is a PATCH. The protected
`test` tip discharges an earlier fully qualified transition for subsequent
PATCHes; no unqualified minor is bypassed. Routine PATCH-class pushes qualify after the
lightweight identity check plus mandatory splash readiness/room recovery contract (`python3 tests/test_portal_refresh_splash.py`, Node required; owner decision #3155), not a full regression.
An unreadable version history fails closed; an unreadable release class
requires the full gate. Link the exact SHA, issue,
tests, commands and actual results in the handover. New failures are defects, not
reasons to weaken assertions or expand skip lists. The gate checks each version
transition in the push and sanity-checks running identity against Git's committer
date. The three JUnit artefacts and `Exact-SHA regression verdict` belong only to
the tested head.
Pending, failed, cancelled, missing or stale results never qualify another SHA.
Intermediate commits require their own run before becoming release candidates.

## Legacy `test` branch and hosted qualification (#2123)

Historical/compatibility procedure only. Do not use this path to certify or initiate CI2 releases. Preserve its unique test obligations until the #7074 migration is verified.

Three branches, three owners: `develop` is free and instant, `test` is moved
only by CI, `main` is moved only by the owner.

[Qualify develop and promote test](../.github/workflows/qualify-test.yml) never
gates, delays or reverts a `develop` push:

- **Explicit serial qualification (owner 12 December 2026, #6461).**
  One qualification workflow may run at a time; admitted work is never cancelled
  by newer requests. Ordinary develop pushes, cron, and automatic PATCH stamps
  do not request full qualification. Dispatch Qualify explicitly for a manual
  test or explicit version-bump request; recovery uses the authorised recovery
  inputs and durable reservation. After the owner-directed version change is
  integrated, the owner can explicitly dispatch its strict qualification with
  `gh workflow run qualify-test.yml --ref develop -f requested_version=2.8.0 -f expected_sha=SHA`
  (replace SHA with the full integrated commit). A moved ref or mismatching
  version refuses admission; automatic per-ticket PATCH allocation never dispatches this. A later head is not automatically dispatched
  on completion, and old continuation requests are rejected. A valid pinned
  ancestor remains promotable if develop advanced. Ticket acceptance requires
  positive named-test evidence independently of promotion; bulk delivery notices
  require actual test advancement. Browser receipts use browser evidence.
  Every completed admitted non-cancelled attempt records its exact SHA, attempt,
  lane results and promotion outputs; an outcome artifact is never promotion
  authority. All existing lanes and test cases remain in full qualification.
- **Every required lane runs.** During 2.6.x preparation and 2.7.x release qualification, strict exact-SHA qualification is forced by the workflow; the baseline-relative policy below is historical/general staging context and cannot override strict mode (#4787). The cycle forces the
  regression gate above for every release class (three-OS suite, version
  history, native Linux/macOS/Windows packages and Windows MSI/Wine lifecycle) and the full
  [Verify](../.github/workflows/verify.yml) lane. A skipped or cancelled lane
  never promotes. A failed lane promotes only when its JUnit failing test ids are
  a subset of `docs/test-baseline.json` at the current `test` tip, per job
  (`scripts/ci/qualify_baseline.py`). A crash, timeout, missing lane, or failed
  job with no JUnit still blocks, as does any new failing id or a snapshot file
  that grows the baseline. The baseline only shrinks; `--strict` (dispatch input
  `strict`) restores all-green once it is empty. With no baseline at the tip the
  strict rule applies; the owner seeds it once with dispatch input
  `seed_baseline` after committing a baseline from a real run's JUnit. One-time
  seeding, from a finished qualify run `RUN` on commit `SHA`:
  `gh run download RUN -p "regressions-SHA-*" -p "verify-SHA-*" -D junit`, then
  `python3 scripts/ci/promote_test.py seed --sha SHA --run-id RUN --evidence-dir junit
  --baseline-out docs/test-baseline.json`; merge that file to `develop`, and
  dispatch Qualify with `seed_baseline` once a later snapshot contains it. After
  each promotion the promoter opens a PR to `develop` that shrinks the file to the
  promoted snapshot's failing set (never onto `test`, which stays a `develop` prefix).
- **Fast-forward promotion.** When all lanes pass, `promote_test.py` opens a
  `promote/test-<sha>` PR recording the range, journal and run evidence, then
  moves `test` to the tested commit with a non-forced ref update. GitHub records
  the PR as merged and `test` is byte-for-byte the tested commit. A tested
  commit is still promoted after `develop` has moved on.
- **Bulk ticket transition (#3697).** After a promotion the `mark` job comments
  once on every open ticket whose commits are in the promoted range (idempotent
  marker, 100 tickets per run, `promote_test.py mark --dry-run` lists who would
  be commented without writing). Each qualification's own closure
  sweep (#3766; `agent.py reconcile --close-tested --run-id`, up to 100 closures
  and 300 candidates per run) runs once
  its suites finish, against that snapshot rather than the last promoted `test`
  tip, and closes a finished ticket when its receipt's named tests passed on every
  platform in that run's exact-SHA JUnit, promoted or not. Unrelated reds do not
  hold it; tickets a new failing test touches are held (`promote_test.py held`, the
  `mark --scoped` scoping) and evidence that cannot be scoped holds all. A failing
  or skipped named test never closes a ticket.
  Ship deferrals live in the owner host's ledger, not on CI. They drain from
  hosted evidence, never local pytest: `batch_certify.py reconcile-hosted`
  discharges each deferred test file that passed (no failed case) in a completed
  hosted qualify-test or Verify run at a develop descendant; red, skipped-only and
  unreported files stay deferred and visible as UNVERIFIED. Owner, once, from a
  checkout that tracks develop:
  `python3 scripts/ci/install_batch_certify_timer.py --install` then
  `systemctl --user enable --now smoothcast-batch-certify.timer` (evidence only;
  `batch_certify.py consume` stays a manual local run).
- **Red is visible, not blocking.** A failed cycle rewrites one open
  `develop-not-promotable` issue in place; the next promotion closes it.
- **Guard rails.** A ruleset blocks deletion and non-fast-forward updates of
  `test` and limits who may move it. Never push, merge or rebase `test` by hand.
  Workflow job tokens stay read-only: only the owner token (`SC_PATCH_TOKEN`)
  passes the ruleset, so a missing or expired token stops promotion loudly.

- **Pipeline lag report (#3766).** `python3 scripts/ci/pipeline_lag.py [--json]`
  (and one `pipeline lag:` line in `agent.py board`) shows where delivery waits:
  `test` tip age, commits `develop` is ahead, last qualify run (result, duration,
  whether it promoted), changes per recent `promote/test-*` PR, oldest ready PR in
  the integration queue (flagged over 15 minutes) and pending certification
  deferrals (count, oldest, ship-UNVERIFIED). Read-only: local git, the batch
  ledger and at most three `gh` calls cached 60 s; without `gh` the GitHub rows
  read `?` and are named as unavailable.

`test` is retained as supporting evidence during retirement, not a CI2 candidate or main-integration authority. Automated evidence does not replace hardware acceptance.

Rolling deployment stages immutable trusted candidates while the current generation
stays live. New trusted stages require the exact committer date/time; missing
provenance is an error, not a reduced identity badge. Preserve current, previous,
user data and active media on staging failure. Installed activation follows the latest official develop SHA without consulting
hosted regression verdicts or test promotion (#3829). The staged tree must
pass local provenance, integrity, forward-ancestry and GUI-free runtime health
checks. The installed update button uses those same local checks before calling a
staged build ready. The detached helper repeats the checks and acknowledges
readiness before shutdown. Managed generations switch an atomic reference
and require exact-build first-paint acknowledgement; unconfirmed activation
rolls back where safe, without replacing sources beneath a live primary.
Native consecutive upgrades, rollback and active-stream qualification remain
open under #579. Native package/receiver
qualification remains separate.

## Owner-directed 2.7 release acceptance (5 December 2026, #4377)

The 2.7 release requires strict automated qualification on the exact candidate:
full Linux/Windows regressions, existing mandatory setup/artifact/media
checks on applicable platforms, real headless browser journeys (a clean, full
`major_browser_smoke.py` PASS), and simulated receiver reliability and
continuity. Missing, stale, failed or skipped applicable evidence blocks release
acceptance. Owner #4754, widened on 11 December 2026, makes native macOS regression advisory for every release (hosted macOS capacity must not block promotion); macOS setup/wheel remain mandatory, and native regression becomes required again at 2.7.1. A baseline-relative staging promotion is not a strict release pass.
Record separate dated exact-SHA evidence in `docs/release_qualification.json`
and verify with `python3 scripts/ci/release_qualification.py --strict --release 2.7.0`.
Do not infer success from a green orchestration tick or merge. Physical receiver
coverage is tracked separately in #208; missing hardware must not block 2.7.
A recorded real regression is not excused by that distinction.

Prioritise work by severity and release impact. Keep normal source integration,
local installed-update checks, staging promotion and owner-only release acceptance
distinct. Automatic buffer-protected activation follows the proven-continuity
contract in [update architecture](UPDATE_ARCHITECTURE.md); the strict hosted
release gate does not supersede #3829 for installed develop updates.

## Release freeze and incremental test evidence (historical, superseded)

The owner lifted the #4787 integration freeze after the 2.7.0 release. The former sequencing instruction below is retained only as historical context; it no longer restricts backlog selection or integration. Strict exact-SHA qualification, coordinator-only version allocation, and owner-controlled `main` promotion and publication remain in force. Never publish tags automatically.

Local `batch_certify.py` and `result_cache.py` reuse proven passing files using transitive dependency and execution-context fingerprints. #4935 adds actual collection/phase and JUnit evidence, allowing fully passing siblings of a red batch to be checkpointed. This is local incremental evidence, not a hosted strict qualification receipt. Complete hosted input-equivalence, trusted case receipts and measured reuse remain #4790 follow-up. Never turn a prior pass into a fresh exact-SHA result.

## Owner-controlled integration and publishing

1. Explicitly inspect the CI2 runner-certified candidate and its exact evidence;
   use owner-authorised runner `promote.py` for MINOR and reconcile any differences
   with main using protected-branch rules. A legacy `test` tip is not sufficient.
2. **Manually** merge/update `main` through an authorised owner action.
   Never bypass branch protection, force-push or enable automatic promotion.
3. If and only if the owner requests a published release, inspect and tag the
   intended main commit and invoke the separate Release SmoothCast workflow.
   Signing and native package/receiver qualification remain independent gates.
4. The workflows only ever create a **draft** release (#9226): the sdist, wheel
   and `SHA256SUMS` from Release SmoothCast, then the native packages and their
   `.sha256` files from Package SmoothCast release tag. Notes come from
   `docs/release/vMAJOR.MINOR-notes.md` when present. The owner reads the draft,
   checks the notes against what was verified, and publishes it.

### From `promote.py --apply` to a published release

Only the owner does this. 2.9.0 is the example. `promote.py` pushes the tag before
`main` contains its commit, so the two workflow runs started by the tag **fail. That is
expected**; the steps below replace them. The draft's text comes from the tagged commit, so
notes changed after the tag are not in it.

1. Publish the tag, then merge the release PR (`release/v2.9.0` into `develop`). The PR's own
   first check is always red: the gate also needs a one-use value that lives for two minutes, so
   it cannot be merged by button. `admit_release.py` sets that value, runs the check again,
   merges with a merge commit and removes the value. Nothing else may enter `develop` in
   between, so stop the coordinator first:

   ```sh
   systemctl --user stop smoothcast-integration.service
   (cd ~/Repos/smoothcast-runner && python3 promote.py --apply)
   cd ~/Repos/smoothcast && git switch develop && git pull --ff-only
   python3 scripts/ci/admit_release.py --tag v2.9.0            # changes nothing; must not say "refused"
   python3 scripts/ci/admit_release.py --tag v2.9.0 --apply    # about a minute; ends "is merged"
   systemctl --user start smoothcast-integration.service
   ```

   Always start the coordinator again, also after a failure. `gh variable list` must not show
   `SC_RELEASE_ADMISSION` afterwards; if it does, `gh variable delete SC_RELEASE_ADMISSION`.
2. Put the tagged commit into `main`, also with a **merge commit**. A squash or rebase
   makes a different commit, and the workflows refuse it. A temporary branch at the tagged
   commit avoids losing the runner's candidate branch, because GitHub deletes merged branches:

   ```sh
   git fetch origin --tags
   SHA="$(git rev-parse 'v2.9.0^{commit}')"
   git push origin "$SHA:refs/heads/to-main-v2.9.0"
   gh pr create --base main --head to-main-v2.9.0 --title "SmoothCast 2.9.0" --body "Release 2.9.0"
   gh pr merge to-main-v2.9.0 --merge     # or press "Merge" on GitHub; main accepts only the owner,
                                          # so if gh names the branch policy, add --admin
   ```

   `main` must contain the commit before step 3. This prints `ready` when it does:

   ```sh
   git fetch origin && git merge-base --is-ancestor "$SHA" origin/main && echo ready
   ```
3. Create the draft, once, and wait for a green run:
   `gh workflow run release.yml --ref main -f tag=v2.9.0 -f publish=true`
4. Attach the packages, and wait for a green run (about an hour):
   `gh workflow run package-release.yml --ref develop -f tag=v2.9.0`
   It builds the Windows, Linux and macOS files. The three DEBs are the ones that
   `native-installer-candidate.yml` already tested from this commit.
5. Check that every expected file is attached. This changes nothing, lists the 19 files
   when all are there, and otherwise names what is missing:
   `python3 scripts/ci/attach_release_installers.py check --tag v2.9.0`
6. Download them and check every checksum. Each line must end in `OK`:

   ```sh
   gh release download v2.9.0 --dir ~/smoothcast-2.9.0 && cd ~/smoothcast-2.9.0
   sha256sum -c SHA256SUMS *.sha256
   ```
7. Read the draft's text against what was tested, then publish it on the GitHub release page.

The expected files for 2.9.0. Each one except the first three also has a `.sha256` file:

| File | For |
| --- | --- |
| `smoothcast-2.9.0-py3-none-any.whl` | Python 3.10+ |
| `smoothcast-2.9.0.tar.gz` | Source |
| `SHA256SUMS` | Checksums of the two files above |
| `SmoothCast-2.9.0-x64.msi` | Windows x64 |
| `smoothcast_2.9.0_debian-13_amd64.deb` | Debian 13 |
| `smoothcast_2.9.0_ubuntu-26.04_amd64.deb` | Ubuntu 26.04 |
| `smoothcast_2.9.0_ubuntu-24.04_amd64.deb` | Ubuntu 24.04 |
| `smoothcast-linux.tar.gz` | Linux archive |
| `smoothcast-darwin.tar.gz` | macOS archive |
| `smoothcast-macos.dmg` | macOS disk image |
| `smoothcast-macos-ffmpeg-source.tar.gz` | Source code of the FFmpeg inside the macOS app |

If develop moved before step 1 finished, `admit_release.py` refuses the PR for good. Never
force-push it or move the tag. With the coordinator still stopped, rebuild it on the new develop:

```sh
git fetch origin develop --tags && BASE="$(git rev-parse origin/develop)"
python3 scripts/ci/reconstruct_release.py --base "$BASE" --candidate "$(git rev-parse 'v2.9.0^{commit}')" \
  --tag-object "$(git rev-parse v2.9.0)" --branch "release/v2.9.0-reconcile-$BASE"    # prints "head"
git push origin "<head>:refs/heads/release/v2.9.0-reconcile-$BASE"
gh pr create --base develop --head "release/v2.9.0-reconcile-$BASE" --title "Release 2.9.0, rebuilt" --body "Release 2.9.0"
```

Close the old PR and run both `admit_release.py` commands again. The Runner confirms a rebuilt PR by
itself once it is merged: it checks the same tag and commit and records the new branch in its receipt.

If step 4 fails:

- **The DEBs are missing or expired** (GitHub keeps them for 30 days). Build and test them
  again from the same commit, then repeat step 4. Step 1 must be done first:
  `gh workflow run native-installer-candidate.yml --ref develop -f source_sha="$SHA"`
- **An upload stopped part-way.** Use "Re-run failed jobs" on that run. It keeps the same
  files, skips those already attached and adds the rest.
- **The draft already has a file with other bytes.** Nothing is replaced. Use "Re-run failed
  jobs" on the run that attached it, or delete the draft (not the tag) and go back to step 3.

Historical helpers (`scripts/ci/promote_release.py`) are not scheduled by
the current Verify workflow. `sync-main.yml` is manual-dispatch only and
must not be triggered by agents unless explicitly requested.

For active agent coordination see [workflow](agents/workflow.md). For the
uncompleted P0 transactional updater see [#579](https://github.com/gmanldn/smoothcast/issues/579).

### Lightweight deployment identity gate

Every candidate develop tip must advance exactly one release relative to its
first parent, inherit the PR's exact version file at merge, and have a
non-regressing committer timestamp. An unchanged-version integration cannot
receive a successful deployment verdict, even if the PR was merged by an old
client. This check applies to the integrated tip, not private source commits
or historical pre-policy integrations. PATCH qualification does not wait for
the full test suite. A subsequent valid versioned integration can qualify
without rewriting old history. The required pre-merge GitHub status rule
remains necessary to prevent invalid integration in the first place.

## Mandatory single-writer integration lane (#2075, #3910)

The long-term queue separates parallel source work from serial version
allocation. The durable queue is open same-repository ticket PRs labelled
`sc-integration-ready`, not a transient workflow event. A label is an explicit
handoff of the ticket branch to the designated integration coordinator. The
author must stop shipping that branch and disable any existing auto-merge
request first. Never label somebody else's live work without their agreement.
Owner-driven release PRs and fork PRs are excluded.

### Install on a new development PC

The coordinator is optional engineering infrastructure, not a customer
dependency. Run it on a trusted Linux machine with systemd, Python 3.10+,
Git 2.38+ and GitHub CLI. One always-on host is normally sufficient;
additional trusted Linux hosts may stand by under the distributed lease.
macOS and Windows developers can submit queued PRs to the same coordinator
without installing a local service. Native boot-service support is Linux only.

For Debian/Ubuntu, as the ordinary developer account:

```sh
sudo apt install git gh python3
gh auth login --hostname github.com --git-protocol https --web
mkdir -p ~/Repos
git clone --branch develop https://github.com/gmanldn/smoothcast.git ~/Repos/smoothcast
cd ~/Repos/smoothcast
python3 scripts/ci/install_integration_service.py
```

If the clone already exists, refresh its clean develop checkout with
`git pull --ff-only origin develop` instead of cloning again. Never reset
a dirty or divergent checkout. The installer creates a separate coordinator
clone, enables the user service, and ensures user lingering so it starts at
boot without a terminal or login. If policy prevents enabling lingering,
run `sudo loginctl enable-linger "$USER"` as the service owner and rerun
the installer. Never run the installer as root. The service does not open
a GUI, start an AI agent or copy credentials. Output goes only to the
system journal; startup failures retry after 60 seconds.

Verify after installation and again after reboot:

```sh
loginctl show-user "$USER" --property=Linger --value
systemctl --user is-enabled smoothcast-integration.service
systemctl --user is-active smoothcast-integration.service
journalctl --user -u smoothcast-integration.service -n 30 --no-pager
systemd-run --user --wait --pipe --collect /usr/bin/env GH_PROMPT_DISABLED=1 gh api --hostname github.com repos/gmanldn/smoothcast --jq '.permissions.push'
```

Expected: `yes`, `enabled`, `active`, and `true` for the permission
probe. An active service can be a standby or waiting for checks; inspect
the journal and queue, not just process state. Credentials available only
in an interactive shell or locked desktop keyring may not be available
before login. Resolve authentication for the ordinary user; never put a
token in the unit, repo or journal. An unavailable credential fails closed.
On upgrade, rerun the installer from current develop to refresh the copied
launcher and unit, and restart the service. To disable automatic startup:
`systemctl --user disable --now smoothcast-integration.service`.
Do not disable user lingering if other user services depend on it.

On each agent-only PC, use the ordinary ticket workflow; no queue enrollment
or environment setting is required. No second coordinator is needed.

### Manual queue operation

Run from one trusted, dedicated, clean SmoothCast coordinator clone (Git 2.38+
and authenticated GitHub CLI), using the current develop implementation:

```sh
gh label create sc-integration-ready --description "Explicit handoff to the serial integration worker" --color 1D76DB
# Review the PR, confirm no active owner is writing it, then opt in:
gh pr edit PR_NUMBER --add-label sc-integration-ready
python3 scripts/ci/integration_queue.py
python3 scripts/ci/integration_queue.py --apply --watch
```

The default is a dry run (creates only local, unreferenced Git objects). The
worker processes bounded batches oldest first and locks the common Git directory
so overlapping workers in one clone cannot allocate concurrently.

Any machine may run the coordinator (#2313). `--apply` first takes a short
cross-machine lease, a commit on `refs/sc-integration/lease` replaced with a
compare-and-swap push (`--force-with-lease` against the exact previous value),
so exactly one machine writes while the others stay on standby. The holder renews
the lease every sweep, at each PR and immediately before publishing a branch
or requesting a merge (120 s TTL). If renewal fails or leaves insufficient time
for the next mutation, the entire sweep stops; no further PR is processed.
The holder releases its lease on exit and a crashed holder is replaced after
expiry. The lease is advisory across the merge API; global safety still depends
on strict server-side freshness checks and the exact-head fence.

The worker is resource-aware: it runs at `nice 10`, initially skips a sweep (and backs off)
while available memory is under 768 MiB or load per CPU is above 3.0. CPU-only
stand-down is capped at 60 seconds; memory stand-down at 120 seconds. A calm
interval of 60 seconds re-arms these caps, not an empty queue. The temporary
disk gate (under 1 GiB free) is never overridden. Pressure is rechecked between
tickets; the bounded memory/CPU override is logged, not a guarantee of safe memory headroom. It polls every 5 s while PRs are queued,
backing off to 60 s with jitter when idle. It only moves Git objects and calls
`gh`; it never runs candidate code.
For #5743, the coordinator emits `integration-stage` lines with PR number, full
candidate SHA, stage (`prepare`, `publication`, `identity`, `merge`), monotonic
elapsed milliseconds and observed outcome. Durations are per attempt, not whole
PR lifetime: preparation includes admission, Git refresh and candidate build;
publication includes candidate visibility readback; identity includes remote
polling, advisory test-impact/Granite reviews and wait work; merge includes
eligibility retries and confirmation. Pending attempts must not be added as
independent completed PRs. The identity duration is not the hosted job execution
duration; correlate with GitHub event/runner logs for that breakdown. Exceptions
can leave the last stage unreported.
No extra network queries or merge authority are introduced by these lines.

The worker never checks out or executes candidate code. It merges source
trees using Git objects, drops only an exactly verified generated allocation
tail, preserves original source ancestry, generates the next PATCH from the
current develop tip and validates it. Publication uses the exact old head
as a force-with-lease fence, then normal PR merge rules. It waits at a
prepared head while merge eligibility is pending and skips genuine conflicts.
A refused merge with a definitive terminal failure among required checks
on the unchanged candidate is reported and preserved; the sweep may process
the next ticket. Pending, missing, ambiguous or unreadable check status
retains the current waiting behaviour. No check is waived and the failed PR
keeps its label and head during that sweep; its next attempt is revalidated.
There is no direct develop push, admin merge or automatic main promotion.

Native agents submit with
`python3 scripts/agent.py ship --message "fix: concrete result"`. The agent
performs its existing source checks, journals the exact source SHA before
pushing, creates or recovers its PR, journals the PR number, and labels it
for the coordinator. No agent-side PATCH or independent auto-merge is
requested. Exit 7 means delivery remains pending, not that the slice failed;
rerun ordinary `ship` or `finish` in the same worktree to reconcile it.
Recovery verifies the exact merged PR and source ancestry, fast-forwards
only the private worktree, and records the integrated SHA. Source-only
checks are not evidence that the integrated tree has passed tests.

Classic shipment is retired. Old allocated PRs and receipts require explicit
coordinator handoff after disabling independent auto-merge. Preserve source
and receipts; never recreate a competing allocation. Service activation and
strict server-side branch rules remain required.

Research: [GitHub merge queues](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue),
[Git explicit force-with-lease](https://git-scm.com/docs/git-push),
[Actions concurrency](https://docs.github.com/en/actions/concepts/workflows-and-actions/concurrency).
A native merge queue does not itself regenerate application version files;
using a durable PR queue avoids losing work when transient pending runs coalesce.

## Required integration identity

The PR identity check requires current develop ancestry, an exact source-bound
PATCH and a non-regressing committer timestamp; the owner enables
**Fresh develop and release identity** as a strict required check with no
ordinary bypass. Independently, the coordinator waits for a successful exact-head
`pr-identity.yml` pull-request workflow run before requesting a merge. Missing,
pending or unreadable evidence retains the allocated candidate; terminal red
preserves the branch. This client-side fence is defence in depth, not a substitute
for server-side enforcement against other writers. Full SHA is immutable identity, and ties within one UTC second
are ordered by the strictly increasing PATCH.

MINOR and MAJOR remain owner-directed. Exact-SHA CI results qualify release candidates, not installed develop updates;
they do not retroactively gate integration. Agents never push to `develop` or
`main`, tag, publish, force-update another branch, or rewrite a colleague's
ticket branch. `ship` may use `--force-with-lease` only on its own ticket branch
when rebasing an open PR onto current `develop`.

### Coordinator runtime refresh

An installed Linux coordinator checks for changes to its trusted runtime
helpers at sweep boundaries. While idle it probes the remote tip every two
minutes. Product-only changes do not cause a restart. When a runtime helper
changes, the coordinator exits cleanly, releases its lease, and the existing
systemd restart policy loads the current develop implementation. It does not
check out PR code or interrupt an active merge. Transient probe failures defer
refresh without authorising any unverified merge.

Existing installations must rerun `python3 scripts/ci/install_integration_service.py`
once from the updated public checkout to enable this behaviour. Changes to the
installer or unit itself still require reinstalling; manual and dry-run
coordinators do not self-restart.

### Mandatory queue use (#3910)

Every ticket shipment uses the serial queue even when the coordinator is
unreachable or undiscovered. Neither environment variables nor legacy
flags permit an independent allocation. Only the coordinator may mutate
handed-off branches under its live lease and exact-head fences. Recover
pending legacy allocations explicitly; never silently discard them. Restart
the coordinator to drain pending work.

If the coordinator stands down on `temp disk below 1024 MiB`, its message names the three largest entries of the temp dir. The owner runs `python3 scripts/agent.py tmp-clean` (a dry run that lists idle, unheld `pytest-of-<user>/pytest-N`, `sc-e2e-*` and `sc-base-*` dirs of the current user) and then `--apply` to remove them; nothing else is ever touched. Test runs, `process_budget` children and headless sandboxes use a disk-backed temp base (`SMOOTHCAST_TMPDIR`, default `~/.cache/smoothcast/tmp`, 0700; unchanged on CI; `SMOOTHCAST_TMPDIR=` opts out), and the coordinator's disk gate measures that base and reports root-disk headroom; `tmp-clean` scans it and `/tmp`. Pytest keeps `tmp_path` only for failed tests (`tmp_path_retention_policy = "failed"`), so green runs leave nothing behind.
