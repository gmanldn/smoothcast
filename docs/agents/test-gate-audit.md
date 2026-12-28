# Test and gate audit (#699)

Snapshot of develop at 3c90e1b4. Owner of conftest/pytest config is #699 (not touched here).

## (a) Source-text tests

`tests/source_text_baseline.json` freezes the files that read production source
(`tests/test_no_source_text_tests.py`; the list may only shrink). It held **82**
files (not ~46); this change removes one, leaving **81**. Triage by reading usage:

| Class | Files | Verdict |
| --- | --- | --- |
| Extract a real method via `ast`/`main_window_methods`, `exec` it with fakes, assert behaviour (about 44 files, e.g. caller_media_paths, stale_runtime_notice, cast_shutdown, startup_cleanup, verified_hls_adoption) | KEEP | Behavioural: they run the shipped code, only the loader is source based. The ratchet regex over-counts them; refine it to ignore files that `exec` the extract (follow-up). |
| Pure structural AST lints (cast_control_install_calls, menu_item_inventory shortcut keys) | KEEP | Real invariants (call arity, web twin for every desktop key); already AST. |
| Substring/`.count()` asserts on method text (about 38 files; worst: panel_ui 25, installed_artifact_contract 20, playhead_projection 20, portal 14, shared_shortcuts 13, async_jobs 10, idle_chrome 9, network_route_gui 9) | CONVERT | Break on quote style, wrapping, renamed locals; several only pin an exact f-string. Convert to `tests/ast_lint.py` calls/keywords/ordering or to execution with fakes. |
| Asserting text of embedded web HTML/JS (`portal._HTML`) | KEEP, separate class | That is shipped product output, not source of Python behaviour; prefer a DOM/handler test later. |

Converted here (invariant kept, text pinning removed), new helper `tests/ast_lint.py`:

1. `test_error_codes_694_cast_control` - was `'"code"' in SRC` plus a negative substring; now AST lint that every literal `code="x.y"` anywhere in `src` is in `errors.CATALOGUE` (stronger), and left the baseline.
2. `test_capability_gate::test_cast_path_only_adds_the_gate...` - exact boolean-expression string; now AST: `gate_ok` is one AND operand of `direct_eligible`, no OR anywhere (gate can only remove direct play).
3. `test_async_av_ownership` volume/mute/preview domains - `.count('domain="transport"')`; now `domain=` keyword values of `Async.run` calls.
4. `test_cast_recovery::test_cast_failed_observes_before...` - `str.index` ordering; now call line ordering and call count.
5. `test_room_store::test_session_recovery_uses_the_room_queue_command` - substrings; now call present / `queue.append` absent.
6. `test_transport_feedback::test_speed_and_chapter_toasts...` - exact f-strings; now toast calls, message fragments, and a session/_closing staleness guard.
7. `test_recovery_banner` (two tests) - substrings in `cast_portal.py` / `cast_ui.py`; now dict-key/assignment AST.

Next conversions, in order: panel_ui, shared_shortcuts, installed_artifact_contract, playhead_projection, async_jobs, idle_chrome.

Out of baseline, new offender: `test_version_integrity.py` (commit 69a9d99d) now matches the ratchet regex, so `test_no_new_source_text_tests` is red on develop. Owner: whoever owns #2995; fix by using `version_parse` instead of reading `src/version.py`, or baseline it deliberately.

## (b) Size and line caps

| Gate | State at 3c90e1b4 | Verdict / owner |
| --- | --- | --- |
| `test_agent_token_efficiency` (AGENTS.md < 3500 chars) | Passes: 3483 chars, 17 chars headroom (earlier 3790 was fixed by another ticket). | Gate is right (token budget); fragile. Any AGENTS.md edit must trim elsewhere. AGENTS.md/CLAUDE.md owner ticket. Do not raise. |
| `test_complexity_budget` | Passes. | Baseline unchanged; no loosening. Owner of the module that grows. |
| `test_quality_gates` workflow hygiene | Passes. | No change. |
| `test_discovery_identity` | Passes (in baseline list for source reads only). | Convert its two source reads later (#699). |
| `test_no_new_raw_threads` | Already fixed. | None. |
| `test_no_new_source_text_tests` | Red: test_version_integrity (see above). | Code is wrong (new source read); owner #2995. |

Also red on develop, not touched here: `test_transport_feedback::test_chapter_feedback_only_after_receiver_accepts_seek` and `::test_plain_seek_remains_compatible_with_existing_handlers` fail with `NameError: reliability_metrics` (the exec scope in the test lacks a name `seek_to` now uses). Test scaffolding is wrong, not product code; add the name to the scope (follow-up).

No limit was raised or loosened in this change.

## (c) Flaky and timing tests

Host load average was 40-50 during this audit (parallel agents), the exact
condition that makes fixed deadlines flap.

- `tests/test_mesh_service.py` `wait_for` (app_hook tests): 6-10 s ceilings on thread start and mesh convergence, and `mesh_threads()` is process global. Fixed: ceiling floor 30 s (polling still returns immediately on success, so passing runs are not slower). Residual risk: `mesh_threads()` also sees threads leaked by earlier tests; needs per-test thread attribution (owner #699).
- `tests/test_encoder_supervised.py` SIGKILL test: wall-clock `time.time()` deadlines of 5-10 s. Fixed: monotonic clock, 30 s ceilings, `sup.wait(timeout=30)`.
- Candidates not changed (need own tickets): `time.sleep` heavy files test_portal_live_poster (10), test_task_runtime (8), test_growing_http (7), test_process_budget (6), test_portal_guest_upload_smoke (5), test_browser_range_transport (5), test_core_liveness (4); 18 files use `time.time()`. `test_mesh_service` uses fake portal port 8123 only as data (not bound).

## Top findings

1. Baseline is 82 source-reading files, not 46; about half are behavioural extract-and-exec.
2. Ratchet regex cannot tell exec-of-extracted-code from substring pinning; refine it.
3. About 38 files pin exact source substrings; convert in order above.
4. `test_version_integrity` is a new red ratchet on develop.
5. AGENTS.md has 17 chars of headroom under its 3500 cap.
6. Complexity, quality-gates and discovery-identity gates are green now; the earlier red reports are stale.
7. Mesh `wait_for` ceilings were too tight for a loaded host.
8. SIGKILL supervisor test used wall-clock deadlines.
9. Global-thread assertions (`mesh_threads()`) are cross-test coupled.
10. Several `time.sleep`-based tests remain; convert to events/injectable clocks.
