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

## Release-blocking acceptance still required

- Durable immutable version/SHA/target artifacts, including both Ubuntu LTS
  variants when qualified; checksums, sizes and lifecycle evidence.
- A durable latest-qualified download manifest, advanced atomically only after
  identity, integrity and native validation. Never regress or replace a
  same-version package with different provenance. Preserve previous good files.
- Reconcile missed pushes and failed builds with bounded retry, report packaging
  lag, and reject stale/missing native evidence during owner release admission.
- Native A-to-B upgrades, repair, removal, settings retention and negative
  rollback scenarios; actual exact-SHA build receipts plus CI2 qualification.
- Explicit stable versus rolling channels. No automatic main/tag publication,
  silent APT enrolment or source updates to package-owned files.

Until those are implemented and proven, #10361 stays open. No claim of native
success follows from a green static scheduling test.

## Download and verify test artifacts

Use the Actions run's artifact links; check the version, exact source SHA and
SHA-256 sidecar before installation. Debian/Ubuntu: extract the matching target artifact and run
`sha256sum -c *.deb.sha256`, then `sudo apt install ./smoothcast_<version>_amd64.deb`.
Windows: extract the MSI and checksum, verify with PowerShell
`Get-FileHash -Algorithm SHA256 <file.msi>`, compare the digest, then run the MSI.
Unsigned packages can produce OS warnings; do not disable platform protections.
The initial workflow does not enrol an update feed or promise a permanent URL.
