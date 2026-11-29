# Exact-head regression diagnostic

`python3 scripts/ci/head_verdict.py` reads the current `develop` SHA and its
GitHub Actions runs. A green result requires the push-triggered **Develop
regression gate** at that exact SHA, a successful `Exact-SHA regression
verdict` job, and every other observed push workflow for that SHA to complete
successfully. Pending, failed, missing, cancelled, stale, and manually
dispatched runs do not qualify the head. The command re-reads `develop` before
returning so a concurrent push invalidates the result.

The regression workflow owns its platform matrix and Windows artifact gate;
its final verdict job enforces those requirements. This script checks that
authoritative job and the overall workflow result instead of duplicating the
matrix policy. The report is read-only and does not close tickets, publish
releases, or qualify physical devices. Release promotion remains owner-directed;
native GUI and receiver checks remain separate evidence.

The automatic updater independently applies exact-SHA regression evidence
before activation. A green diagnostic is evidence for that commit only and
must not be carried forward to a newer head. For ticket handover, record the
tested SHA, run URL, relevant checks, and skipped or unavailable evidence.
