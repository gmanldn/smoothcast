# GTK retirement plan (#2007)

Goal C: SmoothCast becomes a supervised media service with one web UI; GTK is
removed only after headless parity. This file is the dependency-ordered deletion
plan. Ratchets: `tests/test_gtk_retirement.py` (GTK-dependent and GTK-runtime sets
only shrink), `tests/test_web_desktop_parity.py`, `tests/test_prefs_row_inventory.py`,
`tests/test_menu_item_inventory.py`, `tests/test_native_button_inventory.py`
(all three KNOWN_GAPS are empty on develop, so no native row lacks a web control).
Parity of *controls* is not parity of *ownership*: see the blocker below.

## Blocker (do not delete native code until closed)

`src/sc_core_daemon.py` (`launch.py --core`) refuses every command with
`no_receiver_owner`. The receiver owner, queue, session, lifecycle and the portal
host all live as mixins on `cast_control.MainWindow` / `CastControlApp`
(`cast_session`, `cast_queue`, `cast_lifecycle`, `cast_portal_host`,
`cast_portal_room`, `cast_app_lifecycle`). The web UI is served by the GTK process.
Until a GTK-free process owns receivers and serves the portal, every native module
below is load-bearing.

## Native surface (all imported only through `cast_control` or `cast_ui`)

- Import-time GTK (`GTK_DEPENDENT`): cast_control, cast_ui, cast_widgets,
  preferences_ui.
- Runtime GTK via `gi_lazy` (`GTK_RUNTIME` extras): cast_app_lifecycle, cast_av,
  cast_discovery, cast_lifecycle_actions, cast_portal, cast_portal_host,
  cast_portal_room, cast_queue, cast_remote_url, cast_settings, cli, mesh_ui,
  mpris, idle_chrome, jank_ui, selftest_hold, interaction_benchmark, error_banner_ui,
  peer_discovery_ui, update_button, text_fit, picture_check, queue_selection, queue_row_ui,
  find_ui, panel_ui, gui_link_add, plus the `*_ui` / `preferences_*_ui` pages.
- Entry points: `src/cast_control.py::main`, `setup/launch.py` (spawns the GTK app,
  `--core` is the only headless path), `sc.py`, `src/cli.py`, `src/frozen_entry.py`.
- Tooling: `scripts/gui_*`, `scripts/test_gui_isolated.py`, `scripts/visual_gallery.py`,
  `scripts/ci/{audit_accessible,install_gtk_import_deps,ux_copy_lint}.py`,
  `scripts/claude_hooks/block_gui_launch.py` (keep until the last GTK launcher is gone).
- CI: `develop-regressions.yml` GTK venv preflight, `docs/CI_GTK_BOOTSTRAP.md`,
  `SELFHOSTED_GTK` lane, `verify.yml`, `portal-security.yml`.
- Packaging: `packaging/SmoothCast.spec`, Flatpak manifest, `Product.wxs` (GTK4
  runtime), `setup/native_runtime.py`, `setup/bootstrap.py`, `setup/managed_*`.
- Tests that import gi (about 60 files, e.g. test_cast_control_robustness,
  test_panel_ui, test_preferences_*, test_a11y_inventory, test_visual_design).

## Ordered steps (each its own small PR)

1. Docs and ratchet only (this file). Add a ratchet that fails if `docs/GTK_RETIREMENT.md`
   names a module that no longer exists (later).
2. Extract owner state from window mixins into GTK-free services. Per module,
   `cast_queue`, `cast_lifecycle`, `cast_session`, `cast_portal_host`, `cast_portal_room`:
   move logic behind ports (the pattern `cast_portal_queue` and `room_service` already
   use), leave only dialog/widget calls in the mixin. Each extraction moves a name out of
   `GTK_RUNTIME` and adds the new module to `SERVICE_CORE`.
   Risks: `cast_queue.ROOM_CHECKPOINT_FILE` must stay equal to
   `cast_widgets.ROOM_CHECKPOINT_FILE` (tested); `mesh_ui` mixes view-model
   (`mesh_view_model`, `mesh_diagram`, already GTK-free) with widgets and calls
   `cast_widgets.Async` and `mesh_service`; `cast_lifecycle_actions` holds
   user-visible recovery prompts that need a web equivalent first.
3. Give `sc_core_daemon` a real receiver owner (replace `make_ports` stubs, serve
   `portal`, queue and session through the extracted services). Single-owner
   invariant: the daemon and a GTK window must never both own a receiver; keep the
   existing single-instance guard and the `--core` refusal path until cut over.
4. Make the daemon the default launch path in `setup/launch.py`/`sc.py`/desktop entry
   and managed-update restart (coordinate with #1695 `setup/installed_update.py`, #580
   staging, `setup/restart_scope.py`): launcher opens the browser, GTK becomes opt-in
   (`--gtk`). Soak this for a release.
5. Remove the GTK window: delete cast_ui, cast_widgets, panel_ui, find_ui,
   preferences_*_ui, queue_row_ui, mesh_ui, bookmark_ui, library_folders_ui, playlist_ui,
   update_button, text_fit, picture_check, mpris (or port MPRIS to the daemon first;
   it is a media-key/desktop integration with no web equivalent), cast_control. Shrink
   `GTK_DEPENDENT`/`GTK_RUNTIME` in the same PR; delete tests that only exercise them.
   Parity ratchets never fail on deletion (stale gap entries are ignored by design).
6. Delete `gi_lazy` and `GI_FREE_CONTROLLERS`/lazy tests when `GTK_RUNTIME` is empty.
7. Remove GTK from CI (regressions GTK venv, SELFHOSTED_GTK lane, CI_GTK_BOOTSTRAP,
   audit_accessible, gui_* scripts, test_gui_isolated) and from packaging (spec,
   Flatpak, MSI GTK runtime, native_runtime GTK probing). Retire
   `block_gui_launch.py` and the AGENTS.md "never launch the GUI" rule last.
8. Port or consciously drop GTK-only integrations that have no web row: MPRIS, tray
   and notifications, global shortcuts, drag-drop from the desktop (confirm each has a
   web or CLI substitute and record the decision in #2007).

Step 2 progress (GTK-free services, all in `SERVICE_CORE`; no module has left
`GTK_RUNTIME` yet because the window mixins still hold dialogs):
- `portal_status_view.build(host, title=...)`: the portal `status` document
  (was inline in `cast_portal._portal_handle`). Tested through `portal_dispatch`
  with `gi` blocked in `tests/test_headless_portal_gi_free.py`.

## Open parity evidence before step 5

- #2094 open items: per-series `language_overrides`, bookmark/speed/sleep UI polish,
  import/export controls (host import API landed in #2598), folder pickers.
- Controls exist is not behaviour verified: no real-receiver or Xvfb comparison is on
  file. Mark as UNVERIFIED until a headless end-to-end cast test passes against fakecast.
