# Reliability measurements

Session summaries are opt-in diagnostic data. SmoothCast stores them locally
in `reliability.json` under the per-user `cast-control` configuration folder.
The store keeps at most 100 records from the latest 30 days and is written
atomically with owner-only permissions. Its allow-list excludes media paths,
titles, receiver names, addresses, URLs, and credentials. `smoothcast
--diagnostics` includes only the same bounded summaries; no metrics are sent
over the network.

## Session indicators

| Indicator | Start and stop event | Meaning |
| --- | --- | --- |
| Cast success | Cast attempt starts; result is completed, stopped, replaced, failed or interrupted | Outcome counts are the denominator/numerator source; replaced/interrupted are reported separately. |
| Time to receiver PLAYING | Cast click to the first status poll reporting `PLAYING` | This is receiver-confirmed PLAYING latency, not a decoded first-frame measurement. Missing confirmation stays null. |
| Playing time | Sum of poll-observed intervals whose previous state was `PLAYING` | Bounded by the first and last receiver state observations. |
| Buffering time | Sum of poll-observed intervals whose previous state was `BUFFERING` | Divided by observed PLAYING + BUFFERING time for stall ratio; null if neither state was observed. |
| Rebuffer count | Transition into `BUFFERING` after any `PLAYING` observation | The initial buffer does not count as a rebuffer. |
| Seek latency | Request to first PLAYING status whose position is within about 3 s of the target (last 20 kept as `seek_latency_ms`) | In-place direct and DLNA seeks only; restart-seeks are excluded. Unconfirmed seeks time out after 15 s with no sample. |
| Recovery time | First missed answer to the next answer with media (`recovery_ms`, the longest of the session) | A missed answer is one of the reads that confirm a reported loss, so a break under about half a second is not seen. Null when it never went missing or never came back. |
| Receiver gaps and loss | `receiver_gap_count`; `receiver_lost_count` is 1 when the cast ended in one | Another app taking the TV is an `interrupted` outcome, not a loss. |
| Failed LOAD | `load_failure`: `not_sent` (preparation failed), `unreachable`, `refused` (offered, not accepted) or `superseded` | Null for a cancelled or accepted LOAD. |
| Slow or dead encoder | `encoder_slow_count` and `encoder_slowest_rate` (output seconds per second); `encoder_died_count` | The pace watch's own verdict, read at each status sample. Only the web room's casts are measured. |
| Buffer lead | `buffer_lead_min_s`, and `buffer_lead_at_stall_s` at a counted rebuffer | Converted seconds ahead of the picture, not what the TV holds. Read only while an unfinished conversion plays. |
| CPU, RSS, disk and orphan count | No values are currently emitted | These need measured process sampling and leak-detector ownership before targets are set. |

State intervals use `time.monotonic()` and are accumulated on the existing
status callback; there is no polling, disk access, or receiver command added to
the GTK thread. JSON persistence runs in the existing media worker domain.
Unknown measurements remain null rather than being guessed. The metric is
about a status poll, so its resolution is bounded by the configured polling
interval; it must not be compared directly with camera-measured first-frame
time.

