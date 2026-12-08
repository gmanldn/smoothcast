# Agent testing and safety — never focus the user's desktop

**Non-negotiable:** routine tests must not launch SmoothCast, steal focus, alter
GNOME dock pins, discover/control the user's TV, or touch real media. Never use
`gtk-launch`, `./smoothcast` (except `--version`), plain
`python3 src/cast_control.py`, or bare `--self-test` in a test loop. Do not use
the user's live X11/Wayland display or desktop DBus.

**Owner policy (28 Nov 2026):** lazy scheduling, not coverage or evidence.
Link behavioural changes to regression assertions (ideally red then green) and
run available headless checks before a PR or record UNVERIFIED. Ticket PRs may
merge without remote CI or hardware; merge is not qualification or acceptance.
Each ticket PR allocates one source-bound PATCH; the changelog is generated on
demand. Full regression is required for a MINOR/MAJOR transition since the last
qualified ancestor, even when a later PATCH supersedes a pending run. Proven
baseline failures stay recorded but do not block unrelated integration;
new/unclassified and mandatory integrity failures block checked shipments.

**Setup import boundary (#690):** run
`python3 -m pytest -q tests/test_no_sys_path_hacks.py tests/test_auto_update.py`
after changing bootstrap or installed-service imports. The auto-update systemd
unit sets its install root as `WorkingDirectory` and uses relative
`PYTHONPATH=setup:src`; keep that boundary in the unit generator instead of
adding `sys.path` mutations to setup modules.

`develop-regressions.yml` runs the portable suite on Linux, macOS and Windows
for selected heads; GitHub keeps the newest pending run per ref, so superseded
SHAs stay unqualified and installers may use an older qualified ancestor.
Version history is classified cumulatively from a green ancestor (or
pre-coalescing anchor) and skipped runs cannot hide transitions. A routine PATCH
needs only the lightweight identity verdict; a cumulative MINOR/MAJOR transition
requires all three SHA-bound JUnit verdicts plus Windows artifact qualification.
The hosted portable suite runs without PyGObject on all three platforms and
reports GTK-dependent skips with a reason; no GTK lane exists. Manual
Verify, packaging, physical receivers and owner-only main integration are separate.

Use the [lazy closure queue](workflow.md#lazy-test-to-close-reconciliation)
for implemented tickets awaiting verification. `reconcile --check-tests` reuses
exact-run JUnit and verifies named passing cases before closure. Link issue,
paths, tests and results to the SHA; CI green alone is not acceptance. Missing,
skipped, pending or failed qualification is not a pass. Preserve assertions and
report platform gaps.

When testing is requested, use the headless lanes (`scripts/ci/test_scope.py`):

```sh
python3 -m compileall -q src scripts setup tests
ruff check src scripts setup tests smoothcast setup.py && mypy
python3 -m pytest -q tests/test_relevant_feature.py
python3 -m pytest -q tests -n auto  # optional comprehensive run
```

pytest runs at nice 19 with idle I/O so it never competes with the desktop or a
live cast (#2396); `SMOOTHCAST_TEST_PRIORITY=normal` opts out.
The test harness strips desktop display/session handles at collection; manual
Verify sets `SMOOTHCAST_TEST_CONTEXT=1`. An untested change is not green. Never
remove these guards or run tests repeatedly to check whether the GUI raises a
window. `tests/gui_source.py` gives source/AST UI assertions without GTK.

**Manual CI checks (#250-#255, #260, #262):** `ruff check src scripts setup tests
smoothcast setup.py` fails on new violations; the 3.13 job gates
`--cov-fail-under=38` (raise, never lower). **Types (#251):** `mypy` gates only
`[tool.mypy] files`; widen by making `mypy src/<module>.py` clean, then listing
it. `pip-audit`, CodeQL, Dependabot and `.pre-commit-config.yaml` back this.
**Fuzzing:** `tests/test_fuzz_parsers.py` (Hypothesis, seeded) holds parsers to
their documented error; add each find as a regression.

**Conflict markers (#3441):** `agent.py ship` and the fast CI lane refuse column-0 conflict markers via `scripts/ci/conflict_markers.py`, even under `--skip-checks` ([details](../TESTING.md#conflict-marker-guard-3441)).

**Action integrity (#256):** every remote `uses:` in `.github/workflows/*.yml`
pins the immutable 40-character commit SHA with the upstream major as a comment
(`# v4`). `tests/test_actions_sha_pinning.py` scans all workflows.

**Fake receivers (#278):** `tests/fake_receivers.py` provides `FakeDlnaRenderer`
(loopback HTTP/SOAP; `allow_loopback()`) and `FakeCast` (POSIX `catt` stand-in).
Clock: `advance(seconds)`; script `fail`/`drop`/`go_offline`/`delay`; inspect
`calls`. Six DLNA profiles and loopback-only `fetch_media()` cover token media.
SSDP discovery uses loopback; CLI: `python3 tests/fake_receivers.py --help`. See
the [profile guide](fake_receivers.md); device testing remains required.

**Minimum FFmpeg (#242):** `ffmpeg_compat.require_supported_ffmpeg` runs a
bounded, GTK-free `ffmpeg -version` check before a receiver is replaced;
SmoothCast needs FFmpeg 5.0+ for `-readrate` and `scale:force_divisible_by`.
`tests/test_ffmpeg_version_guard.py` mocks subprocess calls and verifies
rejecting unknown, broken or older builds without sending Cast commands.

**macOS/Windows (#258):** `portable-tests-native` runs this suite there when the
manual workflow is invoked. A test that cannot pass is listed by exact id and
reason in `tests/platform_gaps.py` and skipped on that OS only; fix the cause and
delete the entry. "PRODUCT BUG" marks a SmoothCast defect, not a test quirk.
**CI FFmpeg integration (P0 #19):** `.github/workflows/verify.yml` runs real
subtitle/preflight/DLNA media tests after `scripts/ci/ensure_ffmpeg.py` provides
`ffmpeg`/`ffprobe` from signed Ubuntu packages within strict wall-time bounds; it
never suppresses install failures. Offline tests in
`tests/test_ffmpeg_ci_install.py` inject subprocess behaviour: **do not run
apt/sudo from pytest**; inspect the installer separately from playback on failure.


**Per-feature test notes** (network diagnosis, installed artifact, preflight,
screenshot, process identity, cache privacy): [TESTING.md](../TESTING.md#per-feature-test-notes).
**No P0 waits on hardware:** acceptance uses fakes/loopback/emulation; real-device
evidence is recorded UNVERIFIED and tracked only in #208, never blocking.

**Optional isolated GTK checks:** `python3 scripts/test_gui_isolated.py` checks
startup; `python3 scripts/gui_checks.py local-video-runtime` exercises generated,
muted media in `Gtk.Video` (play, seek, pause/resume, EOS, replay). They need
Xvfb/xauth and private XDG state. Never run inside pytest or on the active
desktop. Audible output and receiver handoff need device testing.

**Release browser gate (#2354, #2423, #4377):** MAJOR and 2.7 releases need
a clean exact-SHA PASS from `python3 scripts/ci/major_browser_smoke.py`.
It runs all opt-in browser suites and journeys on loopback Chromium.
Missing dependencies, zero cases or skips fail; dirty/narrowed runs are
UNQUALIFIED. Install Chromium with `python3 -m playwright install chromium`.
For 2.7 require strict Linux/macOS/Windows regressions, browser and simulated
receiver evidence; no baseline-red or applicable skip qualifies. Record
inapplicable or separately exercised tests with their reason/evidence.
See [release flow](../RELEASE_FLOW.md). Physical hardware is separate (#208).

**Real-device tests:** need an intentionally available receiver and clear scope.
Never report Chromecast/DLNA, macOS or Windows native playback as verified from
portable CI alone; check device ownership, playlist lifecycle, subtitles and
error paths.

Keep full failing logs, concise success output, reproducible commands and
honest untested conditions.

## Host test permit (#3271)

Every `pytest` run in this repo takes a host-wide `process_budget` permit (via the root
`conftest.py` and `scripts/ci/pytest_permit.py`), weight = the xdist worker count, so many
sessions cannot overload one machine. You will see `waiting for test permit ...` on stderr
while the pool is busy. If no permit is free within `SMOOTHCAST_PYTEST_PERMIT_WAIT` seconds
(default 900) the run exits 3 with `UNVERIFIED`; report it as UNVERIFIED, never as a pass.

Opt-out `SMOOTHCAST_PYTEST_PERMIT=0` is for nested runs only and is ignored when load1 > 12 or
MemAvailable < 1 GiB. Real-daemon files weigh more; identical runs are serialized. Ship checks run
impact-selected `-x` pytest, capped at 90 s, rest UNVERIFIED and deferred. Micro lane and tuning
(#3444): [TESTING.md](../TESTING.md#host-test-permits-3271-3444).

## Never disturb the live node or an active stream

This workstation runs a **live, installed SmoothCast node** (`systemctl --user`, unit
`smoothcast-core`) that may be serving a stream from an **external room source** to a real
TV/speaker. Development must never stop, restart or starve it.

- Keep the host test permit (above): **one local test process at a time**, stand down under
  memory pressure. Do **not** set `SMOOTHCAST_PYTEST_PERMIT=0` to force heavy or parallel runs.
- Never `systemctl --user restart/stop smoothcast-core`, never aim a test port, cast control
  or the mesh at the live install, and never disable automatic activation to make a test pass.
  Tests keep using private `PortalRig`/ephemeral ports (a foreign HLS server is skipped,
  #2284); the `smoke-hls-port-collision` lesson (#1987) is exactly what that prevents.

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

A queued PR shown as GitHub "CONFLICTING" is expected noise; rebase only when the integration coordinator comments ([COORDINATION](../COORDINATION.md)).
