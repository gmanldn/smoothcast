# SmoothCast Windows installer (WiX v6)

`Product.wxs` is the hand-written per-user package. `Payload.wxs` is generated
into the ignored `build/msi/` from the verified payload manifest (#528).
`python scripts/build_windows_msi.py` does the whole job (#534): it verifies
the payload, generates the fragment, runs WiX v6, reads the MSI back and writes
`dist/SmoothCast-<version>-x64.msi` with an adjacent `.sha256`. See
[docs/PACKAGING.md](../../docs/PACKAGING.md#windows-msi-build-issue-534).

Build inputs passed to `wix build -arch x64 -d ...`:

| Variable | Source |
|---|---|
| `ProductVersion` | `scripts/packaging/wix_payload.py` `msi_version()` of `src/version.py` (three fields, 255.255.65535) |
| `Manufacturer` | the owner-approved publisher name; the test build defaults to `SmoothCast` |
| `PayloadDir` | the verified `dist/SmoothCast` folder |
| `IconFile` | `build/pyinstaller/icons/SmoothCast.ico` |
| `SourceRevision` | the verified Git commit, embedded as `SMOOTHCAST_SOURCE_REVISION` |

Rules this package keeps (checked by `tests/test_windows_msi_authoring.py` and
`tests/test_build_windows_msi.py`):

- Per-user install to `%LOCALAPPDATA%\Programs\smoothcast`; nothing under Program
  Files or `HKLM`, no services, firewall rules, scheduled tasks or autostart.
- No custom actions and no downloads: it installs only files already in the MSI.
- `UpgradeCode` is permanent. Component ids and GUIDs come from each file's path
  (`uuid5`), so an unchanged path keeps the same component across releases.
- A new release must have a new `ProductVersion`; never ship two payloads under one.
- The builder decompiles the finished MSI and compares the complete target path
  list below `INSTALLFOLDER` with the verified manifest, alongside the file
  count, product identity, version and source revision.

## Upgrade, repair and uninstall (design contract, #532)

Authored behaviour is checked statically by the tests above. Running it on
Windows Installer is still **UNVERIFIED** until the native lifecycle automation
in #535 records results.

- **Upgrade:** one major upgrade with the permanent `UpgradeCode`; the old
  version is removed inside the install transaction. A downgrade is refused with
  a readable message, and an equal `ProductVersion` is not treated as an upgrade.
- **Your data stays put:** preferences, logs, cache, playlists, libraries and
  media live in your user profile, outside the install folder. Upgrade, repair
  and uninstall do not remove them, and uninstall never deletes folders you
  chose.
- **Repair:** `msiexec /fa <SmoothCast.msi>` restores deleted application files
  and the shortcut and leaves your settings alone.
- **Return codes:** `0` is success. `3010` means a restart is needed to finish
  and must not be reported as plain success. Any other nonzero code is a failure
  and Windows Installer rolls the install back to the previous working version.
- **While SmoothCast is running:** close it first. If an installed file is
  still open, Windows Installer's Restart Manager shuts down the process that
  holds it and the install, upgrade or uninstall then finishes in one pass
  (verified on Windows with a held-open payload file: exit `0`, product
  unregistered, the next install byte-exact; `msi_adverse_matrix.py`). It does
  not restart the app, and it ends a running cast, so an update in the middle of
  playback stops that playback. The MSI authors no custom action that could ask
  first. Deferring to a reboot instead (`MSIRESTARTMANAGERCONTROL=Disable`) was
  not chosen because the install would then not finish in one pass.
  Owner decision, 3 Dec 2026: a bounce is acceptable, because the mesh keeps the
  rest of the network up while this node restarts; the one-pass behaviour stays.
- **Uninstall** removes only application files, the Start Menu shortcut and the
  product registration. Uninstalling twice reports that the product is not
  installed instead of failing partway.
- **Source installs are separate:** the developer install from
  `setup/winsetup.bat` is never changed or migrated. Both can exist, which may
  show two Start Menu entries; remove each with its own method.
- **Scope:** per-user only. A per-machine MSI is a different Windows Installer
  context and is not an upgrade of this one. An all-users request (`ALLUSERS`)
  and an install by the SYSTEM account are refused with a message before
  anything changes; repair and removal of an existing install stay allowed.
- **Damaged earlier copy:** every install and repair rewrites all files
  (`REINSTALLMODE=amus`), and each SmoothCast subfolder (`_internal`, `ffmpeg`
  and below) is emptied of files before the payload is copied and again on
  removal. A stale DLL, a half-deleted folder or a file another tool modified
  cannot survive a "successful" install. The install root itself is never
  swept, because `INSTALLFOLDER` can be pointed at a folder holding your files.
  A stale *subfolder* the payload does not know is left alone.
- **Adverse-condition evidence:** `scripts/ci/msi_adverse_matrix.py` runs the
  exact MSI on a hosted Windows worker over a damaged unregistered copy, through
  a default repair (`/fomus`) after damage, through uninstall with files the app
  created, and against a refused `ALLUSERS=1` install.
- **Standard users:** CI installs, runs and uninstalls the MSI as a non-administrator
  whose account name is non-ASCII (`msi_standard_user.py`). It sets the Windows Installer
  `DisableMSI` policy to 0 first, because the hosted Windows Server image ships 1
  ("managed apps only"), which rejects unmanaged MSIs with error 1625. Windows 10/11 default
  to 0; a Server install or a locked-down machine with `DisableMSI=1` will refuse a
  standard user. UNVERIFIED on physical Windows client hardware.

The build script is the only supported builder; it never signs or publishes.
The Windows lifecycle job reads the manifest from the checksummed frozen
payload archive, then compares every installed file path, size and SHA-256
after both install and repair. Portable tests cover this comparison; the exact
MSI still needs a fresh Windows workflow run for evidence. A hosted CI pass
does not prove installation as a fresh standard non-admin user without UAC;
that remains separate from the installer's `perUser` authoring and needs an
explicit standard-user run. Signing (#536), repair and uninstall testing on
Windows (#532, #535, #537), and FFmpeg payload provenance and notices (#529)
remain separate release gates. The MSI is an unsigned test artefact until
signed release qualification records otherwise.
