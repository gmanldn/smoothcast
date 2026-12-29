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

`scripts/ci/rolling_installers.py` turns one run's packages and reports into a manifest with the
version, commit, size, SHA-256 and lifecycle steps of all four. If a package, checksum or passed
step is missing or belongs to another commit, there is no manifest.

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

## Release-blocking acceptance still required

- A passed run of the dispatch above for the final commit.
- Durable downloads with an atomic latest-qualified manifest, built but off until the owner acts.
- Recovery of missed and failed builds, and release admission that requires this evidence.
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
