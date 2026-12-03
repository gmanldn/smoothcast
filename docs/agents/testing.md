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
GTK runs where PyGObject loads and otherwise skips with a reason; optional
isolated public GTK uses `SELFHOSTED_GTK=1`, never the private runner. Manual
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

**Optional isolated GTK checks:** `python3 scripts/test_gui_isolated.py` checks
startup; `python3 scripts/gui_checks.py local-video-runtime` exercises generated,
muted media in `Gtk.Video` (play, seek, pause/resume, EOS, replay). They need
Xvfb/xauth and private XDG state. Never run inside pytest or on the active
desktop. Audible output and receiver handoff need device testing.

**MAJOR-release browser journeys (#2354):** a MAJOR transition (v3 first) is
not signed off until `python3 scripts/ci/major_browser_smoke.py` passes on the
exact SHA. It drives headless Chromium through `tests/test_major_browser_journeys*.py`
against a loopback room (production page, command fence and queue mixin;
`tests/browser_journeys.py`) and fails closed: missing Playwright/Chromium,
zero journeys or any skip is FAIL. It prints SHA, version and counts and writes
JUnit. Journeys are `e2e` + `major_browser`, skip in routine runs, abort
off-origin requests and assert host state plus page convergence. Needs
`python3 -m playwright install chromium`. `release_class.py` prints
`major=true|false`; MINOR/PATCH do not need it. Workflow wiring is owner-directed.

**Real-device tests:** need an intentionally available receiver and clear scope.
Never report Chromecast/DLNA, macOS or Windows native playback as verified from
portable CI alone; check device ownership, playlist lifecycle, subtitles and
error paths.

Keep full failing logs, concise success output, reproducible commands and
honest untested conditions.