`reliability_metrics.dashboard_summary()` provides the data-only hook for the
release qualification dashboard (#59): bounded sample count, outcome/protocol/
mode counts, `success_rate` (share of sessions not `failed` or
`interrupted`; null when empty), and medians for confirmed-PLAYING latency and observed stall
ratio. It contains no per-session rows or receiver/media identifiers.

## Mesh transfer benchmark

`scripts/ci/bench_mesh_transfers.py` runs seeded loopback scenarios (no real
LAN, receiver or GTK). Verify runs a bounded smoke
(`--size 64k --drop-first-upload`) on every change to check the fault
invariants: exact digest, zero corrupt bytes, no leaked slots, files or FDs.
The manual/weekly `mesh-transfer-perf.yml` workflow uploads a full
runner-labelled JSON report. Use `--baseline` with `--tolerance` for
regressions and `--explain REPORT` for a redacted bottleneck summary.
`docs/mesh-transfer-baseline.json` is a dev-machine reference for
`--baseline` (2m, 1 ms RTT, 100 Mbit/s cap); it is not a CI gate.
Physical 1GbE or Wi-Fi 6 runs are optional and unverified until dated.

## Fake receiver benchmark

Every Verify run measures seven loopback CASTV2 commands from dispatch until
the fake receiver confirms `PLAYING`. `scripts/reliability_benchmark.py`
emits the seven samples, median, Python/runner profile and comparison status as
JSON. GitHub Actions uploads the report as a 30-day artifact. The gate compares
only the same `ubuntu-24.04-py3.13` profile and allows a 100% median increase
until repeated CI runs provide enough evidence to tighten the margin. A
profile mismatch is reported without comparing unrelated machines. This fake
measures protocol/status latency only; it does not claim physical-device
time-to-first-frame or playback success.

The same artifact reports a repeated microbenchmark of the in-memory
`reliability_metrics.observe` status hook against a no-op callback. It records
median nanoseconds per event and the measured delta; this is descriptive, not a
gate, because hosted-runner scheduling noise makes small callback timings
unstable. Persistence, diagnostics and disk I/O are outside the measured loop.

The baseline is committed as `docs/reliability-baseline-ubuntu-24.04.json`
(91 ms median, runner profile `ubuntu-24.04-py3.13`, taken from a hosted Verify
run recorded in its `source_run`). Refresh it only from a later matching-run
artifact; do not substitute a developer workstation measurement. Only a
`regression` status fails the job (exit 1); `profile-mismatch`,
`baseline-invalid` and `baseline-pending` are reported but do not gate.
Targets for physical playback, recovery,
resource cost and orphan count remain unset until the real-device and chaos
fixtures produce dated evidence.

## Idle UI timer budget (#443)

Visual playhead and meter callbacks exist only while playback is active and
the GTK window is mapped (500 ms and 100 ms respectively). Actual GdkSurface
width/height notifications coalesce responsive reflow; there is no 200 ms
resize polling. Device status checks run every 4 seconds during playback or
while the active window is in focus, reducing to 30 seconds while idle.
MPRIS refreshes on playback and control changes. Its fallback refresh
runs every second in focus or during playback and every 30 seconds while idle
and hidden.
The room activity view refreshes every 15 seconds when hidden, instead of
once per second. Sleep and fade timers run only while armed or awaiting a
receiver-volume restore. All visual timer sources are removed on window close.

The GTK-free test in tests/test_idle_timers.py counts the expected GLib timer
callbacks over a simulated hidden, idle minute (including existing LAN/theme
checks) and enforces at most one wakeup per second. This is a *scheduler*
budget, not a physical CPU/battery benchmark; only isolated Xvfb tests may
exercise GTK, and physical receivers need separate qualification.

Hidden transcoding sessions retain a separate 1-second stall-watchdog tick;
only the visual seekbar and audio-meter callbacks stop. This preserves HLS
recovery during minimised/hidden playback without waking an idle window.

## Startup budget (#463)

The window should be interactive in under 800 ms on reference hardware. Two
guards keep it that way:

- **Import gate** — `python3 scripts/ci/import_budget.py` (CI job *Startup
  import budget*, every push) imports the GUI entry module with
  `-X importtime`, opens no window, and fails if a heavy module loads at
  startup (`zeroconf`, `pychromecast`, `PIL`, `requests`, `catt`, the library
  index/search/replica stack, …), if more than 460 modules load (394 before this
  work, 387 now), or if the import takes over 3 s. Heavy modules load on first
  use (`peer_discovery` resolves zeroconf lazily; `cast_portal_host` imports the
  library stack only once a library folder exists). Add a new heavy dependency
  to the denylist rather than raising the budget.
- **Timeline** — `startup_timeline` records `activate`, `window_built`,
  `presented`, `first_frame` (GTK's first completed paint), and `interactive`
  (the next main-loop idle dispatch). Values are elapsed milliseconds from the
  Python GUI entry before native imports. The desktop diagnostics bundle
  includes these milestones under `startup` alongside the 800 ms target.
  The isolated GTK runner prints the milestones for its Xvfb environment.
- **Deferred startup** — Portal, discovery, receiver timers, MPRIS and the update
  check start at low idle priority after the first paint and interactive mark.
  Primary-instance cleanup still runs before window creation and session adoption.

## Control latency (#466)

How fast a tap feels, measured against the real portal with a fake receiver
that confirms after 30 ms (a quick LAN Chromecast). One phone taps while the
others poll status like the web remote does. **ack** is tap to "the portal
accepted it"; **confirmed** is tap to the new receiver state showing in
`/api/status` (browser push delivery and the real receiver's own delay are not
included). SLOs: ack p95 under 100 ms, confirmed p95 under 1 s.

| Phones in the room | Action | ack p50 / p95 (ms) | confirmed p50 / p95 (ms) |
| --- | --- | --- | --- |
| 1 | next | 1.9 / 7.2 | 36.7 / 44.3 |
| 1 | play_pause | 2.0 / 12.6 | 37.3 / 56.0 |
| 1 | seek | 2.0 / 8.7 | 37.1 / 49.9 |
| 1 | volume | 1.9 / 5.1 | 36.6 / 48.9 |
| 32 | next | 2.0 / 27.2 | 39.1 / 98.6 |
| 32 | play_pause | 2.7 / 17.5 | 39.3 / 86.4 |
| 32 | seek | 2.0 / 13.7 | 38.1 / 57.8 |
| 32 | volume | 2.2 / 9.4 | 37.5 / 64.9 |
| 8 | next | 1.6 / 7.8 | 36.6 / 44.6 |
| 8 | play_pause | 1.7 / 8.4 | 36.2 / 44.9 |
| 8 | seek | 1.9 / 10.0 | 37.0 / 46.9 |
| 8 | volume | 1.8 / 8.9 | 36.7 / 41.1 |

Baseline: `docs/control-latency-baseline.json` (15 rounds per action, Python
3.13.5). The gate (`tests/perf/test_control_latency.py`, CI job
*Search performance gates* in the full lane, slack 3 for shared runners) fails
on an SLO breach or a p95 more than 20% over the baseline (never tighter than
+25 ms, which is timer noise). Run it with
`python3 scripts/control_latency_benchmark.py --check docs/control-latency-baseline.json`;
refresh the baseline after an intended change with `--write-baseline`.

## Native interaction latency (#627)

How quickly the desktop itself answers: the milliseconds between a synthetic
interaction in the isolated Xvfb window and the frame that acknowledges it, plus
the worst main-loop stall the jank detector (#442) saw in the same run. The load
is the worst realistic case: a 1,000-item queue and a simulated 32-phone poll
load. SLOs: play/pause, seek and volume p95 under 16 ms; the 1,000-item queue
rebuild p95 under 150 ms; no main-loop stall over 250 ms.

The budget and its baseline check live in
`scripts/interaction_latency_benchmark.py`. Check with
`python3 scripts/interaction_latency_benchmark.py --samples <samples.json> --check docs/interaction-latency-baseline.json`,
and refresh the baseline after an intended change with `--write-baseline`. A p95
more than 20% over the baseline (never tighter than +1 ms, which is timer noise)
fails. Samples come **only** from the authorised isolated-Xvfb job under
`scripts/test_gui_isolated.py`'s environment; never measure against the real
desktop or a real receiver.

Status: the budget script, the SLOs and their tests are in place (#678). The
Xvfb harness that drives the interactions and writes the samples, the committed
baseline and the results table land with the rest of #627.

### First isolated-Xvfb run (2026-11-27, 10 rounds, UNVERIFIED as a baseline)

Software-rendered Xvfb on a busy shared development host, so absolute numbers are
pessimistic, but every scenario breached its SLO by one to two orders of magnitude.
No baseline is committed: it would encode a failing result.

| Scenario | median (ms) | worst (ms) | SLO p95 (ms) |
| --- | --- | --- | --- |
| play_pause | 1353 | 3678 | 16 |
| seek | 312 | 1518 | 16 |
| volume | 478 | 3128 | 16 |
| queue_rebuild_1000 | 15046 | 25371 | 150 |
| queue_remove_1000 | 17187 | 41296 | n/a |

Next: repeat on a quiet runner to separate host load from real main-loop cost, then
profile the 1,000-item queue rebuild/remove (a 15 s rebuild is a real defect if it
reproduces), then commit the baseline.

## Cross-surface freshness (#629)

How quickly an action on one surface shows on the other, measured against the
real portal with a fake receiver and the desktop as the authoritative owner (no
GTK, no TV). **desktop_to_web** is a desktop state change until a web
`GET /api/status` reflects it with a newer `snapshot_version`; **web_to_desktop**
is a web `POST /api/action` until the desktop's authoritative state *and* the
served snapshot reflect it, with no stale read afterwards. Bound: either
direction within 500 ms.

| Direction | p50 (ms) | p95 (ms) |
| --- | --- | --- |
| desktop_to_web | 2.4 | 7.5 |
| web_to_desktop | 5.5 | 12.5 |

Baseline: `docs/cross-surface-freshness-baseline.json` (15 rounds, Python
3.13.5). The gate (`tests/perf/test_cross_surface_freshness.py`, CI job
*Search performance gates* in the full lane, slack 3 for shared runners) fails on
a bound breach or a p95 more than 20% over the baseline (never tighter than
+50 ms). Run it with
`python3 scripts/freshness_benchmark.py --check docs/cross-surface-freshness-baseline.json`;
refresh the baseline after an intended change with `--write-baseline`. The
deterministic mechanism is covered headless by
`tests/test_cross_surface_freshness.py`.

## Soak (#464)

`scripts/soak.py` runs the real portal on loopback with a fake receiver, 31
polling phones (the room caps at 32 with one visitor seat), a 500-item queue and
a fake clock that advances 30 s per cycle, so 2,000 cycles are about 17 simulated
hours. Each cycle polls, seeks, votes, edits the queue, sometimes uploads a tiny
file, and has a visitor join and leave. Every 10 cycles it samples threads, open
FDs, RSS, scratch files and the size of every bounded map.

The verdict is deliberately not flaky: after a 20% warm-up **threads and FDs may
not grow at all** and **every bounded map must stay under its designed cap**
(sessions 128, participants 32, dormant 128, events 200, command cache 512,
limiter 512, ...). RSS growth and upload retention only warn. A thread, FD or
unbounded-map leak injected on purpose is caught by `tests/test_soak_smoke.py`.

```sh
python3 scripts/soak.py --cycles 150                       # ~15 s: smoke
python3 scripts/soak.py --cycles 2000 --report soak-report.json   # nightly size
```

The *Soak nightly* workflow runs the long version daily and uploads
`soak-report.json` (the full time series and summary) as an artifact.

## Core liveness (#1993)

The window manager decides "not responding" from the GUI event loop, so a
stalled GTK main-loop step makes a healthy process look crashed. `src/core_liveness.py`
(GTK-free, one daemon thread) therefore advances its own monotonic beat from its
own clock: no GUI, mesh, portal or receiver call sits between beats, and a
wedged loop cannot age the core beat.

The detached snapshot reports `alive`, `seq`, `uptime_s`, `beat_age_ms`,
`interval_s` and the optional `gui_age_ms` posted from the GTK loop (the 2 s
`_publish_core_status` timer), so a supervisor can classify a stall as "core
alive, GUI busy" instead of forcing a restart. `sc-core` starts and retires the
beat with the coordinator: a retained generation after a timed-out stop stays
alive, and only a really retired core reads as not-alive.

For an out-of-process supervisor (#1232/#692) the current beat is mirrored to
`core-liveness.json` in the per-user state dir: bounded (512 bytes), atomic
(rename), owner-only (0600) and never fsynced, because a lost or torn mirror
must read as not-alive rather than delay the beat. `core_liveness.read_beat()`
returns `alive=False` for a missing, corrupt, oversized, foreign or stale
record. The in-memory beat stays at 1 s, but the disk mirror is refreshed at
most every 10 s while idle and records `interval_s: 10`, so this staleness
window is 30 s (#3626).

`tests/test_core_liveness.py` covers a deliberately blocked main loop, a GUI that
never posts, a failing mirror write, a bad clock tick, the file bounds and
permissions, and the sc-core lifecycle. The real task-manager/WM verdict is
**UNVERIFIED** here: it needs native hardware, not a headless test.

## Client coherence (#630)

`docs/CLIENT_COHERENCE.md` is the index of the gates that prove the desktop GUI
and the web room remote stay in sync and snappy. Each row names a property, the
surfaces it spans, its bound, the guarding test or job, and its current status.
`tests/test_client_coherence.py` fails when a cited gate or node disappears, when
a `partial`/`gap`/`manual` row drops its ticket, when a status leaves the
documented vocabulary, or when a cited automated gate is not run by any
workflow. Rows with no gate are the remaining work of #630, so the epic closes
only when every row is `present` or `manual` with recorded evidence.

## V3 qualification contract (2 December 2026, #206, #511)

The objective is reproducible evidence of competitive responsiveness and
reliability, not commit volume. The following are **candidate targets**, not
observed results or a replacement for existing stricter gates. Calibrate
each on a named reference machine, OS, network and receiver cohort before
making it a new CI gate. Keep incompatible cohorts separate.

| Indicator | Candidate target | Measurement boundary |
| --- | --- | --- |
| Local browser response | p95 < 50 ms | input event to painted accepted/pending state |
| Mesh committed control ACK | p95 < 150 ms | submitting client to durable committed ACK; not provisional acceptance |
| Queue convergence | p95 < 200 ms | committed queue revision to observation by all connected eligible clients |
| Compatible direct cast | p95 < 2 s | user command to first decoded frame on qualified receiver; PLAYING is a separate proxy |
| Idle host CPU | < 1% | entire process tree CPU seconds / elapsed seconds, one logical CPU = 100%; record hardware |
| Control-plane recovery | < 2 s | injected node loss to first newly committed command with surviving quorum; report no-quorum separately |
| Control-only restart | zero playback interruptions | measure actual media continuity when receiver and transport survive |
| Concurrent controllers | 32+ | simultaneous connected clients with competing bounded actions and uploads |
| Soak | 168 real hours | wall-clock workload; simulated hours are a separate test |
| Installation success | >= 99% | successful clean supported-platform installations / attempted installations; disclose cohort and failures |
| Release-blocking regressions | zero | exact-SHA required qualification verdict, not a source-merge count |

Report p50/p95/p99, sample count, failures/timeouts and configuration. Do not
discard failed attempts from success denominators, treat a missing observation
as zero, or mix provisional ACK with committed ACK. Report per-action,
per-protocol and direct/transcode cohorts. Keep p99 descriptive until sample
size supports it; publish the quantile convention. Physical-device first
frame and continuity require the explicit device run sheet (#208); native
installation evidence belongs in #209 and platform status.

Runner may collect owner-enrolled, redacted exact-SHA timing/resource
summaries privately. Keep raw logs, credentials, paths and media names out of
public evidence; local/opt-in diagnostics remain the default. A private run
does not qualify a public deployment. Reuse existing benchmark/telemetry
paths rather than introduce duplicate instrumentation. Acceptance of #206
still requires the existing checklist and a matching-run baseline; these
targets alone do not close it.

## Regression gate (#206)

`benchmark.gate_regression(samples, baseline, tolerance, higher_is_better=...)`
compares the median of N runs with a baseline inside a noise tolerance (default
10%). Empty or invalid samples, a non-positive baseline or a bad tolerance fail
closed. The committed baseline is `docs/reliability-baseline-ubuntu-24.04.json`
(`median_playing_ms`, lower is better); `tests/test_benchmark.py` loads it and
exercises the gate. Only compare runs from the same profile (runner, Python).
