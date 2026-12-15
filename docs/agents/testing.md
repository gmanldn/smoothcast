# Agent testing and safety — never focus the user's desktop

**Canonical:** the runner snapshot cycle decides whether a build passed. Fixing a CI_BLOCKED ticket: cite `Refs #N`, add a regression test and a `Fast-gate: added|not-applicable <why>` commit line; never tag `vX.Y.0` or bump MINOR. See [canonical test system](../CANONICAL_TEST_SYSTEM.md).

**Non-negotiable:** routine tests never launch SmoothCast, steal focus, alter
GNOME pins, discover/control the user's TV or touch real media. Never use
`gtk-launch`, `./smoothcast` (except `--version`), plain
`python3 src/cast_control.py`, or bare `--self-test` in a test loop. Do not use
the user's live X11/Wayland display or desktop DBus.

**[Granite 1](../GRANITE_1.md):** test first; red/green, preserve regressions/budgets, declare impact, mutate critical contracts, smoke-test affected journeys. Unexecuted checks are UNVERIFIED.

**[Test-impact preflight and matrix](../TEST_IMPACT.md):** declare unit/regression/
mutation/smoke dispositions per affected component. Reuse dependency-keyed
positive evidence only as allowed; never stale/negative results as passes.
The object-only validator and the coordinator's declaration audit are non-gating: they report structure and self-reported evidence, not qualification. The [review tripwires](../TEST_IMPACT.md#review-tripwires) audit also runs there; answer findings with evidence.

**Owner policy (28 Nov 2026):** lazy scheduling. Link behaviour to regressions; run headless or record UNVERIFIED. PR integration is not qualification. MINOR/MAJOR need full regression since the last qualified ancestor. Proven baseline red stays recorded; new failures block checked shipments.

**Clean-install (#4595):** [owner contract](preferences.md#clean-install-and-restart-contract) for launcher/setup/update: verified fresh source, quiesce before locks,
fresh same-SHA runtime, failure recovery, exact live SHA, restore scheduler.
Isolated Linux/macOS/Windows fixtures only; never clean the user's install.
Mocks are not native proof.

**Setup import boundary (#690):** after bootstrap/installed-service import changes run `python3 -m pytest -q tests/test_no_sys_path_hacks.py tests/test_auto_update.py`; no `sys.path` mutation in setup modules.

Cumulative history, PATCH identity checks and strict qualification follow [release flow](../RELEASE_FLOW.md): superseded or skipped runs never qualify a SHA; MINOR/MAJOR need exact-SHA regression and native package evidence. Hosted portable tests run without PyGObject; GTK-dependent skips need reasons.

[Lazy closure](workflow.md#lazy-test-to-close-reconciliation):
`reconcile --check-tests` checks named cases in exact-run JUnit. Link issue,
paths, tests, SHA; CI green alone is not acceptance. Missing/skipped/pending/
failed evidence is not a pass. Report platform gaps.

Use headless lanes (`scripts/ci/test_scope.py`):

```sh
python3 -m compileall -q src scripts setup tests
ruff check src scripts setup tests smoothcast setup.py && mypy
python3 -m pytest -q tests/test_relevant_feature.py
python3 -m pytest -q tests -n auto  # optional comprehensive run
```

pytest runs at nice 19 with idle I/O so it never competes with the desktop or a
live cast (#2396); `SMOOTHCAST_TEST_PRIORITY=normal` opts out.
Collection strips desktop display/session handles; manual Verify sets
`SMOOTHCAST_TEST_CONTEXT=1`. Never remove these guards or repeatedly test
whether the GUI raises a window. Untested is not green. `tests/gui_source.py` gives source/AST UI assertions without GTK.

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


**Feature test notes** (network, installed artifact, preflight, screenshots,
process identity, cache privacy): [TESTING.md](../TESTING.md#per-feature-test-notes).
**No P0 waits on hardware:** acceptance uses fakes/loopback/emulation; real-device
evidence is recorded UNVERIFIED and tracked only in #208, never blocking.

**Isolated startup:** `python3 scripts/test_gui_isolated.py` checks startup.
Historical GTK media checks require Xvfb/xauth and private XDG state; never
run on the active desktop. The current headless browser/runtime is authoritative.
Audible output and receiver handoff need device testing.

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

## UI action category regression contracts (#7413, #7550)

For every changed interactive control, test the user-visible outcome and the
real handler/route, not merely the presence of a label, selector or mock call.
Define an independent state/permission/action matrix covering allowed and
refused actions, success, failure, repeated clicks, refresh/repaint and recovery.
Apply the same contract to each equivalent provider or pane variant. Keep
the deterministic action/authority tests in Ring1 where inexpensive; use
the real renderer with a fake DOM and fake external providers. Retain actual
served-browser, HTTP and snapshot qualification in Rings 2/3. A missing runtime
or skipped test is UNVERIFIED, not proof. For important changes, deliberately
break a binding or permission and demonstrate that the test detects it.
Queue acquisition reference: `tests/test_ring1_queue_actions.py`.

## Focused contributor checks

Run one to three focused test files through the bounded contributor command:

```sh
python3 scripts/agent_check.py tests/test_feature.py
python3 scripts/agent_check.py tests/test_feature.py tests/test_related.py --timeout 180
```

Targets are literal `tests/test_*.py` paths (no pytest options); budget 90 s,
`--timeout` 5–600. It uses the host permit; contention or timeout exits nonzero
`UNVERIFIED`. Full output is kept in the private worktree log. Not a ship receipt
or qualification verdict.

## Host test permit (#3271)

All pytest runs take a host-wide permit weighted by worker count; a wait timeout exits 3 UNVERIFIED. Never bypass it. See [TESTING.md](../TESTING.md#host-test-permits-3271-3444).

## Never disturb the live node or an active stream

A **live installed node** (`systemctl --user`, unit `smoothcast-core`) may
serve an **external room source** to a TV/speaker. Never stop, restart or starve it.

- Keep the host permit: **one local test process at a time**; stand down under
  memory pressure. Never set `SMOOTHCAST_PYTEST_PERMIT=0` to force heavy/parallel tests.
- Never `systemctl --user restart/stop smoothcast-core`, target the live install
  with test ports/cast/mesh, or disable automatic activation to pass tests.
  Use private `PortalRig`/ephemeral ports; skip foreign HLS servers (#2284,
  #1987 `smoke-hls-port-collision`).

[Live-node constraints](../TESTING.md#live-node-verification-and-host-constraints): staging policy, restart audit, earlyoom warning.

Queued PR "CONFLICTING" is expected; rebase only on coordinator request ([COORDINATION](../COORDINATION.md)).
