# Rolling native installer availability — 2.9 must ship (#10361)

The owner requires a maintained Windows x64 MSI and Debian 13 amd64 DEB whenever
the canonical version advances. Ubuntu LTS variants require distinct native
builds and reviewed dependency contracts. This is a P0 release blocker, not
permission to move main or tag a release automatically.

## Initial scheduling implementation

The rolling-native-installers workflow requests Windows, Debian and separate Ubuntu 26.04 and 24.04 builds
on integrated develop changes to src/version.py, or a manual dispatch from
develop. The caller pins the event SHA; the existing Windows workflow runs only
Windows lanes and the reusable Debian workflow retains the exact-SHA checks,
reviewed default dependencies, native lifecycle smoke and SHA-specific artifact.
Ubuntu 26.04 is the primary Ubuntu target (#8400). Each Ubuntu lane uses the
matching native hosted OS, validates release and architecture before building,
and runs the existing non-root APT lifecycle. Target-specific glibc floors
(2.43 on 26.04; 2.39 on 24.04) are provisional test dependency baselines, not
a completed linkage audit. Ubuntu artifact names include target and exact SHA;
never swap DEBs between distributions even if the filenames match.
The concurrency group keeps the active run and coalesces pending runs. Manual
dispatch can recover a missed event. Existing packaging and CI2 lanes are
preserved. These are unsigned expiring test artifacts, not public stable
downloads or CI2 qualification.

## Native lifecycle and the qualified manifest

Every DEB lane runs `scripts/ci/deb_lifecycle.py` on its disposable worker: install, headless
start, upgrade from an older package, refused downgrade, a failed upgrade that must keep the
working version, repair of damaged files, removal, and a settings file that must survive all of
it. The older and the broken package are repacked from the candidate and never uploaded. The
Windows lanes cover the same ground with the MSI reports.

The `qualify` job then builds `latest-qualified.json` with `scripts/ci/rolling_installers.py`.
It holds the version, commit, size, SHA-256 and lifecycle steps of all four packages. If a
package, checksum or passed step is missing or belongs to another commit, there is no manifest.
Each run keeps it as the `rolling-installer-manifest-<sha>` artifact for 90 days.

## Test one exact commit on all four targets

Use this for the final 2.9 commit:

```sh
gh workflow run native-installer-candidate.yml --ref develop -f source_sha=<full commit SHA>
```

The commit must be on develop, or be the head of its own `candidates/v<version>-<sha8>` branch
(the rule Verify uses for an untagged candidate). Anything else is refused before it is built.
The run builds, installs, upgrades, repairs and removes all four packages, and has passed only if
its `qualify` job is green. That job prints `rolling-installers: PASS sha=<commit>` and keeps
`installer-evidence.json` for 90 days. The run is read-only, cannot publish, and its evidence is
refused as a rolling manifest.

The three DEBs of that run are also the ones attached to the draft release, under names that
state the target; see [the owner's release steps](../RELEASE_FLOW.md#from-promotepy---apply-to-a-published-release).

## Publication: built, but switched off

The `publish` job is skipped, and `scripts/ci/publish_rolling_installers.py` exits before its
first request, until the variable below is set. Without the pre-release it refuses to write.
The owner switches it on by doing both of these:

1. Create a published pre-release with the tag `rolling-unsigned` and a title containing
   "unsigned". Its description is replaced by the download page.
2. Set the repository variable `ROLLING_INSTALLERS_PUBLISH` to `enabled`.

Agents must do neither. To switch publication off, delete the variable; published files stay.

When on, packages are uploaded first under names that are never reused for other bytes. The
manifest is the pre-release description and changes in one request, so readers see the whole
old version or the whole new one. An older run finishing late changes nothing, and the same
version from another commit is refused. A failed newer build is shown above the last good
packages. The newest 100 versions are kept, because GitHub limits a release to 1,000 files.

There are two channels. **Rolling** is this unsigned pre-release: it never updates itself, adds
no APT source and is not a stable release. **Stable** releases remain owner-only.

## Missed and failed builds

`rolling-native-reconcile.yml` runs hourly. If the newest version has no build it starts one. If
its build failed it re-runs the failed part, waiting at least 15 and then 30 minutes. After three
attempts it stops and fails, naming the run a person must look at. Older versions are not retried.

## Release-blocking acceptance still required

- A passed run of the exact-commit dispatch above for the final commit.
- Publication switched on by the owner, and one published version checked by download.
- The four `installer-*` results recorded for the final commit in the
  [release qualification](../RELEASE_QUALIFICATION.md), which refuses 2.9.0 without them.
- An audit of each DEB's library dependencies; the Ubuntu lists are still provisional.

Until those are proven, #10361 stays open. A green unit test is not native success.

## Download and verify test artifacts

Use the Actions run's artifact links; check the version, exact source SHA and
SHA-256 sidecar before installation. Debian/Ubuntu: extract the matching target artifact and run
`sha256sum -c *.deb.sha256`, then `sudo apt install ./smoothcast_<version>_amd64.deb`.
Windows: extract the MSI and checksum, verify with PowerShell
`Get-FileHash -Algorithm SHA256 <file.msi>`, compare the digest, then run the MSI.
Unsigned packages can produce OS warnings; do not disable platform protections.
The initial workflow does not enrol an update feed or promise a permanent URL.
