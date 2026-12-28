# Developer-only telemetry (#1652)

On an explicitly enrolled development host with a least-privilege gh credential for the private runner:

```sh
python3 scripts/publish_telemetry.py --preview
python3 scripts/publish_telemetry.py --publish
```

The command sends only allowlisted local activity counts, known error-code counts, observation time and the publisher checkout build identity. When the install-state directory has the `developer-telemetry.enabled` marker, it also includes the latest control-timing sample if it is valid and no older than 120 seconds. That sample retains its own running-process build SHA and generation; missing, stale, future-dated or malformed samples are reported as `null`, never as zero. It includes bounded queue pending counts and histogram buckets, not peer or receiver identity. The marker is an explicit local opt-in. The exporter verifies the runner repository identity and private visibility before reading or writing. Destination: gmanldn/smoothcast-runner, diagnostics branch, telemetry/ring.json. Current tree retains at most 96 changed snapshots and 256 KiB; identical consecutive counts/builds are deduplicated. A concurrent write fails safely; rerun manually. Counts are retained local-history aggregates, not deltas. Never sum snapshots as independent events. Git history retains old blobs; this is logical retention only, not guaranteed erasure. No customer credentials, raw data, runtime networking or product dependency. An enrolled developer can schedule this command separately, e.g. every 15 minutes, using the host scheduler after verifying a live publish. Disable by removing that schedule and revoking the credential.

Command timing keeps at most 16 recent traces per snapshot. Each trace carries an opaque process-local ID, the running process build SHA, a coarse allowlisted source/action label, and ordered bounded phases with elapsed milliseconds and safe numeric response codes. Unknown labels become `other`; action payloads, client IDs, device names, paths, media and exception text are excluded. An explicitly enrolled installation also receives a stable 128-bit correlation value derived with a telemetry-only domain tag from its random local install UUID; the raw UUID is never exported. The value is absent without enrollment or if local install metadata is unavailable. It identifies only the same enrolled installation across ring snapshots. Live host readback and cross-node propagation remain required before 3.0.0; see #1652 and #1248.

Publication sends the bounded JSON update via stdin rather than command-line arguments, avoiding OS argument limits as the ring fills. The existing blob must decode strictly and match its declared byte length; malformed data is refused without overwriting it.

Every explicit publish attempt reserves a persistent 900-second local cooldown before collection or network access. Concurrent processes share the same per-install attempt state; failed and unchanged attempts also consume the cooldown. Preview does not reserve or require network access. `--state` overrides the private attempt state path for testing or a separately enrolled installation; keep scheduled invocations on the same state path. An unavailable state store fails closed. After a backward wall-clock adjustment the first attempt resets the cooldown.


## Error detail (#9280)

Two error codes are emitted by many unrelated places, so a snapshot may also
carry `error_detail`, counted over the same window as `errors`:

- `runtime.shutdown_slow`: one count per slow or failed shutdown step, keyed by
  the step name (the closed set `shutdown_plan.STEPS`), plus `over_budget` when
  the whole exit went over its budget and a step was named. When it went over
  with no step over its own limit the key is `longest_<step>`, the step that
  took longest, or `over_budget_only` if the build that logged it did not say.
- `runtime.background_job_failed`: one count per job label from the closed set
  `error_log.BACKGROUND_SITES`, or `unlabelled`.

Only these labels and integer counts are exported. A name outside the closed
set is counted as `other`; durations, messages, paths and exception text never
leave the host. The field is absent when there is nothing to report, and
snapshots without it stay valid. As with any new field, upgrade every enrolled
publisher first: an older publisher refuses a ring that contains it.

## Process-local command timings (#1248)

