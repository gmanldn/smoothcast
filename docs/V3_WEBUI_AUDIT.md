# v3 web UI audit (4 Dec 2026)

Goal (owner): one next-generation web UI as the GUI on every platform, GTK removed (#2007).
This audit reads the open UX tickets against develop `a96f523b5` and says what is genuinely
unfinished. Evidence is a file or test; "UNVERIFIED" means no real-device or real-browser
look was possible here. Owner UI contracts (`tests/test_live_pane_contract.py`, see
`docs/WEB_DESKTOP_PARITY.md`) are acceptance tests and stay green.

Headline: 3 done, 5 partial, 0 untouched. The remaining work is the front-page receiver
story, the two-column workspace, one Network pane, and install polish.

| Issue | Verdict | Evidence | What is left |
| --- | --- | --- | --- |
| #2285 Home Update Status | done | `src/portal_update_status.py`, `tests/test_portal_update_status.py`, browser test `test_update_status_line_shows_staged_restart_needed` in `tests/test_web_controls_browser.py`, `src/portal_update_reload.py` (splash and reconnect) | Close after a real update across a restart is watched once (UNVERIFIED). |
| #2076 Now Playing card | done | `tests/test_web_controls_browser.py::test_now_playing_card_and_timeline_fit_the_viewport` (390 and 1440 px), live pane contract R1-R5 in `tests/test_live_pane_contract.py` | Duration and JPEG recovery stay under #2071. |
| #2094 Desktop parity | done, one partial row | `tests/test_menu_item_inventory.py`, `tests/test_native_button_inventory.py`, `docs/WEB_DESKTOP_PARITY.md` (gap lists empty) | Info-tab stream diagnostics row is `partial` (#3058). |
| #708 One design language | partial | `src/ui_tokens.py`, `tests/test_ui_tokens.py`; `/`, `/nodes` and `/screen` all inject the token CSS (`src/portal.py`, `src/portal_screen_page.py`) | Real-phone review (UNVERIFIED); GTK-parity token tests go away with GTK; no browser contrast or focus-ring check across panes. |
| #709 Front page redesign | partial | Glance strip (target, Up Next, people), Now Playing card, large "Choose a file to cast", disclosure for diagnostics: `tests/test_portal_home_pane.py`, real screenshot at 1280 and 390 px | The target is a dead end on a fresh install: "No TV or speaker yet" links to browser Screens. Discovered Cast and DLNA receivers are not listed or selectable on the front page; Settings only has host-only Scan again and Add by IP (`src/portal_host_receivers.py`). No first-run checklist and no connection-health line. Receiver ownership is in flux (#3247 discovery, #3369 receiver port), so this waits for those leases. |
| #710 Network pane | partial | `src/node_profile.py`, `src/mesh_diagram.py`, `GET /api/mesh/diagram.svg`, `src/portal_network_panel.py` (map plus machine list), `tests/test_node_profile_diagram.py` | Mesh and People are still separate nav entries (Live, Queue, Find, Media, Mesh, Screens, People, Settings). Merge into one pane without losing information. |
| #1812 Home left, queue right | partial | Selection toolbar, select all shown, batch move and remove, convergence: `tests/test_portal_queue_browser.py` (`test_queue_selection_toolbar_selects_only_shown_rows_and_clears`, `test_batch_queue_edit_moves_then_removes_in_one_revision_each`, 320 px and multi-browser tests) | No two-column workspace: `#dashboard` is one column and the queue is its own tab (`src/portal_page_css.py`). Needs a wide-screen layout that keeps the pane switching; `portal_page_js.py` and the CSS are shared hot files. |
| #341 Installable app | partial | `src/pwa_manifest.py`, `src/portal_pwa.py` (manifest, worker, icons, offline page, never caches `/api/` or media), `tests/test_portal_pwa.py`, `tests/test_pwa_manifest.py` | Shipped in the PWA ticket (#3397): worker registers on the daemon's own `http://127.0.0.1` page, install button on `beforeinstallprompt`, maskable icons, stable `id` (`tests/test_pwa_browser.py`). Still open: trusted HTTPS for phones (#340), restoring the room URL on reopen, real Add to Home Screen on Android and iOS (UNVERIFIED). |

## Cross-cutting gaps for "web UI is the only GUI"

1. First run: nothing in the browser says what to do on a fresh install (no receiver, no library
   folder). The checks exist (`smoothcast doctor`, #211) but the page does not use them.
2. Receiver choice and connection health on the front page (see #709).
3. Web accessibility ratchets: `tests/test_a11y_inventory.py` and `test_a11y_audit.py` walk the
   GTK widget tree. The web pages are covered only by the journeys (`tests/test_keyboard_journey.py`,
   `tests/test_major_browser_journeys.py`); there is no per-pane accessible-name ratchet for the HTML.

## Not verified

Phone look and feel, real Android and iOS install, trusted HTTPS install, Safari and Firefox.
