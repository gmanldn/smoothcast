# Developer-only telemetry (#1652)

On an explicitly enrolled development host with a least-privilege gh credential for the private runner:

```sh
python3 scripts/publish_telemetry.py --preview
python3 scripts/publish_telemetry.py --publish
```

The command sends only allowlisted local activity counts, known error-code counts, observation time and checkout build identity. It verifies the runner repository identity and private visibility before reading or writing. Destination: gmanldn/smoothcast-runner, diagnostics branch, telemetry/ring.json. Current tree retains at most 96 changed snapshots and 256 KiB; identical consecutive counts/builds are deduplicated. A concurrent write fails safely; rerun manually. Counts are retained local-history aggregates, not deltas, and checkout SHA is not proof of the running process identity. Never sum snapshots as independent events. Git history retains old blobs; this is logical retention only, not guaranteed erasure. No automatic collection, customer credentials, raw data, runtime networking or product dependency. An enrolled developer can schedule this command separately, e.g. every 15 minutes, using the host scheduler after verifying a live publish. Disable by removing that schedule and revoking the credential. Live host smoke and causal per-command telemetry remain required before 3.0.0; see #1652 and #1248.

Publication sends the bounded JSON update via stdin rather than command-line arguments, avoiding OS argument limits as the ring fills. The existing blob must decode strictly and match its declared byte length; malformed data is refused without overwriting it.

Every explicit publish attempt reserves a persistent 900-second local cooldown before collection or network access. Concurrent processes share the same per-install attempt state; failed and unchanged attempts also consume the cooldown. Preview does not reserve or require network access. `--state` overrides the private attempt state path for testing or a separately enrolled installation; keep scheduled invocations on the same state path. An unavailable state store fails closed. After a backward wall-clock adjustment the first attempt resets the cooldown.