The existing activity recorder worker samples the running application's latest
16 command traces at its normal 30-second cadence when the local enrollment
marker exists. Each trace contains a process-local opaque ID, approximate UTC
start time, coarse allowlisted source/action labels, and at most 24 allowlisted
stages with monotonic elapsed milliseconds and optional numeric status codes. A
fresh sample carries the producer's actual loaded build SHA. No filenames,
receiver identifiers, client identities, payloads or raw logs are exported. An
enrolled snapshot also carries the telemetry-only install correlation described
above. The publisher ignores missing, revoked, malformed or stale (>120 s)
samples. Only traces started in the preceding hour are included. This is a
bounded observation ring, not complete event history: process exit, eviction or
loss between samples can remove evidence. Command IDs do not yet correlate
across nodes; timestamps must not be subtracted across hosts. Receiver ACK is not
playback confirmation. Upgrade all enrolled publishers before new fields reach
the ring; older publishers may refuse the expanded shape rather than overwrite
evidence.


## Enrolled near-live installed-runtime export

The default database belongs to the code tree running the exporter. A checkout
is **not** the installed application. Select its stable installation root
explicitly, not a generation under releases, to map to the same private
database as the running GUI. Run as the same desktop user with the same XDG
environment, never the CI service account or root.

```sh
python3 scripts/publish_telemetry.py --install-root "$HOME/.local/opt/smoothcast" --doctor
python3 scripts/publish_telemetry.py --install-root "$HOME/.local/opt/smoothcast" --enroll
python3 scripts/publish_telemetry.py --install-root "$HOME/.local/opt/smoothcast" --publish --interval 60
# Scheduled units should use --standard-root: it resolves smoothcast, then legacy SmoothCast, each run.
```

Enrollment is explicit, requires an existing database, and is revocable by
removing developer-telemetry.enabled beside it. Doctor returns only fixed
status labels (not_enrolled, missing, stale, future, invalid, fresh); no raw
paths or logs. The 60-second mode requires an explicit enrolled existing
installation, the shared attempt state, and both fresh timing streams plus
installation correlation before sending. Missing samples yield exit 2,
without transmitting misleading count-only updates. Default cadence remains
900 seconds for legacy explicit exports. Disable any old checkout publisher
before switching to the new schedule. The GitHub ring remains bounded to 96
snapshots/256 KiB; faster publication reduces its temporal coverage. A fresh
producer snapshot is evidence of sampling, not evidence that all stages have
command observations. Private access is still required only for the separate
publisher; the application never contacts GitHub for telemetry.


## Slow callback attribution

Completed mesh callbacks taking at least 50ms now accumulate fixed subsystem
counts, total wall milliseconds, thread CPU milliseconds and maximum duration.
Only allowlisted categories (replication, publication, discovery, membership,
beacon, roles, rpc, udp, service, acquisition, other) are retained. No dynamic
callback name, arguments, stack, peer or media data is included. CPU time is
measured on the mesh thread; wall minus CPU includes blocking, descheduling
and other wait, and does not prove I/O. Nested work is attributed to the outer
callback. A callback still running cannot appear until it returns.
The optional slow_callbacks field is exported by the new publisher and
validated with the same fixed allowlist; legacy observations remain readable.
**Refresh the dedicated publisher checkout before switching to new-format
publication.** Older exporters omit the new field locally and refuse rings
that already contain it. Use only one active publisher for the enrolled
installation. The existing cache worker persists these aggregates; no extra
disk or network operations occur on the control thread.


## Daemon boot, exit and competing instances (#3765)

The windowless daemon (service runner) records three bounded local activity events, numbers and fixed labels only (no PIN, media name, path or receiver address):

- `daemon_boot`: `ready_ms`, `portal_ms`, `receiver_ms` (monotonic ms from process start), `receiver` (`attached`, `none_configured`, `not_owner`), `restarts` (earlier daemon starts since host boot, Linux), and `daemons`/`windows` counts of other SmoothCast processes seen (never signalled).
- `daemon_exit` (written by the foreground supervisor): `exit_class` (`requested_stop`, `left_unasked` for 75 or an unasked 0, `other_owner` for 3, `failed`) and `shutdown_ms` after a stop request.
- `update_deferred`: when the updater defers with "more than one SmoothCast is running" it names the lowest blocking pid and an opaque profile label (`default` or `p-` plus a short hash of its config home), in the log line and here.

Read them offline with `python3 scripts/boot_report.py` (JSON, read-only, no network). These events are not yet in the `publish_telemetry.py` allowlist, so they stay local.
