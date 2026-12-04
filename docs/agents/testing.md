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
reports GTK-dependent skips with a reason. Optional isolated public GTK uses
`SELFHOSTED_GTK=1`, never the private runner. Manual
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

**Conflict markers (#3441):** `agent.py ship` scans the files changed against develop with `scripts/ci/conflict_markers.py`. The scan takes no permit and also runs under `--skip-checks` and on the queue path. It exits 1 naming each file and line for a column-0 `<<<<<<< ` or `>>>>>>> ` line, or for `=======` / `|||||||` inside an open block. The fast CI lane runs the same check over the tracked tree. When a parse failure forces `impact_select` to select the full suite, it prints a `WARNING` naming the file.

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

**MAJOR-release browser gate (#2354, #2423):** a MAJOR version enters `main`
only after `python3 scripts/ci/major_browser_smoke.py` prints PASS from a clean
checkout of the exact SHA. It runs every existing real-browser suite
(`SMOOTHCAST_BROWSER_SMOKE` opt-in: queue, refresh, screens, guest upload, live
poster) plus `tests/test_major_browser_journeys*.py`, whose room builds on
`PortalRig` (`tests/browser_journeys.py`). Missing Playwright/Chromium, zero
tests or any skip is FAIL; a dirty tree or narrowed run is UNQUALIFIED (exit 3).
Record the PASS line as `browser-journeys` evidence in
[release qualification](../RELEASE_QUALIFICATION.md); it is mandatory only when
MAJOR rises above `main`. Needs `python3 -m playwright install chromium`.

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

- A parent that already holds a permit (`process_budget.run_bounded`, `agent.py ship`,
  `batch_certify`) exports `SMOOTHCAST_PERMIT_HELD=1`; the child pytest then takes none.
- Opt out for a one-off (for example a test of the plugin itself): `SMOOTHCAST_PYTEST_PERMIT=0`.
- Edit the plugin logic only in `scripts/ci/pytest_permit.py`; keep the root `conftest.py`
  static, because any conftest change makes `impact_select` run the full suite.

### Micro lane for small checks (#3444)

`agent.py ship` runs compile, `ruff check` and serial pytest over 1-3 files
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
