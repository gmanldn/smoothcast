# Testing SmoothCast

> **Canonical system (#7065):** release candidates come from the runner snapshot cycle and only its `promote.py` cuts MINOR releases; the latch/`test` flow below is a supporting signal. See [canonical test system](CANONICAL_TEST_SYSTEM.md).

## Current workflow

Ticket source is submitted in a private `sc/issue-N-*` branch and PR to
`develop`. Only the serial coordinator allocates the source-bound PATCH and
merges. The cheap per-push checks are not the full hosted qualification:
`qualify-test.yml` serially runs full regressions, Verify and browser journeys
against an immutable exact SHA; CI alone advances `test`. Owner-only main.
See [release flow](RELEASE_FLOW.md) for strict exact-SHA qualification. The owner has lifted the #4787 release freeze; normal backlog prioritization applies.

```sh
python3 -m compileall -q src scripts setup tests
ruff check src scripts setup tests
mypy
python3 -m pytest -q tests/test_relevant_feature.py
# Explicit full headless suite, within host resource limits:
python3 -m pytest -q tests -n auto
```

Use targeted headless checks; record unrun checks UNVERIFIED.
`agent.py ship --skip-checks` does not waive identity, lease or integration
guards. Never launch the real app, access live media or control real receivers.
The normal runtime is GTK-free. References to retired GTK tooling below are
historical test-development context, not launch instructions.

Local batch certification reuses positive dependency-keyed evidence (#4790,
#4935); partially completed, skipped or ambiguous results are not reusable
passes. Hosted strict 2.7 qualification still runs its mandatory suites and
requires exact-run evidence; never substitute cached booleans. See
[agent safety](agents/testing.md).

## Google Cast protocol fake

`fakecast.FakeCastReceiver` is a loopback-only TLS/CASTV2 test receiver. It
supports heartbeat PING/PONG, receiver status and a basic media session. Its
`generic` profile accepts any declared test stream; model profiles apply the
documented codec, level, resolution and frame-rate limits summarized in
[Google Cast Supported Media](https://developers.google.com/cast/docs/media).
They model rejection behavior with the Cast `LOAD_FAILED` error code
`MEDIA_SRC_NOT_SUPPORTED`; they do not certify a physical receiver or display.

Available profiles: `chromecast-gen1`, `chromecast-gen2`, `chromecast-gen3`,
`chromecast-ultra`, `chromecast-with-google-tv`, `nest-hub`, `nest-hub-max`,
and `google-tv-streamer`, plus the permissive `generic`. mDNS is opt-in for an
in-process receiver (`advertise=True`) and enabled by the standalone CLI. It
advertises `_googlecast._tcp.local.` on loopback only with Cast TXT fields. The
discovery test is marked `multicast` and skips cleanly when local multicast is
unavailable. Finite HLS playlists and segments are fetched from loopback HTTP
only; content types, byte ranges and CORS response headers are checked. The
fake reports buffering, per-segment progress and `IDLE/FINISHED` at the end of
a finite playlist. It does not fetch URLs that resolve outside loopback.

Run it as a standalone development process with:

```sh
python3 -m fakecast --profile chromecast-gen2 --port 8009
```

In tests, use an ephemeral port and always stop it through the context manager:

```python
from fakecast import FakeCastReceiver

with FakeCastReceiver(profile="chromecast-gen2") as receiver:
    # Connect a protocol client to receiver.host and receiver.port.
    ...
```

The fake binds only to `127.0.0.1` and advertises only on that interface. Its
checked-in self-signed certificate and private key are test credentials for
local traffic only.

Model limits live in `fakecast/profiles.py`. Add `CodecLimit` entries only
from documented receiver specifications. A fake stream is passed through
`media.customData.fakeStream` with `codec`, `profile`, `level`, `width`,
`height`, and `fps`. For each profile, test a stream at its documented limit
and an out-of-spec stream; the latter receives a `LOAD_FAILED` response.
Record physical discrepancies through [#208](https://github.com/gmanldn/smoothcast/issues/208).
Do not infer device qualification from a passing fake test.

The evidence-led variation register is [VIRTUAL_HARDWARE_EVIDENCE.md](VIRTUAL_HARDWARE_EVIDENCE.md).
`tests/test_virtual_receiver_variations.py` adds 16 reproducible SOAP fault
combinations, with every duration/position pair covered.

Fault injection is available through `answer_heartbeats`, `delay_command()`,
`error_command()`, `drop_connection_on()`, `stale_media_session`,
`unsupported_seek`, `crash_on_commands`, `slow_segments()`, and `reboot()`.

The CASTV2 fake remains an active slice of [#203](https://github.com/gmanldn/smoothcast/issues/203).
It does not yet cover the complete CastBackend contract; keep that acceptance
item open until both adapters pass the shared contract suite against it.

## Mesh simulator (`tests/mesh_sim.py`, ticket #395)

Mesh layers are written against the narrow `Clock` and `Transport` ports in
`src/mesh_ports.py` and tested in a deterministic discrete-event simulator: a
virtual clock in integer milliseconds, a seeded RNG, no sockets, threads or
sleeps. Minutes of network time run in milliseconds and a seed always produces
the identical event log.

```python
world = SimWorld(seed=7)               # default node: the naive ToyGossipNode
nodes = world.join(5)
world.assert_converged(within_ms=3000)
world.partition(nodes[:2], nodes[2:]); world.run(10); world.heal()
world.assert_converged(3000)
world.assert_budget("leave_clean_s", world.measure_leave(nodes[0], clean=True))
print(world.report())                  # p50/p99/max per metric, egress per node
```

- **Faults:** `stop(clean)`, `crash`, `restart`, `sleep`/`wake` (monotonic time
  pauses, wall time jumps, overdue timers run on wake), `change_ip`,
  `partition`/`heal`, `set_multicast`, `set_loss`, per-link latency/jitter/loss/bandwidth.
- **Plug in a real node** with `SimWorld(seed, factory=...)`. The factory receives
  `node_id, boot_id, name, clock, transport, rng, boot_epoch` and returns an object
  with `start`, `stop(clean)`, `local_key`, `records`, `target_ids`, `add_target`
  (`NodeUnderTest`). Optional `on_wake` and `on_address_changed` hooks are called.
- **Budgets** (`BUDGETS`) mirror `docs/MESH_DESIGN.md`; egress means bytes a node
  *sends* per second (multicast counted once); ingress is reported separately.
- **Property runs:** `run_seeds(range(100), random_scenario, factory=...)` applies
  random churn, heals, settles and returns failures: non-convergence, dead nodes
  still listed, old boots held, caps exceeded.
- **Model limits:** independent links (no shared-medium contention), RPC loss is
  modelled as retransmission delay, CPU is not simulated. Real networks are
  qualified separately under #208.

## GTK-dependent tests without PyGObject

Tests that need a working PyGObject skip, with the reason "requires a working PyGObject (gi)",
when it cannot load (a headless container or minimal image). `tests/conftest.py` applies this to
collection errors and failures that are only an unusable `gi` import. Strictness follows what is
importable rather than the CI flag: where PyGObject loads, the skip is disabled, so a broken GTK
install still fails loudly. A job that must prove GTK coverage (the gate's GTK lane) asserts the
import in its own step, so a machine without GTK can never silently report GTK tests as passed.

## No GTK lane

The required hosted regression suite uses Python 3.13 without PyGObject on
Linux, macOS and Windows, and asserts `gi` is absent. There is no isolated GTK
lane, private runner or `SELFHOSTED_GTK` variable (removed with #3813). Public
customers do not need private infrastructure to build, test or use SmoothCast;
the hosted Linux, macOS and Windows verdict is authoritative.

## Per-feature test notes

**Explicit network diagnosis (P0 SC-007):** `smoothcast --network-check
<private receiver IPv4>` is a local, GTK-free troubleshooting command; route and
Cast-port probes run only after the user invokes it.
`tests/test_network_routes.py` injects fake UDP sockets, TCP connections, OS route
outputs and HLS responses; running pytest never sends LAN packets. A successful
loopback check is never receiver-side inbound reachability, and VPN/firewall
causation needs a second host. Keep printed private IPs out of support bundles.

**Installed-artifact integrity (P1 SC-097):** `installed-artifact` builds a wheel
from the sdist and installs it non-editably in a fresh venv;
`scripts/ci/verify_installed_artifact.py` checks `smoothcast`, `sc`,
`smoothcast-gui` (version only), canonical metadata and HLS helper imports
outside the checkout with `PYTHONPATH` and display/session addresses cleared.
Packaging compatibility is not native GTK, FFmpeg or receiver playback.

**P0 early Cast preparation safety (#13):** reject missing subtitles or an
undiscovered DLNA renderer without clearing the original session, playback clock
or audio monitor. `tests/test_cast_preflight_preservation.py` injects GUI
handler dependencies without GTK/TV commands. Retry, alternate encoding and
physical receiver tests remain separate.

**Film screenshot ownership (#140):** select the active receiver/decoder/preview
clock only when its source matches the loaded film. The GTK-free
`src/screenshot.py` guard rejects foreign casts, unknown timestamps, and
unpreviewed queue rows before scheduling FFmpeg; test with
`tests/test_film_screenshot_selection.py`; real-device frame checks are separate.

**P0 cross-platform process ownership (#237):** mock process birth time, user
and argv with `tests/test_process_identity_portable.py`; never signal a real PID
in routine tests. Legacy sessions without birth evidence cannot reattach
unverified helper PIDs. Real Windows/macOS runtime checks remain separate.

**Cache privacy (#233):** `src/cache_privacy.py` creates or restricts the
SmoothCast cache to mode 0700 on POSIX and atomically replaces session JSON via
an exclusive mode-0600 file; do not bypass it when persisting private media
paths, and preserve existing data if write/fsync/replace fails.
`tests/test_cache_privacy.py` uses temporary directories and simulated failures
only; the symlink and foreign-user guards never touch real user files.

**Golden media examples (#9006):** permanent real titles that must always give a
properly formed result: Dogma (film), *The Running Grave* (book), B.I.G.
*Hypnotize* (music) and the UK Union Jack (picture). Reuse `tests/golden_media.py`
(examples, assertions, generated picture, recorded replies) instead of inventing
titles; `tests/test_golden_media.py` drives them offline. Fix the product when one
fails; never weaken an assertion. Live check, owner opt-in:
`SMOOTHCAST_GOLDEN_LIVE=1 python3 tests/golden_media.py` (a script: test processes
have no network).

## Ship slots (#3271)

`agent.py ship` takes one of `SMOOTHCAST_SHIP_SLOTS` (default 3) host-wide slots, FIFO; `--urgent` or `SMOOTHCAST_SHIP_URGENT=1` goes next. It prints `ship queued: position N of M` every 15 s and exits 4 `ship queue timeout: UNVERIFIED` after `SMOOTHCAST_SHIP_WAIT` (default 1200 s); `--dry-run` takes none.

## Host test permits (#3271, #3444)

- One pool per account: `~/.cache/smoothcast/process-budget` (real home, so `TMPDIR` or a swapped
  `HOME` never forks it; only `SMOOTHCAST_PROCESS_BUDGET_DIR` moves it). Capacity: one heavy run per
  two CPUs (#7361; memory still caps it) and micro runs on half the CPUs, so a 4-CPU host runs two bounded
  agent suites in parallel. Only the snapshot cycle is single-file (its own lock, not this permit).
  Do not set `TMPDIR` for test runs; the plugin already moves test temp to disk.
- A parent that already holds a permit (`process_budget.run_bounded`, `agent.py ship`,
  `batch_certify`) exports `SMOOTHCAST_PERMIT_HELD=1`; the child pytest then takes none.
- Opt out for a one-off (for example a test of the plugin itself): `SMOOTHCAST_PYTEST_PERMIT=0`.
- The opt-out is a host-gated courtesy for nested runs, not a bypass: when load1 is above
  `SMOOTHCAST_PYTEST_GATE_LOAD` (default 16) or MemAvailable is below
  `SMOOTHCAST_PYTEST_GATE_MIN_MEM_MIB` (default 1024) the run takes a permit anyway (or exits 3
  UNVERIFIED after `SMOOTHCAST_PYTEST_PERMIT_WAIT`). `SMOOTHCAST_PYTEST_GATE=0` disables the gate.
  A parent-held permit (`SMOOTHCAST_PERMIT_HELD`) is never gated, so nested runs and the micro lane are unchanged.
- Weight: named test files whose source mentions `sc_core_daemon`, `daemon_isolation`, `headless_e2e`,
  `mark.e2e`/`mark.major_browser` or `playwright` start real daemons or browsers. They add
  `SMOOTHCAST_PYTEST_DAEMON_WEIGHT` (default 1) slots to the permit weight and never take the micro lane.
  Directory and testpaths runs are not scanned (their weight is the worker count).
- Identical runs: a run with explicit arguments takes an advisory lock keyed on HEAD, the uncommitted
  diff, untracked names and the pytest arguments (`<budget dir>/identical-<key>.lock`). A second
  identical run prints "identical test run already running" and waits (serialized, never a reused
  result) before taking its permit, so it never doubles the load.
- Ship's local checks run the impact-selected files with `-x` (stop at the first failure) and a
  `SMOOTHCAST_SHIP_CHECK_SECONDS` cap (default 90). Files not finished are UNVERIFIED and deferred to
  batch_certify / hosted CI (#3539); never a pass.
- One exception (owner, #9010): ship's pytest ratchet step (`scripts/ci/pr_ratchets.py`) waits up to
  180 s for a permit, in the same FIFO, on top of its run budget; then it reports UNVERIFIED as before.
  The ship lease keeps beating meanwhile. The permit is never bypassed and other ship steps do not
  wait longer.
- A PR that touches the code that talks to or watches the TV also runs the tests in
  `tests/tv_tests.txt` inside the hosted "Debt ratchets" job (`scripts/ci/pr_tv_tests.py`). Add new
  receiver code and its tests to that list.
- Edit the plugin logic only in `scripts/ci/pytest_permit.py`; keep the root `conftest.py`
  static, because any conftest change makes `impact_select` run the full suite.

**Affected-test selection (#8840):** `scripts/ci/impact_select.py` selects the full suite when a change touches what conftest runs for every test: module level, hooks, helpers, autouse-fixture imports and fixture-loaded modules whose import changes outside state. Fixtures must stay plain `@pytest.fixture` / `(autouse=True)` for their lazy imports to be narrowed; other forms count as always run. Python changes always owe the early-guard and checkout-walking tests. Residual: a fixture-only transitive import could affect a test that never imports it. The nightly audit judges only the runs' combined change, which is often fail-closed, so it is weak evidence here.

**Micro lane (#3444).** `agent.py ship` runs compile, `ruff check` and serial pytest over 1-3 files
(`process_budget.micro_eligible`) on a separate micro permit pool (`<budget dir>/micro`,
its own FIFO queue), so they no longer wait behind a batch or bare pytest session that
holds every heavy slot. Capacity is `min(4, CPUs, (MemAvailable - 600 MiB) // 320 MiB)`
with no floor: at 0 (low memory, or no Linux `/proc`) the ordinary heavy permit is used.
Every micro process tree, including descendants that start their own session, is sampled
every 0.2 s and killed above 320 MiB (`memory-cap`); that check reruns once under a heavy
permit, so a cap kill is never a pass. Evidence (4-CPU/8 GiB host, peak process-tree RSS):
1-3 file pytest p50 90 MiB, p95 97, max 196 (n=30); 8-file batch groups max 261. In a
4-ship simulation with one of two heavy slots held, UNVERIFIED checks fell from 3/12 to
0/12; with both held, from 18/18 to 4/18 (the remaining ones were pytest waits).

**Tiny lane (#3533).** `compileall` and `ruff check` try a third pool first (`<budget dir>/tiny`,
capacity `min(4, CPUs, (MemAvailable - 600 MiB) // 96 MiB)`, tree RSS capped at 96 MiB; measured
peak 18-31 MiB, under 1 s). After #3481 every compile/ruff UNVERIFIED at ship was a wait for a micro
slot held by a 1-3 file pytest run. A busy tiny queue or a cap kill continues on the micro path with
the wait and time that remain, so it is never a pass.

Bare `pytest` runs use the same lane (#3472): a serial run naming only 1-3 test files
(`tests/test_x.py[::node]`) takes a micro permit in its own queue (`micro/sessions`, never
slot 0, which stays free for ship checks) and is held to the same cap: exceeding it stops the
run with exit 3 and an UNVERIFIED message (rerun with `SMOOTHCAST_PYTEST_LANE=heavy`).
Directories, `-n`, 4+ files, testpaths and `SMOOTHCAST_BROWSER_SMOKE` runs stay heavy.

## Conflict-marker guard (#3441)

`agent.py ship` scans the files changed against develop with `scripts/ci/conflict_markers.py`. The scan takes no permit and also runs under `--skip-checks` and on the queue path. It exits 1 naming each file and line for a column-0 `<<<<<<< ` or `>>>>>>> ` line, or for `=======` / `|||||||` inside an open block. The fast CI lane runs the same check over the tracked tree. When a parse failure forces `impact_select` to select the full suite, it prints a `WARNING` naming the file.

## Browser-journey closure evidence (#3595)

The portable regression lanes always skip the opt-in real-browser suites (the files
`scripts/ci/major_browser_smoke.py` runs), and a skipped case is never a pass, so a
deferred-closure receipt that names one without a platform can never close. Name it
`linux:tests/test_major_browser_journeys_x.py[::test]` in `finish --defer-close --tests`.
`reconcile --check-tests` then checks that selector only against the
`browser-journeys-<sha>` JUnit uploaded by qualify-test's advisory "Browser journeys
(advisory evidence)" job in the same run. A missing artifact, a missing case, or a
failed, errored or skipped case still refuses, and the error says which. That job runs
`major_browser_smoke.py` on hosted Ubuntu with Chromium, never gates promotion and
never disqualifies the run. Portable selectors still need all three platforms.

## Live-node verification and host constraints

**Verified facts — do not re-investigate:**

- The every-30 s self-update only **stages**: its journal says *"boot service owns restart
  authority; disable it for maintenance. No update applied."* The gate
  (`setup/auto_update.py:decide_flip`) returns `wait` for a running primary (#1973/#2438) and
  applies a `restart_scope=="none"` candidate with no process action (#1976), so staging a
  develop build never drops a live stream.
- Promotion CI (qualify, regressions, browser journeys) runs on **GitHub-hosted** runners, not
  here; the self-hosted runner serves the private `gmanldn/smoothcast-runner` repo only.

**Confirm a clean session:** `systemctl --user show smoothcast-core -p NRestarts -p
ActiveEnterTimestamp` and `journalctl --user -u smoothcast-core --since <start>` — a clean run
adds no `smoothcast-core` restart.

**Known gap (owner-level):** `earlyoom` here is `--prefer ^(python3|...)$` and the node runs as
`python3` (`oom_score_adj=200`), so heavy local load under memory pressure can get it killed
and drop the stream; keep local load minimal until the core is excluded from `earlyoom`.


## Fake receiver test harness

**Fake receivers (#278):** `tests/fake_receivers.py` provides `FakeDlnaRenderer`
(loopback HTTP/SOAP; `allow_loopback()`) and `FakeCast` (POSIX `catt` stand-in).
Clock: `advance(seconds)`; script `fail`/`drop`/`go_offline`/`delay`; inspect
`calls`. Six DLNA profiles and loopback-only `fetch_media()` cover token media.
SSDP discovery uses loopback; CLI: `python3 tests/fake_receivers.py --help`. See
the [profile guide](fake_receivers.md); device testing remains required.

## UI action category regression contracts (#7413, #7550)

For each changed control, test the user-visible outcome through the real
handler/route, not a label, selector or mock call. Use an independent
state/permission/action matrix: allowed and refused, success, failure, repeat
clicks, repaint and recovery, for every equivalent pane or provider. Keep
deterministic action tests in Ring1 (real renderer, fake DOM and providers);
served-browser and HTTP qualification stays in Rings 2/3. A skipped test is
UNVERIFIED. Break a binding once to prove the test notices.
Reference: `tests/test_ring1_queue_actions.py`.


## Branding category regression contracts (#8042)

Treat branding as semantic categories rather than individual screenshots:
wordmarks, taglines, shared emblems, pane titles/navigation, accent and glow
roles, entry controls, and accessibility overrides. Maintain independent
inventories of equivalent surfaces (including splash and standalone screens).
Test the whole category on each change, with a documented exception for
intentional differences. Keep text/markup, registered token bindings and
negative controls in the existing Ring1 branding gate; retain computed
browser style, responsive geometry, reduced motion and forced-colour
qualification in higher rings. Rebranding should normally alter semantic
palette values, not dozens of selectors or hard-coded colours. Update an
owner-approved golden value deliberately, never weaken contrast or delete
an existing regression simply to make a new palette pass.
