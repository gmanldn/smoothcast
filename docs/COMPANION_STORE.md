# SmoothCast Companion — Chrome Web Store preparation

Owner-approved distribution policy: #7988. Engineering: #7989.
Developer registration, payment and submission: #7990.

## Build a candidate

From a reviewed checkout:

```sh
python3 -m pytest -q tests/test_companion_store_package.py
python3 scripts/build_companion_store.py --output /tmp/smoothcast-companion-store
```

Use an empty candidate output directory for each reviewed release. The builder
reads the canonical extension source from `sender_companion_files.files()`;
it does not copy a user's unpacked extension or local configuration.
The ZIP has `manifest.json` at its root, contains exactly the eight expected
extension files, and uses fixed metadata and sorted, uncompressed entries
for deterministic packaging of identical input bytes. The accompanying
JSON receipt records the extension version, the ZIP SHA-256 and every member
SHA-256. Retain both with the exact reviewed commit and test evidence.
This is a content receipt, not a signature or independent security review.

The builder rejects privilege, manifest-entrypoint or inventory drift.
Changes that require additional privileges or new files must be reviewed
and the policy and tests updated deliberately. The current optional HTTP/S
host patterns support user-authorised per-origin pairing and embedded players;
they are not granted automatically. The existing unpacked development ZIP
and its installation behaviour are unchanged by this preparation.

## Independent host and extension versions

The authenticated sender session endpoint always retains its baseline CSRF
response. Hosts with source-level support additionally advertise
`sender_features: ["levels_v1"]`. Companion 1.1.2 or later sends optional
levels only when that exact capability is advertised; missing or malformed
feature data falls back to the baseline metadata report. A new binding,
worker restart or renewed authentication re-negotiates support. Older
extensions can ignore the additional session field. This negotiation never
grants new receiver commands, permissions or consent. It does not promise
continuous metadata through a browser extension reload; the underlying
cast must not be stopped for a metadata failure.

## Publisher handoff (not yet published)

- Confirm the actual extension version is strictly newer than any previously
  uploaded version. Never reuse a store version for different source bytes.
- Review the actual generated ZIP, privacy disclosures, listing assets,
  protocol compatibility and browser/permission regression evidence.
- Use the owner-controlled Chrome Web Store account to upload the reviewed
  ZIP and select unlisted distribution. Keep credentials out of the repository,
  build receipt and CI logs. This tool performs no submission or publication.
- Complete Google's review and verify clean Chrome installation without
  Developer Mode on Windows, macOS and Linux; test Edge separately.
- Configure the official listing link in SmoothCast only after it resolves.
  Set `sender_companion_files.WEB_STORE_ID` to the verified extension ID only
  after approval. The guide constructs the official link from the ID and
  rejects malformed values; until then it shows an unavailable state and
  manual identification fallback. The developer setup is in a collapsed,
  separately labelled disclosure and is not recommended to customers.

See [the draft privacy policy and disclosure checklist](COMPANION_PRIVACY_DRAFT.md)
for the current data-flow review (#8030). It needs owner review, contact details
and a publicly accessible policy URL before submission.

Still required: approved and published privacy policy, listing materials,
verified production installation UX, release-version ratchet against the actual store,
compatibility and update/rollback verification, and approved publication.
Developer registration is an external blocker only for the publishing step.
