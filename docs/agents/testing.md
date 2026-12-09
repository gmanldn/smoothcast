# Agent testing and safety — never focus the user's desktop

**Non-negotiable:** routine tests must not launch SmoothCast, steal focus, alter
GNOME dock pins, discover/control the user's TV, or touch real media. Never use
`gtk-launch`, `./smoothcast` (except `--version`), plain
`python3 src/cast_control.py`, or bare `--self-test` in a test loop. Do not use
the user's live X11/Wayland display or desktop DBus.

**Granite 1 (owner 9 Dec 2026):** follow the [test-first contract](../GRANITE_1.md) on every change: red/green tests, preserve regressions and budgets, declare test impact, mutate critical contracts, smoke-test affected journeys. Unexecuted checks are UNVERIFIED.

**Test selection and evidence:** [test-impact preflight and decision matrix](../TEST_IMPACT.md).
Name unit/regression/mutation/smoke dispositions for each affected component.
Reuse dependency-keyed positive evidence where the existing rules allow it;
never reuse stale or negative results as passes. The initial validator is
preflight only, not a new mandatory CI job.

**Owner policy (28 Nov 2026):** lazy scheduling, not coverage/evidence.
Link behaviour to regressions (ideally red then green); run headless or record
UNVERIFIED. PR integration is not qualification. One source-bound PATCH per
ticket; on-demand changelog. MINOR/MAJOR need full regression cumulatively
since last qualified ancestor, even after superseding PATCHes. Proven baseline
red stays recorded; new/unclassified and mandatory failures block checked shipments.

**Clean-install (#4595):** [owner contract](preferences.md#clean-install-and-restart-contract) for launcher/setup/update: verified fresh source, quiesce before locks,
fresh same-SHA runtime, failure recovery, exact live SHA, restore scheduler.
Isolated Linux/macOS/Windows fixtures only; never clean the user's install.
Mocks are not native proof.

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
requires all three SHA-bound JUnit verdicts plus native package qualification.
The hosted portable suite runs without PyGObject on all three platforms and
reports GTK-dependent skips with a reason; no GTK lane exists. Manual
Verify, packaging, physical receivers and owner-only main integration are separate.

Use the [lazy closure queue](workflow.md#lazy-test-to-close-reconciliation).
`reconcile --check-tests` verifies named passing cases in exact-run JUnit.
Link issue, paths, tests and SHA; CI green alone is not acceptance.
Missing/skipped/pending/failed evidence is not a pass. Report platform gaps.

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

**Conflict markers (#3441):** ship/fast CI reject column-0 markers even with
`--skip-checks` (`scripts/ci/conflict_markers.py`; [details](../TESTING.md#conflict-marker-guard-3441)).

**Action integrity (#256):** every remote `uses:` in `.github/workflows/*.yml`
pins the immutable 40-character commit SHA with the upstream major as a comment
(`# v4`). `tests/test_actions_sha_pinning.py` scans all workflows.

**Fake receivers (#278):** `tests/fake_receivers.py`: `FakeDlnaRenderer`, `FakeCast`, `allow_loopback`, `advance(seconds)`. Never real devices. [Harness](../TESTING.md#fake-receiver-test-harness).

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

**Real-device tests:** intentionally available receiver and explicit scope only.
Portable CI is not native playback evidence; verify ownership, playlist,
subtitles and errors. Retain failing logs, reproducible commands and untested conditions.

## Host test permit (#3271)

All pytest runs take a host-wide permit weighted by worker count. Wait timeout (default 900 s) exits 3 UNVERIFIED. Never bypass for heavy runs; nested opt-out is host-load gated. See [TESTING.md](../TESTING.md#host-test-permits-3271-3444).

## Never disturb the live node or an active stream

The workstation may run a **live installed node** (`systemctl --user`, unit
`smoothcast-core`) serving an **external room source** to a real TV/speaker.
Never stop, restart or starve it.

- Keep the host permit: **one local test process at a time**; stand down under
  memory pressure. Never set `SMOOTHCAST_PYTEST_PERMIT=0` to force heavy/parallel tests.
- Never `systemctl --user restart/stop smoothcast-core`, target the live install
  with test ports/cast/mesh, or disable automatic activation to pass tests.
  Use private `PortalRig`/ephemeral ports; skip foreign HLS servers (#2284,
  #1987 `smoke-hls-port-collision`).

See [live-node verification and known host constraints](../TESTING.md#live-node-verification-and-host-constraints) for verified staging policy, restart audit and earlyoom warning.

A queued PR shown as GitHub "CONFLICTING" is expected noise; rebase only when the integration coordinator comments ([COORDINATION](../COORDINATION.md)).
