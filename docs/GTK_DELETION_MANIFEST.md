# GTK deletion manifest (#2007, steps 4-7)

Exact inventory of what the GTK removal touches, derived from the repository (AST import graph,
`tests/test_gtk_retirement.py` lists, workflow and packaging greps). Companion to
[GTK_RETIREMENT.md](GTK_RETIREMENT.md); it deletes nothing. `tests/test_gtk_deletion_manifest.py` keeps it
truthful: every `GTK_RUNTIME` module needs a row in section A, every path named in a backticked
table cell must exist (a deletion PR must update the row in the same change), and every test that
imports `gi` or a doomed module or `gui_source` must be listed in section B. Paths written
`new:src/x.py` are planned and are not checked.

Owner decisions (#2007, 3 Dec 2026): GTK is removed completely (code first, then CI and packaging);
MPRIS is ported to the daemon with dbus-fast; tray, notifications, global shortcuts and desktop
drag-drop are dropped; cutover is one step once `tests/test_headless_e2e.py` is fully green (no `xfail`).

## Headline counts

| Measure | Value |
|---|---|
| `GTK_RUNTIME` modules (import-time: `GTK_DEPENDENT` 3) | 43 modules, 11281 lines, plus `gi_lazy` (63); 29 modules import `gi_lazy` |
| Verdicts in A1 | DELETE 35, KEEP-EDIT 1, MOVE-FIRST 7 |
| Engine/helper modules only reachable through `cast_control` (A2) | 62 |
| Tests importing `gi`, a doomed module or `gui_source` (section B) | 152 files (65 import gi/doomed modules, 60 import `gui_source`, overlap counted once) |
| Tests using `gui_source` (reads GUI source text) | 60; these all break on deletion unless `GUI_MODULES` is cut first (risk 1) |
| Non-test scripts importing a doomed module | 1 (`scripts/gui_checks_child.py`: cast_control, mesh_ui, panel_ui, text_fit) |
| Modules named in `pyproject.toml` `py-modules` | 43 to remove (lines 79-516), plus A2 deletions |

Corrections to the brief, verified in the tree: `scripts/visual_gallery.py` is the GTK-free web-room
gallery (KEEP, `tests/test_visual_gallery.py` too); there is no tray code at all and no desktop
notification code (`src/notifications.py` is an in-app toast policy and explicitly never posts to the
shell); the only "global" shortcuts are window accelerators (`src/cast_control.py:480-485`,
`src/cast_ui.py:1071`); drag-drop is `src/cast_ui.py:305`, `src/music_import_ui.py:58`,
`src/queue_row_ui.py:121,132` (queue reorder; web has the `move` queue command, `src/room_service.py:277`).

## A. Source modules

Verdicts: **DELETE** safe once its importers (all doomed) are gone; **MOVE-FIRST** non-GTK logic must
land elsewhere before deletion; **KEEP-EDIT** stays and loses its GTK parts. "Outside importers" are
`src/`, `setup/`, `scripts/` and `sc.py` modules that are not themselves in `GTK_RUNTIME`.

### A1. `GTK_RUNTIME` (generated list; `gi_lazy` last)

| Module | Lines | Verdict | Outside importers | Test files importing | Disposition / what to move |
|---|---|---|---|---|---|
| `bookmark_ui` | 168 | DELETE | none | 1 | BookmarkUiMixin dialogs and seek callbacks; the GTK-free `bookmarks` model and portal bookmark commands stay |
| `cast_app_lifecycle` | 248 | MOVE-FIRST | none | 4 | move `AppLifecycleMixin.run`, `_publish_live_build`, `_publish_activation_ready`, `_record_activation_success`, `_open_web_ui_when_ready`, `_sample_developer_commands` to the daemon lifecycle (#3057 holds src/cast_app_lifecycle.py and src/sc.py); `_StaleRuntimeWindow`/`_show_stale_runtime_notice`/`_present_update_notice` need a portal banner; `_mpris_tick`/`_restart_mpris` go to the MPRIS HostAdapter |
| `cast_av` | 981 | MOVE-FIRST | none | 1 | keep volume (`_commit_volume`, `_nudge_volume`, `_reject_volume`, `_on_mute`), track/subtitle/picture choice (`_apply_*_choice`; `av_track_choice`/`av_picture_choice` are already GTK-free) and `_resolve_subs`/`_cached_subs` in the host; local preview and meter (`_start_preview`, `_start_local_meter`, `_play_locally`, `_local_stream`) are Gtk/Gst-only and die |
| `cast_control` | 1005 | DELETE | `scripts/gui_checks_child.py:30` | 2 | delete last: `main` (51 lines) and `_initialize_install_store` (15) become the daemon entry; `smoothcast_assets` already owns APP_ID/APP_NAME/ICON_NAME; scripts/install_desktop.py:16 and setup/managed_probe.py:17 (`APP_ENTRY`) name this file |
| `cast_discovery` | 482 | MOVE-FIRST | none | 0 | `DeviceDiscoveryController` scan/poll/`_observe_room_status`/`_add_cast_target`/`_device`/`_dlna_renderer`/`_volume_control_available` move to `device_discovery_core` (in flight under #2007, agent-887bbf8d) on top of `device_catalog_state` |
| `cast_lifecycle_actions` | 163 | DELETE | none | 2 | GTK menu actions only; `MainWindow` (`cast_control`) installs `LifecycleActionsController` beside the GTK-free `LifecycleController`, which no longer inherits it (#3339); `desktop_shortcuts` data is superseded by `shortcut_map` |
| `cast_portal` | 305 | MOVE-FIRST | none | 4 | `PortalController._portal_handle`/`_portal_dispatch`/`_refresh_portal`/`_stop_portal` bind to `HeadlessHost` (step 2.5; #3041 holds src/cast_portal.py); `_WindowSettingsEffects` (colour scheme, accent, density) is GTK theming and dies |
| `cast_portal_host` | 273 | MOVE-FIRST | none | 5 | `_shutdown_plan`/`_finish_shutdown`/`_stop_house_services` go to `lifecycle_core` (landed #3121); `_ensure_library_indexer`/`_ensure_mesh_library`/`_library_handles`/`_library_busy`/`on_library_folders_changed`/`_sync_portal_guest_roster`/`_apply_portal_activity` go to `new:src/portal_host_core.py`; `_sync_room_lock` uses `portal_room_lock`; widget sync dies |
| `cast_portal_room` | 112 | MOVE-FIRST | none | 5 | `_portal_apply_command`, `_rename_portal_room`, `_publish_portal_status`, `_portal_upload_target`, `reload_house_services`, `_sync_portal_activity_timer`, `_portal_apply_music_autogain` go to `new:src/portal_room_core.py`; `_show_portal_qr`/`_copy_portal_link`/`_refresh_portal_qr` die (QR becomes a portal endpoint) |
| `cast_queue` | 383 | MOVE-FIRST | none | 2 | `QueueController` submit/enqueue/remove/clear/`_save_room_checkpoint`/recents/`_pin_upload_paths` go to `new:src/queue_core.py` behind QueuePorts, moving code verbatim to keep `expected_revision` CAS; file choosers (`add_files`, `_files_chosen`, `open_video`) die |
| `cast_remote_url` | 33 | DELETE | none | 0 | only the GTK dialog glue remains (`_open_url`, `_add_youtube`, `_add_youtube_link`; `MainWindow` mixes it in). Moved: URL validation and the Cast send (`url_control`, #3400); the YouTube core (`src/link_add.py`, #3328); the window-state handoff `_cast_remote_url` (release the old session and local audio, mark the stream external) into the GTK-free `src/remote_url_handoff.py` (`RemoteUrlHandoffMixin`, which `SessionMixin` inherits, so `cast_session` no longer imports this module; the headless host adopts that mixin) |
| `cast_settings` | 235 | DELETE | none | 0 | `SettingsCardController` (`_on_loudness`, `_on_music_autogain`, `_sleep_fade_tick`): web settings catalogue and `sleep_fade` already own the logic; confirm `_sleep_fade_tick` has a host timer |
| `cast_ui` | 1655 | DELETE | none | 5 | UiMixin: the GTK window (1651 lines); no non-GTK importers |
| `cast_widgets` | 807 | DELETE | none | 10 | aliases only: `save_config`/`refresh_config`/`flush_config` -> `config_persistence`, `Async` -> `ui_async`, `fmt_time` -> `castctl.fmt_time`, `CONFIG_FILE`/`CONFIG_DIR` -> `paths`/`cast_path`, `ROOM_CHECKPOINT_FILE` -> `room_checkpoint_ui`; custom widgets SeekBar/BufferHealthGraph/LevelMeter/PreviewScreen die. Alias callers are rewired (`cast_portal_room` earlier; `cast_control`, `mesh_ui`, `preferences_ui` and `tests/test_mesh_ui_refresh.py` in #3395); only `cast_control` (CSS, `load_config`, import-time dispatcher and profile configuration) and the `cast_ui` widget imports remain, and both die with it |
| `cli` | 150 | KEEP-EDIT | `src/frozen_entry.py:8` | 12 | GTK-free dispatcher that must stay: drop the `import gi` package-check branch (lines 42-53), the `--self-test` guard (133-137) and replace the final `from cast_control import main` fall-through (139-140) with the daemon start; `frozen_entry.py` imports `cli.main` |
| `error_banner_ui` | 48 | DELETE | none | 1 | importers: `cast_app_lifecycle`:17, `cast_control`:40; the set-aside notice has a host room banner (`src/portal_host_store_notice.py`, #3403) and its desktop toast glue moved here (`announce_store_notice`, #3384), so `store_notice` is GTK-free; the `error_banner` model stays |
| `find_ui` | 144 | DELETE | none | 0 | FindController window; `find_results` and the portal find route stay |
| `gui_link_add` | 82 | DELETE | none | 0 | GTK dialog glue only (`add_link`/`_prefill`/`show_dialog`); the GTK-free core (`is_youtube`, `attach`, `submit`, `describe`, `unavailable_message`, `Submission`) moved to `src/link_add.py` (#3328); imported by `cast_remote_url` |
| `idle_chrome` | 125 | DELETE | none | 1 | fullscreen idle auto-hide |
| `interaction_benchmark` | 227 | DELETE | none | 1 | Xvfb driver (#627); also delete `interaction_probe`, scripts/interaction_latency_benchmark.py and its CI use (verify.yml:211) |
| `jank_ui` | 176 | DELETE | none | 1 | GLib scheduling; second-order: `stall_diagnostics` (only importer is jank_ui); `jank_watchdog` core is GTK-free, keep if core_liveness does not cover it |
| `library_folders_ui` | 118 | DELETE | none | 0 | folder-picker UI; `library_folders` model and portal folders panel stay |
| `mesh_heartbeat_ui` | 65 | DELETE | none | 0 | GTK Info card text; `mesh_heartbeat` model stays |
| `mesh_ui` | 328 | DELETE | `scripts/gui_checks_child.py:756` | 2 | NetworkPopover; models `node_profile`, `mesh_diagram` stay (web pane), `mesh_view_model` becomes second-order |
| `mpris` | 216 | DELETE | none | 1 | pure layer already moved to GTK-free `mpris_service` (re-exported here, with `DbusFastBus` and `start`/`stop`); what remains is `GioBus` (line 55), `WindowAdapter` (line 104) and `start(window)` (line 199): delete after the daemon starts `mpris_service` through a host adapter and `tests/test_mpris.py` imports `mpris_service`; importers: `cast_app_lifecycle` (`_restart_mpris`) and `cast_control._start_optional_services` (`mpris.start(window)`, line 720), so deletion is blocked until the GTK entry stops starting `mpris`; every `tests/test_mpris.py` case exercises `WindowAdapter`/`GioBus`, so the retarget is a pure deletion at that time; scenario 9 (#3338) and `dbus-fast` as a Linux dependency (pyproject lines 19, 44) already hold |
| `music_import_ui` | 296 | DELETE | none | 0 | import dialog; `music_import` scanner is GTK-free (second-order) |
| `network_activity_ui` | 122 | DELETE | none | 1 | widget; `network_activity` model stays (used by `portal_status_view`) |
| `panel_ui` | 416 | DELETE | `scripts/gui_checks_child.py:686` | 1 | PanelMixin; `text_fit` and `update_button` are only used from here |
| `peer_discovery_ui` | 64 | DELETE | none | 1 | mesh peer link rows |
| `picture_check` | 48 | DELETE | none | 0 | dialog helper, imported only by `preferences_picture_ui` |
| `playlist_ui` | 110 | DELETE | none | 0 | playlist chooser; `playlist_control` model stays |
| `preferences_diagnose_ui` | 41 | DELETE | none | 0 | native Preferences page |
| `preferences_link_ui` | 42 | DELETE | none | 0 | native Preferences page |
| `preferences_picture_ui` | 106 | DELETE | none | 1 | native Preferences page |
| `preferences_room_ui` | 131 | DELETE | none | 1 | native Preferences page |
| `preferences_tracks_ui` | 129 | DELETE | none | 0 | native Preferences page |
| `preferences_ui` | 309 | DELETE | none | 1 | PreferencesWindow; `settings_catalog` is the shared description |
| `preferences_update_ui` | 172 | DELETE | none | 0 | native Preferences page |
| `queue_row_ui` | 276 | DELETE | none | 0 | QueueRowController; second-order: `queue_row_accessibility`, `queue_prewarm_ui` |
| `queue_selection` | 46 | DELETE | none | 1 | after `cast_queue` moves (its only importer); QueueSelectionController is pre-cast preview selection |
| `selftest_hold` | 104 | DELETE | none | 2 | GUI self-test hold; `clipped_labels` is only for tests/test_selftest_hold_clipping.py |
| `text_fit` | 41 | DELETE | `scripts/gui_checks_child.py:613` | 0 | Gtk.Label shrink pass; used by `panel_ui` and scripts/gui_checks_child.py:613 |
| `update_button` | 299 | DELETE | none | 3 | UpdateButton; pure helpers (`should_check`, `label_for`, `available_label`, `next_badge_text`) overlap `update_status`/`portal_update_status`, keep the write/read identity tests (test_next_identity_badge) |
| `gi_lazy` | 63 | DELETE | none (29 doomed modules) | 1 | step 6: delete when `GTK_RUNTIME` is empty, with `GI_FREE_CONTROLLERS` and the lazy tests in tests/test_gtk_retirement.py |

Headless destinations already exist or are claimed: `lifecycle_core` (landed, #3121), `portal_status_view`,
`portal_host_ops`, `portal_room_lock`, `room_service`, `headless_owner`, `owner_loop`, `sc_core_daemon`; in
flight: #3041 (cast_portal), #3057 (cast_app_lifecycle, sc.py), #3070 (lifecycle_core), #3111 (mpris_dbus,
native_runtime), #2007 agent-887bbf8d (`device_discovery_core`). Landed since: `src/queue_core.py`, `src/portal_host_core.py`,
`src/portal_room_core.py`, `src/cast_host.py`, `src/device_discovery_core.py`; the remaining GTK modules delegate to them and shed code as they move.

Outside importers that block a plain delete today (the readiness ratchet in the test pins these; `cast_session` -> `cast_remote_url` was removed by the `remote_url_handoff` move):
`frozen_entry` -> `cli` (KEEP); `scripts/gui_checks_child.py` -> 4 modules (script is deleted).

### A2. GTK-free modules reachable only through the doomed set

Not in the ratchets because they never import `gi`, but after deletion nothing in `src/` imports them
(computed: every `src` importer is in `GTK_RUNTIME` or in this list, none in `setup/`/`scripts/`, and the
module is not reachable from the headless roots `SERVICE_CORE`, `cli`, `sc_core_daemon`, `web_launch`).
**ENGINE** = the session/lifecycle engine `HeadlessHost` re-hosts (step 2): do not delete, adopt. **UI** =
desktop-only, delete with the window. **REVIEW** = decide per row at cutover.
| Module | Class | src importers |
|---|---|---|
| `ab_repeat` | ENGINE | `playback_status_state` |
| `audio_monitor` | ENGINE | `cast_av`, `cast_control`, `cast_widgets` |
| `av_track_choice` | ENGINE | `cast_av` |
| `buffer_health` | UI | `cast_ui` |
| `capability_gate` | ENGINE | `cast_path` |
| `capability_plan` | ENGINE | `capability_gate`, `receiver_profiles` |
| `cast_ab_repeat_ui` | UI | `cast_session` |
| `cast_audio_sync` | ENGINE | `cast_control` |
| `cast_failure_code` | ENGINE | `cast_path`, `cast_session` |
| `cast_lifecycle` | ENGINE | `cast_control` |
| `cast_path` | ENGINE | `cast_session` |
| `cast_retry_ui` | UI | `cast_control` |
| `cast_session` | ENGINE | `cast_control` |
| `cast_session_controls` | ENGINE | `cast_session` |
| `cast_subtitle_files` | ENGINE | `cast_control` |
| `cast_subtitles` | ENGINE | `cast_control` |
| `cast_ui_timers` | ENGINE | `cast_control` |
| `desktop_failure_notice` | ENGINE | `cast_control`, `error_banner`; keep: the daemon's `portal_host_failures` drives it (#3413) |
| `device_catalog_state` | ENGINE | `cast_control` |
| `direct_probe` | ENGINE | `cast_path` |
| `donate` | UI | `cast_lifecycle_actions` |
| `error_banner` | ENGINE | `error_banner_ui` |
| `external_duration` | ENGINE | `external_duration_observation` |
| `external_duration_observation` | ENGINE | `cast_discovery` |
| `find_results` | UI | `find_ui` |
| `hls_pause_recovery` | ENGINE | `cast_session` |
| `hover_coalescer` | UI | `cast_widgets` |
| `idle_timers` | ENGINE | `cast_ui_timers` |
| `join_slate_policy` | ENGINE | `join_slate_ui` |
| `join_slate_ui` | UI | `cast_control`, `preferences_room_ui` |
| `library_runtime` | ENGINE | `external_duration_observation` |
| `link_diagnostics` | ENGINE | `preferences_link_ui`, `preferences_ui` |
| `music_autogain` | UI | `cast_settings` |
| `music_import` | ENGINE | `music_import_ui` |
| `notifications` | UI | `cast_ui` |
| `operation_state` | ENGINE | `cast_control` |
| `playback_status_state` | ENGINE | `cast_control` |
| `portal_service` | ENGINE | `cast_portal` |
| `portal_upload_recovery` | ENGINE | `cast_control` |
| `preflight` | ENGINE | `cast_path` |
| `preview_state` | ENGINE | `cast_control` |
| `queue_accessibility` | UI | `cast_ui` |
| `queue_prewarm_ui` | UI | `cast_control` |
| `queue_row_accessibility` | UI | `queue_row_ui` |
| `queue_splice` | UI | `cast_queue` |
| `queue_visibility` | ENGINE | `cast_queue` |
| `receiver_profiles` | ENGINE | `capability_gate` |
| `retry_component` | ENGINE | `cast_retry_ui`, `web_recovery` |
| `room_checkpoint_ui` | ENGINE | `cast_control` |
| `sleep_fade` | ENGINE | `cast_control`, `cast_ui_timers` |
| `slider_accessibility` | UI | `cast_av`, `cast_ui`, `cast_widgets` |
| `stall_diagnostics` | UI | `jank_ui` |
| `start_minimised` | UI | `cast_control` |
| `stream_health_view` | UI | `cast_ui` |
| `stream_watchdog` | ENGINE | `cast_control`, `cast_session`, `cast_ui_timers`, `playback_status_state` |
| `subtitle_restart` | ENGINE | `cast_session` |
| `ui_dispatcher` | UI | `cast_widgets` |
| `ui_theme` | UI | `cast_ui`, `cast_widgets` |
| `url_control` | ENGINE | `remote_url_handoff` |
| `utils` | ENGINE | `cast_path`, `cast_ui` |
| `video_settings` | ENGINE | `cast_av`, `cast_control` |
| `web_recovery` | REVIEW | `cast_retry_ui` |

Tags are a proposal from names and docstrings: confirm each by grep at PR time. `store_notice` (the
start-up notice producer) left this table: the host room banner `portal_host_store_notice` reaches it (#3403, #3384).

### A3. Non-module references to update with the deletions

| Where | What |
|---|---|
| `pyproject.toml` | `py-modules` list lines 79-516 (every doomed module and A2 deletion); `[project.optional-dependencies] gtk` lines 34-38 (`PyGObject>=3.46`); `description` line 8; add `dbus-fast` to dependencies. Guarded by `tests/test_headless_import_smoke.py` and `tests/test_installed_artifact_contract.py` |
| `docs/complexity-baseline.json` | per-file line counts for deleted modules (`cast_control.py` 987 at line 43); refresh with `scripts/ci/complexity_report.py --write-baseline` (the allowed refresh) |
| `tests/gui_source.py` | `GUI_MODULES` (36 entries) and `MIXIN_CLASSES`: cut or tolerate missing files first (risk 1) |
| `tests/source_text_baseline.json` | test file names only; remove deleted tests |
| `scripts/ci/lint_silent_except.py:20-26`, `scripts/ci/control_plane_scope.py:17`, `scripts/ci/import_budget.py:29` | module lists / `ENTRY = "cast_control"`; retarget to the daemon |
| `docs/agents/*`, `docs/INVARIANTS.md`, `docs/ASYNC_WORKERS.md`, `docs/MESH_DESIGN.md`, `docs/RELIABILITY.md`, `docs/CLIENT_COHERENCE.md`, `docs/UPDATE_ARCHITECTURE.md`, `docs/WEB_DESKTOP_PARITY.md`, `docs/SmoothCast_Manual.md`, `docs/AGENT_REFERENCE.md`, `docs/AGENT_TOKEN_EFFICIENCY.md`, `README.md`, `setup/README.md` | name doomed modules (word match); docs under `docs/agents/` are size-capped by `tests/test_agent_token_efficiency.py`, so edit by deleting lines, never by adding |

## B. Tests

DELETE = asserts only GTK behaviour; PORT = logic survives, retarget to the GTK-free seam (or drop the
GTK cases); KEEP-EDIT = stays, a few lines change; KEEP = unaffected. B1 and B2 are hand-classified from
the test bodies. B3 is a static heuristic (a measured run with `GUI_MODULES` cut did not finish under fleet load, so
verify by running each file after PR 1 of section E).

### B1. Tests that import `gi` or a doomed module

| Test | Class | Reason |
|---|---|---|
| `tests/conftest.py` | KEEP-EDIT | drop the gi import probe and the GTK skip/strict policy (lines ~366-408) once no test needs gi |
| `tests/gui_shortcuts.py` | DELETE | helper over cast_ui accelerators; only GTK tests use it |
| `tests/test_agent_symbols.py` | KEEP-EDIT | fixture imports `from cast_queue import move` (line 42); point it at a surviving module |
| `tests/test_agent_token_efficiency.py` | KEEP-EDIT | budget table names cast_control/cast_ui/cast_queue/cast_portal/cast_widgets and imports MainWindow; drop those rows |
| `tests/test_back_to_start.py` | DELETE | asserts the GTK Home action wiring in cast_ui |
| `tests/test_bookmarks_ui.py` | DELETE | bookmark_ui dialog callbacks; web bookmarks are covered by portal command tests (verify at PR time) |
| `tests/test_buffer_health.py` | PORT | imports BufferHealthGraph from cast_widgets for 1 test; buffer_health model tests stay, drop the widget test [1 of 7 tests name a doomed module] |
| `tests/test_cast_control_robustness.py` | DELETE | cast_control argv/close paths (#626) |
| `tests/test_cast_shutdown.py` | PORT | 13 lifecycle tests drive cast_app_lifecycle/cast_portal mixins; retarget to lifecycle_core/HeadlessHost shutdown (#3121 landed lifecycle_core) [1 of 13 tests name a doomed module] |
| `tests/test_cli_api.py` | KEEP-EDIT | cli stays (GTK-free dispatcher); no change expected |
| `tests/test_cli_control.py` | KEEP-EDIT | cli stays; no change expected |
| `tests/test_control_api.py` | KEEP-EDIT | cli stays; no change expected |
| `tests/test_demo_cli_guard.py` | KEEP-EDIT | asserts --demo never launches the GTK app; reword to the daemon target |
| `tests/test_demo_entrypoint_guard.py` | KEEP-EDIT | demo entry guard; retarget the launch target from cast_control to the daemon |
| `tests/test_error_banner.py` | PORT | error_banner model stays; tests that import error_banner_ui (glue) go [1 of 8 tests name a doomed module] |
| `tests/test_error_codes_694_cli.py` | KEEP-EDIT | cli stays |
| `tests/test_error_codes_694_lifecycle.py` | PORT | catalogued code for cast_app_lifecycle publish failure; keep the assertion on the replacement module [1 of 1 tests name a doomed module] |
| `tests/test_error_codes_694_portal_host.py` | PORT | catalogued code for cast_portal_host shutdown logging; keep on portal_host_core [1 of 1 tests name a doomed module] |
| `tests/test_failure_boundary.py` | KEEP-EDIT | cli stays |
| `tests/test_frozen_runtime.py` | KEEP-EDIT | cli stays; check package-check assertions once gi is dropped from cli |
| `tests/test_gtk_retirement.py` | KEEP-EDIT | shrink lists in every deletion PR; delete with gi_lazy at the end (step 6) |
| `tests/test_gui_a11y_walk.py` | DELETE | AT-SPI walk isolation guard and selftest_hold; GUI only |
| `tests/test_host_room_lock_2887.py` | PORT | host lock/unlock via cast_portal_host seam; retarget to portal_room_lock/portal_host_core [1 of 7 tests name a doomed module] |
| `tests/test_hw_encoder_state.py` | KEEP-EDIT | cli stays |
| `tests/test_idle_chrome.py` | DELETE | fullscreen idle-chrome auto-hide, GTK only |
| `tests/test_idle_timers.py` | PORT | idle_timers policy stays if the daemon uses it; only the cast_portal_room timer case needs retargeting [2 of 7 tests name a doomed module] |
| `tests/test_import_budget.py` | KEEP-EDIT | importorskip(gi) at line 96 and the startup_timeline-before-gi ordering at line 155 go; ENTRY cast_control in scripts/ci/import_budget.py retargets to sc_core_daemon |
| `tests/test_install_store.py` | PORT | 3 of 43 tests build AppLifecycleMixin hosts for activation-ready/record_activation; retarget to the daemon lifecycle, keep the rest [3 of 43 tests name a doomed module] |
| `tests/test_install_store_startup.py` | KEEP-EDIT | references cast_control startup init; retarget to the daemon |
| `tests/test_interaction_benchmark.py` | DELETE | Xvfb interaction benchmark driver |
| `tests/test_jank_ui.py` | DELETE | GLib scheduling around the jank detector (jank_ui) |
| `tests/test_jank_watchdog.py` | PORT | jank_watchdog core is GTK-free; one test imports cast_widgets, retarget or drop it [3 of 14 tests name a doomed module] |
| `tests/test_keyboard_journey.py` | DELETE | keyboard-only GTK journey (cast_lifecycle_actions) |
| `tests/test_library_index.py` | KEEP-EDIT | cli stays |
| `tests/test_link_acquisition.py` | KEEP-EDIT | cli stays |
| `tests/test_lifecycle_core.py` | KEEP-EDIT | lifecycle_core is GTK-free and stays; `gi` appears only in a blocked-import subprocess probe (line 212) |
| `tests/test_mesh_security.py` | KEEP-EDIT | no change: 'gi' appears only in a forbidden-import blocklist (line 230) |
| `tests/test_mesh_ui_acquisition.py` | DELETE | network popover opt-ins (mesh_ui) |
| `tests/test_mesh_ui_refresh.py` | DELETE | GTK event-loop non-blocking read in mesh_ui |
| `tests/test_mpris.py` | PORT | imports `mpris` (re-export shim); retarget to `mpris_service`, drop GioBus/WindowAdapter cases [17 of 17 tests name a doomed module] |
| `tests/test_network_activity.py` | DELETE | network_activity_ui widget; the network_activity model has its own tests (verify) |
| `tests/test_network_routes.py` | KEEP-EDIT | cli stays |
| `tests/test_next_identity_badge.py` | PORT | write/read side of next-build identity is logic; header badge (update_button) goes; keep non-widget tests [0 of 12 tests name a doomed module] |
| `tests/test_no_default_device.py` | PORT | no hard-coded receiver (#239): port the contract to HeadlessHost/discovery core, drop cast_widgets import [1 of 7 tests name a doomed module] |
| `tests/test_node_profile_diagram.py` | PORT | node_profile/mesh_diagram are GTK-free and stay; the one case that renders through mesh_ui (line 79-80) goes [3 of 22 tests name a doomed module] |
| `tests/test_owner_loop.py` | KEEP-EDIT | owner_loop is GTK-free; the gi reference is an equivalence check against GLib, drop it with GLib |
| `tests/test_picture_adjustments.py` | PORT | pure picture-adjustment contracts; two cast_widgets imports are for the preview widget, drop them [2 of 12 tests name a doomed module] |
| `tests/test_playhead_projection.py` | PORT | projection tests run in node; one case builds PortalHostController._portal_timing, retarget to portal_host_core [2 of 16 tests name a doomed module] |
| `tests/test_portal.py` | PORT | 2 of 85 tests import cast_portal/cast_portal_room (_portal_handle auth, copy-link); retarget to the headless host, keep the rest [3 of 85 tests name a doomed module] |
| `tests/test_portal_activity.py` | PORT | early-cast reconciliation and peer_discovery_ui; retarget to portal_host_core, drop the peer_discovery_ui widget cases [3 of 16 tests name a doomed module] |
| `tests/test_portal_cast_entry.py` | PORT | PortalRoomController browser entry; retarget to portal_room_core [1 of 6 tests name a doomed module] |
| `tests/test_portal_service.py` | PORT | PortalController supervisor adapter test; bind to HeadlessHost (step 2.5) [2 of 6 tests name a doomed module] |
| `tests/test_preferences_storage_folder.py` | DELETE | native Preferences storage-folder row (preferences_room_ui); web row is in the settings catalogue |
| `tests/test_preview_screen_draw_text.py` | DELETE | cairo PreviewScreen draw (cast_widgets) |
| `tests/test_queue_port.py` | PORT | QueuePort contract runs against QueueController and QueueSelectionController; keep the component implementations, drop the GTK ones [2 of 6 tests name a doomed module] |
| `tests/test_receiver_memory.py` | KEEP-EDIT | cli stays |
| `tests/test_room_glance.py` | DELETE | desktop player layout (cast_ui) |
| `tests/test_selftest_hold_clipping.py` | DELETE | clipped_labels for the GTK self-test |
| `tests/test_service_reload.py` | PORT | sc.py relaunch bounces services via cast_portal_room.reload_house_services; retarget to portal_room_core [0 of 8 tests name a doomed module] |
| `tests/test_settings_host_dispatch.py` | PORT | host-only settings dispatch on the GTK owner; retarget to HeadlessHost, drop the GTK-thread cases [6 of 16 tests name a doomed module] |
| `tests/test_settings_key_literals.py` | KEEP-EDIT | typed-settings ratchet scans cast_widgets; remove it from the scanned set |
| `tests/test_shortcuts_cheatsheet.py` | DELETE | cheatsheet covers installed GTK accelerators (desktop_shortcuts); shortcut_map has its own tests |
| `tests/test_start_minimised.py` | DELETE | AppLifecycleMixin window presentation (#2100); start_minimised policy goes with the stopgap |
| `tests/test_ui_tokens.py` | PORT | corner-radius scale shared by web and GTK (#708): keep the web half, drop the panel_ui half [1 of 13 tests name a doomed module] |
| `tests/test_update_button.py` | DELETE | GTK update button states |
| `tests/test_update_stuck_state.py` | DELETE | GTK update button never silently dead; web update_action covered by test_update_action |
| `tests/test_update_verification.py` | PORT | opt-out and signature-verified fast-forward (cast_widgets imported for config); retarget to config_persistence [1 of 19 tests name a doomed module] |
| `tests/test_volume_feedback.py` | PORT | acknowledged volume feedback (cast_av); retarget to the host volume path [0 of 4 tests name a doomed module] |
| `tests/test_window_geometry_persistence.py` | DELETE | window geometry (cast_ui/cast_widgets) |

### B2. Tests tied to GTK tooling, parity inventories and second-order desktop modules

| Test | Class | Reason |
|---|---|---|
| `tests/test_a11y_audit.py` | DELETE | second-order: a11y_audit/AT-SPI walker feed, GTK-only (confirm importers at PR time) |
| `tests/test_a11y_inventory.py` | DELETE | static inventory of GTK widgets lacking accessible names |
| `tests/test_action_parity.py` | KEEP-EDIT | registry vs each surface: drop the native surface, keep web/CLI/MPRIS columns |
| `tests/test_block_gui_launch.py` | DELETE | GUI-launch hook; retire last (step 7) with scripts/claude_hooks/block_gui_launch.py |
| `tests/test_build_windows_msi.py` | KEEP-EDIT | MSYS2/UCRT64 prerequisite checks change (native Windows build needed) |
| `tests/test_claude_code_config.py` | KEEP-EDIT | CLAUDE.md shape and hook; edit when the hook is retired |
| `tests/test_desktop_failure_notice.py` | KEEP | the bridge stays: the daemon reports escaped failures to the host page through it (#3413) |
| `tests/test_desktop_failure_notice_coverage.py` | KEEP | same module as above |
| `tests/test_desktop_integration.py` | KEEP-EDIT | GTK dock/app-id integration: keep the desktop-entry/launcher checks, drop GApplication id coupling |
| `tests/test_dlna_gui.py` | KEEP-EDIT | gui_source: DLNA vs Cast dispatch; result in B3 |
| `tests/test_flatpak_manifest.py` | KEEP-EDIT | update to the new runtime/smoke command (step 7) |
| `tests/test_gtk_actions.py` | DELETE | GTK3-only window API and unregistered menu action guard |
| `tests/test_gtk_ci_deps.py` | DELETE | mocked scripts/ci/install_gtk_import_deps.py; delete with the script (step 7); verify.yml:101 runs it |
| `tests/test_gui_a11y_walk.py` | DELETE | AT-SPI walk for the GTK window |
| `tests/test_gui_checks_script.py` | DELETE | scripts/gui_checks.py pure parts; delete with the script (step 7) |
| `tests/test_gui_test_safety.py` | DELETE | src/gui_test_safety.py and the cli --self-test refusal; delete both with cast_control (verify.yml:440 runs it) |
| `tests/test_headless_gi_static_ratchet.py` | KEEP-EDIT | keep until step 6; ALLOWED_GI_REFERENCES stays empty; delete with gi_lazy |
| `tests/test_headless_import_smoke.py` | KEEP-EDIT | 'imports or fails only for want of GTK' allowance goes; py-modules list shrinks with deletions |
| `tests/test_isolated_smoke_cleanup.py` | DELETE | scripts/test_gui_isolated.py scratch-cleanup race (step 7) |
| `tests/test_managed_probe.py` | KEEP-EDIT | SMOOTHCAST_REQUIRE_GTK cases (lines 26, 55, 159, 173) go with the probe's GTK check |
| `tests/test_menu_item_inventory.py` | DELETE | reads src/cast_ui.py and src/bookmark_ui.py directly (lines 16, 141); breaks on deletion |
| `tests/test_msi_adverse_matrix.py` | KEEP-EDIT | no direct change expected; re-run after payload change |
| `tests/test_native_button_inventory.py` | DELETE | native vs web button inventory scans src/*.py for gi_lazy users; vacuous once GTK is gone (parity ratchet retired with the native UI) |
| `tests/test_native_runtime_manifest.py` | KEEP-EDIT | setup/native_runtime.py persists the native GTK runtime; keep only if the manifest is repurposed, else delete (step 7) |
| `tests/test_network_route_gui.py` | KEEP-EDIT | gui_source: route-check coordination; result in B3 |
| `tests/test_owner_ci_policy.py` | KEEP-EDIT | asserts CI policy strings incl. SELFHOSTED_GTK; edit with the lane removal |
| `tests/test_panel_ui.py` | DELETE | player and side-panel layout (panel_ui) |
| `tests/test_prefs_row_inventory.py` | DELETE | globs src/*preferences*ui.py (line 22); empty after deletion |
| `tests/test_python_floor_ci.py` | KEEP-EDIT | asserts portable tests run without GTK; keep, reword |
| `tests/test_setup_bootstrap.py` | KEEP-EDIT | bootstrap GTK probing (GUI_CHECK, gtk_required, gui_ok) goes; 43 tests, a handful touch GTK |
| `tests/test_stale_runtime_notice.py` | PORT | cast_app_lifecycle stale-runtime handler (#540): needs a headless equivalent (portal banner) before deletion [2 of 9 tests name a doomed module] |
| `tests/test_ux_copy_lint.py` | KEEP-EDIT | keep portal/message lint; drop the GTK label paths with ux_copy_lint.GTK_LABELS |
| `tests/test_visual_design.py` | DELETE | live UI wiring via gui_source plus cast_control/cast_ui (see B3 result) |
| `tests/test_web_desktop_parity.py` | KEEP-EDIT | drop native-side comparisons; KNOWN_GAPS stale entries are ignored by design |
| `tests/test_web_gtk_parity.py` | KEEP-EDIT | keep the web hero-card vocabulary half; drop assertions against GTK source |
| `tests/test_windows_msi_authoring.py` | KEEP-EDIT | check forbidden-construct and runtime assertions after GTK payload removal (native Windows build needed) |

### B3. Tests that only read GUI source through `tests/gui_source.py`

| Test | Class | Reason (heuristic) |
|---|---|---|
| `tests/test_async_av_ownership.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_audio_only_media.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_audio_tracks.py` | REVIEW | names doomed module(s) `cast_widgets`: delete the assertions on them, retarget the rest |
| `tests/test_backlog_regressions.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_capability_gate.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_cast_backend.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_cast_controls_during_discovery.py` | REVIEW | names doomed module(s) `cast_control`, `cast_discovery`: delete the assertions on them, retarget the rest |
| `tests/test_cast_preflight_preservation.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_cast_recovery.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_cast_retry_action.py` | REVIEW | names doomed module(s) `cast_control`: delete the assertions on them, retarget the rest |
| `tests/test_chapter_navigation.py` | REVIEW | names doomed module(s) `bookmark_ui`, `cast_control`, `cast_queue`, `cast_ui`: delete the assertions on them, retarget the rest |
| `tests/test_direct_failover_probe.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_discovery_identity.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_dlna_discovery_budget.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_ffmpeg_version_guard.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_film_screenshot_selection.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_historical_features.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_hls_recovery.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_issue_report.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_join_slate_ui.py` | REVIEW | names doomed module(s) `cast_discovery`, `cast_widgets`, `preferences_room_ui`, `preferences_ui`: delete the assertions on them, retarget the rest |
| `tests/test_launch_singleton.py` | REVIEW | names doomed module(s) `cast_app_lifecycle`, `cast_control`: delete the assertions on them, retarget the rest |
| `tests/test_motion_video.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_playback_state.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_player_action_safety.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_playlist_chooser.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_playlist_control.py` | REVIEW | names doomed module(s) `cast_queue`, `queue_row_ui`: delete the assertions on them, retarget the rest |
| `tests/test_portal_media_info.py` | REVIEW | names doomed module(s) `cast_widgets`: delete the assertions on them, retarget the rest |
| `tests/test_precast_preview.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_preferences_behaviour.py` | REVIEW | names doomed module(s) `preferences_picture_ui`, `preferences_tracks_ui`, `preferences_ui`, `preferences_update_ui`: delete the assertions on them, retarget the rest |
| `tests/test_preflight.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_preview_meter_and_restart.py` | REVIEW | names doomed module(s) `cast_av`, `cast_ui`, `cast_widgets`: delete the assertions on them, retarget the rest |
| `tests/test_queue_metadata.py` | REVIEW | names doomed module(s) `cast_queue`: delete the assertions on them, retarget the rest |
| `tests/test_receiver_target_lock.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_responsive_wiring.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_restart_settings.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_room_checkpoint_ui.py` | REVIEW | names doomed module(s) `cast_control`: delete the assertions on them, retarget the rest |
| `tests/test_room_store.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_selftest_hygiene.py` | REVIEW | names doomed module(s) `cast_control`: delete the assertions on them, retarget the rest |
| `tests/test_sparse_thumbnail_cache.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_stop_acknowledgement.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_stream_watchdog.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_subtitle_preview.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_subtitle_restart.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_subtitle_workflow.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_transport_feedback.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_transport_serialization.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_url_cast_ownership.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_verified_hls_adoption.py` | KEEP | no doomed module named; reads engine source via `gui_source`: retarget once `GUI_MODULES` is cut (static heuristic, not measured) |
| `tests/test_version_integrity.py` | REVIEW | names doomed module(s) `cli`: delete the assertions on them, retarget the rest |

B3 totals: KEEP 35, REVIEW 14.

B3 result (#3170, measured, not heuristic): all 60 files that import `gui_source` (49 here, 11 in B1/B2) now declare
what happens when GUI modules are gone. `tests/test_gui_source_tolerance.py` fails any new reader without
`requires_gui_modules(...)` and caps the tolerance-skipped file count (48, only shrinks). Verified by copying the tree,
deleting every A1 DELETE/MOVE-FIRST module plus the GUI_MODULES UI rows, and running the 60 files: pass or skip with
reason `native GUI source X no longer exists`, never a silent pass. Classes: (a) retargeted at GTK-free owners
(`lifecycle_core`, `portal_host_core`) with the same assertion strength: 8 assertions in `test_dlna_gui`,
`test_cast_backend`, `test_portal`, `test_portal_media_info`; (b) tolerance-skipped, 48 files (245 tests or files,
names taken from the keys each test reads; text-scanning tests use `"doomed"` = any doomed module); the 12 files that
read only surviving ENGINE modules need no skip (`requires_gui_modules()` with no names). (c) uncertain: the 40
`"doomed"` tests; retarget them when the module that owns their text moves. Later PRs that move a module must
retarget its tests (preferred) and then shrink the cap.

Also named: `tests/gui_source.py` (helper, retire with the last user), `tests/test_gtk_deletion_manifest.py`
(this ratchet; keep). Parity ratchets named in GTK_RETIREMENT (`tests/test_web_desktop_parity.py`,
`tests/test_prefs_row_inventory.py`, `tests/test_menu_item_inventory.py`,
`tests/test_native_button_inventory.py`) are never red on deletion by design for stale gap entries, but three of them
read the native source files directly (B2) and must be deleted in the cutover PR.

## C. Scripts and CI

### C1. Scripts

| Path | Verdict | Detail |
|---|---|---|
| `scripts/gui_checks.py`, `scripts/gui_checks_child.py`, `scripts/gui_a11y_walk.py`, `scripts/test_gui_isolated.py` | DELETE | Xvfb/GTK harnesses. `gui_checks_child.py` imports cast_control (30), text_fit (613), panel_ui (686), mesh_ui (756). Tests: B2 `test_gui_checks_script`, `test_gui_a11y_walk`, `test_isolated_smoke_cleanup` |
| `scripts/interaction_latency_benchmark.py` | DELETE | native GTK budget (#627); `verify.yml:211` runs its test |
| `scripts/ci/audit_accessible.py` | DELETE | static GTK widget accessible-name inventory (line 65 looks for `from gi.repository`); pairs with `tests/test_a11y_inventory.py` |
| `scripts/ci/install_gtk_import_deps.py` | DELETE | used by `verify.yml:321` and `develop-regressions.yml:123`; pairs with `tests/test_gtk_ci_deps.py` |
| `scripts/ci/fix_macos_pillow_harfbuzz.py` | DELETE | exists only because GTK4 needs hb-glib; caller `scripts/build_release.py:89` |
| `scripts/ci/ux_copy_lint.py` | KEEP-EDIT | drop the `GTK_LABELS` table (lines 17-22) and Gtk call patterns; portal/message lint (`ERROR_TYPES`, `BANNED`) stays; `verify.yml:115` |
| `scripts/visual_gallery.py` | KEEP | GTK-free web-room gallery (docstring lines 4-6), contrary to the brief; `tests/test_visual_gallery.py`, `test_visual_diff.py` stay |
| `scripts/build_release.py` | KEEP-EDIT | lines 4-5 and 38-43 require importable `gi`/Gtk/Adw before building; line 89 HarfBuzz replacement |
| `scripts/install_desktop.py` | KEEP-EDIT | line 5 and 16 (`APP_ID` "must equal src/cast_control.py:APP_ID"); desktop entry Exec already web-first (line 75) but must start the daemon |
| `scripts/ci/import_budget.py` | KEEP-EDIT | `ENTRY = "cast_control"` (line 29): measure `sc_core_daemon`; `tests/test_import_budget.py` |
| `scripts/ci/lint_silent_except.py`, `scripts/ci/control_plane_scope.py` | KEEP-EDIT | drop deleted modules from the lists (lines 20-26, 17) |
| `scripts/ci/release_qualification.py` | KEEP-EDIT | remove the `"gtk-isolated"` lane (line 35); `tests/test_release_qualification.py` |
| `scripts/ci/verify_installed_artifact.py`, `scripts/ci/windows_payload.py`, `scripts/ci/smoke_windows_msi.py` | KEEP-EDIT | assert/skip-lists mention GTK/MSYS2 (lines 53, 85, 189; 29; 146); re-verify after the payload shrinks (native build) |
| `scripts/headless_e2e.py` | KEEP | the cutover gate driver; blocks `gi` |
| `scripts/claude_hooks/block_gui_launch.py`, `.claude/settings.json`, `CLAUDE.md:12`, `AGENTS.md:54` | DELETE/EDIT last | retire with the last GTK launcher; `tests/test_block_gui_launch.py`, `tests/test_claude_code_config.py` |
| `scripts/agent_context.py` | KEEP-EDIT | router keyword text mentions GTK/Xvfb (lines 35-40); `tests/test_agent_context.py` |

### C2. Workflows and CI docs (exact keys)

| Where | Exact change |
|---|---|
| `.github/workflows/develop-regressions.yml` | step "Provision real GTK bindings for the Linux regression interpreter" lines 115-127 (runs `install_gtk_import_deps.py`, makes a `--system-site-packages` venv, prepends `$RUNNER_TEMP/gtk-regressions/bin`); whole job `selfhosted` lines 161-220 (`vars.SELFHOSTED_GTK == '1'` at 170, artifact name `...-isolated-gtk` at 217); in `verdict` (line 230) remove `selfhosted` from `needs` (232), the `SELFHOSTED` env (242) and the summary lines 254-260. `scripts/ci/release_qualification.py` and `tests/test_owner_ci_policy.py` also name this lane |
| `.github/workflows/verify.yml` | line 25 comment; 81 and 410 step names "Check Python syntax without GTK"; 101-102 `tests/test_gtk_ci_deps.py`; 110 comment about "headless GTK policy"; 320-321 "Install GTK bindings (system Python)"; 439-440 `SMOOTHCAST_GUI_TEST_ISOLATED` + `tests/test_gui_test_safety.py`; 541 `tests/test_block_gui_launch.py`; 211 `tests/test_interaction_latency_benchmark.py` |
| `.github/workflows/portal-security.yml` | job `gtk-portal-smoke` lines 141-164 (apt GTK, `.portal-gtk-venv`, `scripts/test_gui_isolated.py`, `scripts/gui_checks.py ...`); line 123 selects `tests/test_portal_activity.py::test_portal_mutation_and_snapshot_publication_stay_on_gtk_thread`: keep that test id or update the selector in the same PR |
| `.github/workflows/package.yml` | Linux apt line 56-59 (`python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gstreamer-1.0 libgtk-4-media-gstreamer`); macOS line 82-84 (`brew install ... pygobject3 gtk4 libadwaita gstreamer`); Windows MSYS2 `install:` lines 117-123 (`python-gobject`, `gtk4`, `libadwaita`, `gstreamer`) |
| `.github/workflows/qualify-test.yml:47`, `.github/workflows/flatpak.yml`, `.github/workflows/agent-control-plane.yml`, `.github/PULL_REQUEST_TEMPLATE.md:15` | comment "(real GTK on Linux)"; Flatpak smoke; module names in a scope list; "Isolated GTK (Xvfb)" checkbox |
| `docs/CI_GTK_BOOTSTRAP.md` | DELETE; also `docs/TESTING.md` and `docs/agents/testing.md` paragraph "GTK runs where PyGObject loads ... `SELFHOSTED_GTK=1`" |

## D. Packaging and launch

The per-platform replacement plan and the exact anchors per packaging file live in `docs/GTK_PACKAGING_PLAN.md` (ratcheted by `tests/test_gtk_packaging_plan.py`).

| File | Exact lines / keys to change |
|---|---|
| `packaging/SmoothCast.spec` | docstring lines 3-5; `hiddenimports` lines 37-42 (`gi.repository.Gtk/Adw/Gdk/Gio/GLib/Gst`); `hooksconfig["gi"]` lines 52-57 (Adwaita icons/themes, `module-versions`); `"cast_portal"` hidden import (line 44) goes with the module; add `dbus_fast` collection. Entry stays `src/frozen_entry.py` |
| `packaging/flatpak/io.github.gmanldn.SmoothCast.json` | `runtime`/`sdk` `org.gnome.Platform`/`Sdk` 51 (GTK comes from the runtime; consider `org.freedesktop.Platform`); smoke command line 72 (`import ... gi; gi.require_version("Gtk"...)`); `finish-args` `--socket=wayland`, `--socket=fallback-x11`, `--device=dri` become unnecessary; regenerate `python3-deps.json`/`requirements.lock.txt` with `lock_python_deps.py` for `dbus-fast`; `.desktop` (`StartupWMClass=local.cast-control`) |
| `packaging/windows/Product.wxs` | only comment line 51 mentions the GTK4 runtime floor; the payload itself comes from the PyInstaller folder (`scripts/build_windows_msi.py` lines 4-5 require the MSYS2 UCRT64 Python with GTK4/libadwaita). `tests/test_windows_msi_authoring.py` |
| `setup/native_runtime.py` | whole module persists the native GTK runtime (docstring 1-5); callers in setup; `tests/test_native_runtime_manifest.py`, `tests/test_setup_recovery_safety.py`. #3111 holds this file |
| `setup/bootstrap.py` | `GUI_CHECK` lines 34-36; MSYS2 `mingw-w64-ucrt-x86_64-{python-gobject,gtk4,libadwaita,gstreamer}` lines 79-85; `LINUX_PACKAGES` lines 94-101 (`LINUX_CORE_PACKAGES` is already GTK-free); `gtk_required()` 113 (default off: `SMOOTHCAST_REQUIRE_GTK`), `gui_ok` 124, `linux_packages` 129, `linux_media_ready` 257 (`libgtk-4-media-gstreamer`), `install_linux` 282-288, `install_macos` 366 (brew `pygobject3 gtk4 libadwaita gstreamer`), `windows_env` 453-455 (`GI_TYPELIB_PATH`), `install_windows` 489, `ensure_venv` 650-693 and `main` 809; GTK is already an opt-in extra, so Linux/macOS become package-list edits. #3106 holds this file |
| `setup/launch.py` | `runtime_ready` 57, `_runtime_environment_for` 74-122 (MSYS2 DLLs, `GI_TYPELIB_PATH`), `app_identity` 178 (D-Bus object path), `known_gui_script` 230 and `gui_instances` 290-303 (match `cast_control.py`), `activate_existing` 357 (`org.gtk.Application.Activate`), `main` 623-652 (the `--core` branch at 628 is the survivor; line 639 default `src/cast_control.py`, 652 comment). Cutover target; `#2862` `--native-window` lives in `src/web_launch.py` (`NATIVE_FLAGS` 18, `GIVE_UP_S` 23). #3106 holds this file |
| `sc.py` | docstring lines 5-6 (starts "the GTK application"); delegates to `setup/launch.py` |
| `setup/auto_update.py` | `health_probe` 488-492 (requires `src/cast_control.py`), `launched_app` 1129-1133, `installation_primaries` 1146-1151, `request_primary_quit` 1774 (`org.gtk.Actions.Activate quit`): update restart must now address the daemon (`setup/restart_scope.py`); `tests/test_auto_update.py`, `tests/test_installed_update_e2e.py`, `tests/test_managed_startup.py` |
| `setup/managed_probe.py` | `APP_ENTRY = "src/cast_control.py"` line 17; GTK check line 42 (`SMOOTHCAST_REQUIRE_GTK`); docstring 6-7; `tests/test_managed_probe.py`. `setup/managed_activation.py` (13, 122), `managed_archive.py`/`managed_generations.py`/`managed_source.py`: comments only |
| `setup/README.md` | lines 103-110, 158, 240, 248, 285, 303 describe GTK4/libadwaita/PyGObject prerequisites and the MSYS2 runtime; `tests/test_setup_readme_install_state.py` guards parts of it |
| `src/cli.py`, `src/frozen_entry.py` | cli: see A1 `cli` row. `frozen_entry.py` needs no change (imports `cli.main`) |
| Desktop entries | `packaging/flatpak/io.github.gmanldn.SmoothCast.desktop` (`Exec=smoothcast`, `StartupWMClass=local.cast-control`); the Linux `.desktop` is generated by `scripts/install_desktop.py:72` (`desktop_entry`), `APP_ID = "local.cast-control"` line 16; `tests/test_desktop_integration.py` |
| `AGENTS.md`, `CLAUDE.md`, docs | `AGENTS.md:3` ("GTK4/libadwaita" stack line), `:46`, `:54` ("Never launch the real GUI"); `CLAUDE.md:12` (hook); `README.md`; see A3 for docs |

## E. Dependency-ordered PR sequence

GTK_RETIREMENT forbids a soak with both paths shipped, and `cast_control` imports every doomed module, so
the code deletion cannot be sliced leaf by leaf without shipping a half-working GTK app. The plan is
therefore: independent preparation PRs (behaviour-neutral, each green), one cutover-and-delete PR, then
tooling, CI and packaging PRs. Each core PR retargets the B tests listed for its module in the same change.

| PR | Change | Blocked by / tickets | Ratchets and drift tests updated in the same PR |
|---|---|---|---|
| 0 | this manifest + `tests/test_gtk_deletion_manifest.py` | none | manifest ratchet |
| 1 | SHIPPED (#3170): `tests/gui_source.py` tolerates missing GUI modules (`requires_gui_modules`, `SMOOTHCAST_GUI_ABSENT=doomed` simulation, `tests/test_gui_source_tolerance.py` ratchet); `GUI_MODULES` itself stays whole so every assertion still runs while a module exists. See the B3 result below | none | 60 reader files declare tolerance: 48 skip with a reason, 12 read only surviving engine modules (risk 1) |
| 2 | Move-first logic with no owner yet: `store_notice` portal banner (SHIPPED #3403, GTK glue moved out #3384); `cast_remote_url` logic into session/`url_control` (validation and send SHIPPED #3400; window handoff SHIPPED as `src/remote_url_handoff.py`, `cast_session` no longer imports `cast_remote_url`); `gui_link_add` logic into `src/link_add.py` (SHIPPED #3328); `cast_widgets` alias callers (`cast_portal_room` 28/154/169, `cast_ui`, `mesh_ui`, `preferences_ui`) onto `config_persistence`/`ui_async`/`castctl` (SHIPPED #3395); `cast_lifecycle` drops `LifecycleActionsController` (SHIPPED #3339) | none | outside-importer allowlist in `tests/test_gtk_deletion_manifest.py` shrinks; `tests/test_link_add.py` and `test_mesh_acquisition_app.py` (retargeted to `link_add`), `test_store_notice.py` |
| 3 | Core re-hosting already planned (steps 2.1-2.7 of GTK_RETIREMENT): `queue_core`, `lifecycle_core` (landed), `portal_host_core`, `portal_room_core`, `PortalController` on `HeadlessHost`, `device_discovery_core`, real `make_ports` | #3041, #3057, #3070, #2007 agent-887bbf8d | B1 PORT rows (`test_queue_port`, `test_cast_shutdown`, `test_portal*`, `test_settings_host_dispatch`, `test_playhead_projection`, `test_service_reload`, `test_install_store`, `test_volume_feedback`); `tests/test_headless_gi_static_ratchet.py` `ENTRIES` grow |
| 4 | MPRIS on dbus-fast: `mpris_service` landed (#3120); remaining: host adapter in the daemon, `dbus-fast` (optional extra `mpris`) carried by `pyproject.toml`, `python3-deps.json`, spec hidden imports, bootstrap; `mpris.py` then DELETE | #3111 / #3120 | `tests/test_mpris.py` (retarget to `mpris_service`), `tests/test_action_parity.py` MPRIS column; Linux-only import guard |
| 5 | Gate: `tests/test_headless_e2e.py` has no `xfail` and passes on a runner without PyGObject | none | strict-xfail ratchet in that file |
| 6 | CUTOVER AND DELETE (single PR): daemon default in `setup/launch.py`, `sc.py`, desktop entries, `setup/auto_update.py` restart and probe paths, `setup/managed_probe.py:17`, `src/cli.py` fall-through; delete every A1 DELETE row, A2 UI rows and B DELETE tests; move nothing; remove `--native-window`/`GIVE_UP_S` and `start_minimised`; edit B KEEP-EDIT tests; empty `GTK_DEPENDENT` and `GTK_RUNTIME`; shrink `pyproject.toml` py-modules, `gui_source` list, `docs/complexity-baseline.json` | steps 1-5 | `tests/test_gtk_retirement.py` lists (empty), `test_headless_import_smoke`, `test_installed_artifact_contract`, `test_complexity_budget` (baseline refresh), `test_web_desktop_parity`, the manifest test (rows removed), `test_agent_token_efficiency` budget rows, docs naming deleted modules |
| 7 | Step 6 of GTK_RETIREMENT: delete `gi_lazy`, `GI_FREE_CONTROLLERS` and the lazy tests in `tests/test_gtk_retirement.py`; remove conftest GTK probe (lines 366-408) | 6 | `test_headless_gi_static_ratchet` (`ALLOWED_GI_REFERENCES` stays empty), `test_native_button_inventory` gone |
| 8 | CI: remove the C2 items (preflight, `selfhosted` job and verdict wiring, `gtk-portal-smoke`, verify.yml steps), delete C1 scripts and `docs/CI_GTK_BOOTSTRAP.md`, update `docs/TESTING.md` | 7 | `test_owner_ci_policy`, `test_python_floor_ci`, `test_release_qualification`, `test_gtk_ci_deps` (deleted) |
| 9a | Packaging Linux: `setup/bootstrap.py` package lists, Flatpak runtime/smoke/lock | 8 | `test_setup_bootstrap`, `test_flatpak_manifest` |
| 9b | Packaging macOS: `package.yml` brew line, `fix_macos_pillow_harfbuzz.py`, spec `hooksconfig` | 8 | needs a macOS build |
| 9c | Packaging Windows: MSYS2 install list in `package.yml`, `scripts/build_windows_msi.py` prerequisites, `Product.wxs` comment, `windows_payload.py` markers, `setup/native_runtime.py` | 8 | needs a native Windows build and MSI smoke |
| 10 | Retire the GUI-launch hook (`block_gui_launch.py`, `.claude/settings.json`, `CLAUDE.md:12`, `AGENTS.md:54`, `tests/test_block_gui_launch.py`), reword AGENTS.md/docs | 9 | `test_claude_code_config` |

Rule for every PR: update the manifest row in the same change (the ratchet fails otherwise), shrink the
`tests/test_gtk_retirement.py` lists only when a module truly leaves them, and never weaken an assertion;
a test that asserts GTK behaviour is deleted with its module, a test that asserts surviving behaviour is retargeted.

## F. Risks and native-only verification

1. **`tests/gui_source.py` fan-out (mitigated by PR 1, #3170).** 60 test files read `GUI_MODULES` source text; each now skips with a reason when its module is gone, ratcheted by `tests/test_gui_source_tolerance.py`. Residual: a skip hides lost coverage, so port each behaviour to its GTK-free owner before the cutover and shrink the cap.
2. **The engine is only reachable through `cast_control` today.** `cast_session`, `cast_lifecycle`, `cast_path` and the A2 ENGINE modules are GTK-free but imported only by `MainWindow`. Deleting `cast_control` without `HeadlessHost` (steps 2-3) orphans the session engine; the daemon refuses commands with `no_receiver_owner` until then.
3. **Launch, update and single-instance coupling.** Auto-update health probe, restart and quit paths address `src/cast_control.py` and `org.gtk.Application` D-Bus actions (D table). A wrong restart path strands an installed user without a UI after an update. Coordinate with #1695/#580 and `setup/restart_scope.py`; two live leases (#3106, #3111) hold `setup/launch.py`, `setup/bootstrap.py`, `setup/native_runtime.py`.
4. **Frozen payload.** Removing the `gi` hooks changes the PyInstaller payload on three OSes; `scripts/ci/verify_frozen_artifact.py`, `windows_payload.py` markers and the MSI footprint checks may encode the old size or DLL set. Only a native Windows build (UCRT64 and a plain CPython alternative), a macOS build with DMG, and a Flatpak build can verify this; the headless suite cannot.
5. **Windows toolchain.** `package.yml` builds with MSYS2 UCRT64 Python only because GTK needs it. Moving to python.org Python would change PyInstaller, Pillow and zeroconf wheels and the MSI prerequisites check (`scripts/build_windows_msi.py:139`). Treat as a separate native-verified PR (9c).
6. **dbus-fast.** New runtime dependency: Linux-only behaviour, must be absent-safe on Windows/macOS and with no session bus (one log line, per the plan), and must be carried by the spec, the Flatpak lock and bootstrap.
7. **Skips hide breakage.** `tests/conftest.py:366-408` converts GTK import failures into skips on runners without PyGObject, so a test that still needs `gi` can look green. Remove the policy only after PR 6 and run the full suite once on a runner without PyGObject.
8. **CI selectors by test id.** `portal-security.yml:123` names a test containing `gtk_thread`; renaming or deleting it while porting `test_portal_activity.py` turns a CI job red with a "not found" error.
9. **Dropped integrations leave data.** No tray or shell-notification code exists; removing the in-app Toast policy (`notifications`) removes the only desktop error surface, so errors must reach the portal banner (`store_notice`, `error_banner`) first; unexpected failures already do through `portal_host_failures` (#3413), which keeps `desktop_failure_notice`. In-window queue drag reorder is covered by the web `move` command (`src/room_service.py:277`); folder pickers and the `add_files` chooser are not (GTK_RETIREMENT open parity items #2094).
10. **UNVERIFIED by this PR:** every verdict in A1/A2 and B1/B2 was derived statically (AST imports, greps, docstrings, a heuristic for B3); none was executed against a daemon. Real-receiver parity is unproven (fakecast only), and installer behaviour on Windows/macOS/Flatpak needs native builds.
