# Release qualification dashboard

[GitHub Issues](ISSUES.md) remain the only backlog. The qualification dashboard
is **evidence per release and commit**, not another task list. It does not run
or claim a GUI/device test; a missing entry means **PENDING**, never passing.

CI promotes exact qualified develop commits to `test`; only the owner may integrate the reviewed test candidate into `main`. No automatic publication. See [release flow](RELEASE_FLOW.md).

## Use

From the repository root, with no GTK, FFmpeg or receiver required:

```sh
python3 scripts/ci/release_qualification.py
python3 scripts/ci/release_qualification.py --strict
python3 scripts/ci/release_qualification.py --output /tmp/smoothcast-qualification.md
```

The default release comes from `src/version.py` (read as source without execution).
The dashboard intentionally begins **NOT QUALIFIED** until somebody records
traceable evidence. To start collecting checks for a release at a frozen Git
commit:

```sh
python3 scripts/ci/release_qualification.py --init \
  --release 1.2.3 --sha "$(git rev-parse HEAD)"
```

Replace `1.2.3` with the release being qualified. This **refuses to overwrite**
an existing entry. The `docs/release_qualification.json` file is versioned
in Git. It starts empty to avoid inventing historical qualification results.
Add individual check objects under `releases["1.2.3"]["checks"]`:

```json
{
  "portable-python-310": {
    "status": "pass",
    "evidence": "https://github.com/gmanldn/smoothcast/actions/runs/123",
    "checked_at": "2026-11-19T10:00:00Z",
    "commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  },
  "cast-chromecast": {
    "status": "fail",
    "evidence": "https://github.com/gmanldn/smoothcast/issues/42",
    "checked_at": "2026-11-19T10:00:00Z",
    "commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "device_model": "Chromecast 3",
    "notes": "Start succeeded; seeking failed on the receiver"
  }
}
```

The 40-character example SHA must be replaced by the **actual exact tested
commit**, matching the release entry; a mismatch is reported **STALE**, not
passed. `pass` or `fail` requires dated HTTPS evidence; physical-device checks
also require a model and notes. Optional unsupported hardware may be set to
`{"status":"unsupported","notes":"reason"}`; required checks cannot be
marked unsupported. Unknown keys or invalid evidence cause an error rather than
an optimistically green dashboard.

**Browser journeys (#2423, #4377):** mandatory for the 2.7 series as well as qualifying MAJOR transitions; an unreadable comparison ref fails closed. Its `pass` needs the usual exact commit and
dated HTTPS evidence, and `notes` must quote the clean-run line
`major-browser-smoke: PASS sha=<commit>` from `scripts/ci/major_browser_smoke.py`;
an UNQUALIFIED or FAIL run never qualifies.

**Native installers (#10361):** from 2.9.0 the four `installer-*` checks are mandatory. Each
`pass` needs `notes` quoting `rolling-installers: PASS sha=<commit>`, printed by
`scripts/ci/rolling_installers.py admit` for that commit's
[four-target run of the exact commit](release/rolling-native-installers.md).

To record a known issue separately from check status:

```json
{"summary": "Seek fails on model X", "status": "open", "issue": "https://github.com/gmanldn/smoothcast/issues/8"}
```

Put this in the release's `known_failures` array; change `status` to
`resolved` only with real closure evidence in the linked issue.

## Gates and coverage

For 2.7.0, mandatory software evidence includes Python 3.10/3.13 portable CI, native Linux/Windows regression suites, all applicable setup and installed-wheel checks, FFmpeg/media integration, browser journeys, headless fake-receiver reliability and continuity. Owner #4754 makes native macOS regression advisory only during 2.6.x preparation and exact 2.7.0; setup/wheel remain required, and the native regression gate returns at 2.7.1. Missing physical hardware does not block 2.7.0 (#4377); record actual observed failures and track interoperability separately. GTK is no longer a runtime or release requirement.

Use the [qualification workflow](https://github.com/gmanldn/smoothcast/actions/workflows/qualify-test.yml) and [Verify workflow](https://github.com/gmanldn/smoothcast/actions/workflows/verify.yml). Do not count skipped, cancelled, stale or missing mandatory evidence as passed. Fake receivers prove simulated scenarios only; real device tests require explicitly consented equipment.

## Tests

`python3 -m pytest -q tests/test_release_qualification.py` verifies missing,
stale, erroneous, unsupported, failing and fully evidenced states. Normal
CI's `python3 -m pytest -q tests` discovers these regressions without opening
GTK or touching the LAN. A release cannot be signed off by this dashboard
until external evidence is entered.
