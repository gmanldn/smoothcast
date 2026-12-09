# Web ⇄ desktop parity matrix

Owner directive (#635): the browser room should be as fully featured as the
desktop, subject to host-local security boundaries. This table is the ratchet —
`tests/test_web_desktop_parity.py` fails when a listed desktop marker or browser
control disappears, so parity claims cannot silently drift. Update the row in the
same commit that changes a surface.

This is the **only** parity document: a second matrix (the retired
`docs/web-desktop-parity.md`) drifted into claiming the browser exposed no
soundtrack or picture control, and on a case-insensitive filesystem its name
collided with this file, so a macOS or Windows checkout could overwrite the
ratchet. Keep one document, and keep it here.

State values: `present` (browser control exists), `partial` (some of the desktop
behaviour is exposed), `gap` (not exposed yet). Every `gap` or `partial` row must
name the tracking issue. Browser controls are named by `#id` or by the
`data-action="…"` identifier the shared action registry gives them.

| Area | Desktop source | Browser surface | State |
| --- | --- | --- | --- |
| Transport controls | `src/cast_ui.py::self.transport_controls` | `data-action="play_pause"` `data-action="stop"` `data-action="next"` `data-action="previous"` | present |
| Tracks and subtitles | `src/cast_subtitles.py` | `#subtitlesOpen` `#subtitleTrackJump` | present |
| Timing and seek | `src/cast_ui.py::SeekBar(` | `#seek` `#progress` `#elapsed` | present |
| Picture and video adjustments | `src/preferences_picture_ui.py` | `#pictureOpen` | present |
| Audio tracks, delay and volume | `src/cast_control.py::_adjust_audio_delay` | `#volume` `#toggleMute` `#audioTrackJump` | present |
| Music folder import and order review | `src/music_import_ui.py::_show_music_import_preview` | `#musicFolderPick` `#musicOrderReview` `#musicOrderList` `#musicOrderAdd` | present |
| Audio processing and autogain | `src/cast_settings.py::music_autogain.add_settings_switch` | `#musicAutogain` | present |
| One-click failure recovery (retry, convert, try other receiver) | `src/cast_retry_ui.py::RetryController` | `#recoverCast` `#recoveryBanner` | present |
| A–B loop | `src/cast_ab_repeat_ui.py::_mark_ab_start` | `#abMarkA` `#abMarkB` `#abClear` | present |
| Chapters | `src/cast_ui.py::_build_chapters_menu` | `#chapterJump` | present |
| Queue / Up Next | `src/cast_ui.py::queue_list` | `#queuePanel` `#queue` | present |
| Target selection | `src/cast_ui.py::_build_device_card` | `#homeChooseScreen` `#localLivePanel` | present |
| Local preview | `src/cast_ui.py::PreviewScreen()` | `#livePoster` `#scrubPreview` | present |
| Host settings and display name | `src/preferences_ui.py` | `#advancedPanel` `#displayName` | present |
| Find and link acquisition | `src/link_acquisition.py` | `#findPanel` | present |
| Room activity and mesh health | `src/cast_control.py::_reload_services` | `#meshPanel` `#localLivePanel` | present |
| Stream health | `src/cast_ui.py::stream_health_view.rows(` | `#streamHealth` `#healthThroughput` `#healthLatency` `#healthDecoder` `#healthSegments` `#healthRecoveries` | present |
| Info tab: stream diagnostics | `src/cast_ui.py::_build_details_card` | `#streamHealth` `#healthThroughput` `#healthLatency` `#healthDecoder` `#healthSegments` `#healthRecoveries` `#state` `#elapsed` | partial (Mode, Encoder, Buffer health, Encoder segments, Video, Audio, Subtitles and Stream URL tracked by #3058) |
| Info tab: Python threads | `src/cast_ui.py::PYTHON THREADS` | `#hostThreads` `#hostThreadsList` `#hostThreadsRefresh` (host-only, `POST /api/update {action:"threads"}`, `src/portal_host_threads.py`) | present |
| Info tab: audio signal meter | `src/cast_ui.py::_build_live_levels` | `#hostSignal` `#hostSignalBars` `#hostSignalHint` (host-only, `POST /api/update {action:"signal"}`, `src/signal_meter_log.py`) | present |
| Info tab: mesh heartbeat | `src/cast_ui.py::_build_mesh_heartbeat_card` | `#meshPanel` | present |
| Start-up notice: data files set aside | `src/error_banner_ui.py::def announce_store_notice` | `#hostStoreNotice` `#hostStoreNoticeDismiss` (host-only, `POST /api/update {action:"store_notice"}`, `src/portal_host_store_notice.py`) | present |
| Keyboard shortcuts | `src/cast_ui.py::_install_shortcuts` | shared map in `src/shortcut_map.py`, `#shortcutsHelp`, `#findInput` | present |

See [GTK retirement plan](GTK_RETIREMENT.md) for the dependency-ordered removal steps (#2007).

## Status-field ratchet (#635)

`tests/test_web_desktop_parity.py` also checks every room status field the desktop
publishes (`src/state_parity.py`): the browser page script must read it, or it is a
reasoned exemption (`STATUS_EXEMPT`), or a shrink-only known gap
(`STATUS_KNOWN_GAPS`). The known status-field gap list is now empty. The Now Playing Stream health disclosure renders recent measured throughput, latency, decoder state, segment counts and recoveries without extra polling. Buffer and encoder-specific facts not yet published remain tracked by #3058.

## Native-control ratchets (#3065)

`tests/test_native_button_inventory.py` covers labelled buttons plus `_text_button` and
`_icon_button`. `tests/test_native_shortcut_info_inventory.py` covered every
`Gtk.ShortcutController` binding and every Info-tab row, heading and card; it was deleted
with the GTK window at the cutover (#2007, #3492 group 11). Desktop drag-and-drop is out of scope (dropped by the owner).

## Row-level ratchet (#2094)

`tests/test_prefs_row_inventory.py` walks every native "All preferences…" row
(not just config-key literals) and fails unless it is a writable web control, a
reasoned exemption or in `KNOWN_GAPS`. A read-only listing does not count. Each
parity PR deletes its `KNOWN_GAPS` entries; new desktop rows must ship with a web
control. The gap list is empty when the web UI can replace the native window.

## Remaining work to reach parity

- The browser can toggle captions, adjust subtitle timing, choose the soundtrack
  and pick a specific embedded subtitle track (`#subtitleTrackJump`), and it has
  a colour panel (`#pictureOpen`) for brightness, contrast, saturation and hue.
  Lip-sync now has a fenced envelope as well: `audio_delay` (`src/actions.py`,
  validated and dispatched by `src/portal_commands.py`) steps the per-film audio
  timing 50 ms earlier or later (or resets it), and the room status document
  publishes `can_adjust_audio_delay`, so a browser client can fix drift without
  the desktop (#2036). The room-page buttons have landed (see the lip-sync bullet
  below).
- The desktop Preferences picture page (`src/preferences_picture_ui.py`) applies
  a colour change through the same live command, so a running cast re-encodes at
  its current position instead of waiting for the next cast. Rotation, sound profile,
  loudness normalisation and dialogue boost are host-only Settings controls
  (`rotation`, `audio`, `audio_loudness`, `audio_gain`); `#musicAutogain` is the
  shared music normalisation switch. `tests/test_web_desktop_parity.py` asserts each is a
  writable control (#2094).
- Sleep timer fade-out length (`sleep_fade_seconds`, 0–600 s, 0 off) is a host-only
  Settings control (Queue behaviour group), no longer a read-only computer-only row (#2094).
- Settings export (plain files) and Jellyfin/Plex/Kodi watched-state import are host-only
  controls in the Settings pane (`#hostExportRun`, `#hostImportPreview`; `GET /api/export`,
  `POST /api/import`, `src/portal_host_transfer_panel.py`). Import previews before it applies.
- Local preview: the Now Playing card shows a live poster (`#livePoster`,
  `src/portal_live_poster.py`), the real frame at the current playback position,
  refreshed about every five seconds while playing and exact when paused, from the
  room's bounded scrub-frame cache (`/api/preview`, #2071). It is decoded from the
  cast source, never a capture of the host screen, and stops fetching when the tab is
  hidden, the card is off screen or another pane is open. The desktop slate only
  drew the title, so the browser now shows more than the native preview (#635).
- Every desktop Preferences row is present in the browser Settings pane: the host
  session changes the browser-safe ones through the fenced `/api/settings` route
  (`settings_catalog.HOST_CONTROLS`, rendered under the same Playback /
  Sound & subtitles / Appearance pages and group order as the desktop window) and
  guests see the read-only map. The ratchet test asserts no desktop preference
  key is left uncovered.
- Per-film soundtrack and embedded subtitle choices are the player's Soundtrack and Subtitles pickers (`#audioTrackJump`, `#subtitleTrackJump`).
- Lip-sync: Audio earlier/later/reset buttons (`#audioDelayEarlier`, `#audioDelayLater`, `#audioDelayReset`) drive the fenced `audio_delay` command and appear when `can_adjust_audio_delay` is published (#2036).
- Playback speed, the sleep timer and bookmarks (add, open, clear) are host-only controls in the Settings pane (`#hostSpeed`, `#hostSleep`, `#hostBookmarkList`, `portal_host_playback`); bookmark film hashing runs off the owner thread.
- `tests/test_menu_item_inventory.py` ratchets the native app menu: every item maps to a web control, an exemption or a shrink-only known gap (#2094).
- Favourites (pin/unpin, clear), queue shuffle, clear recents and clear watch history are host-only buttons in the Settings pane, calling the same window methods as the desktop menu.
- Playlists (load an .m3u from the host browser, save the queue without overwriting) and receiver pinning are host-only controls in the Settings pane; loaded entries must lie inside the browsable roots.
- Open recent (casts a recent file as the desktop menu does) and a prepared Report-a-problem link are host-only controls in the Settings pane.
- Screenshot (saved on the host only) and the playback-quality benchmark (one at a time, off the UI thread) are host-only controls; the menu ratchet has no known gaps left.
- Desktop-only player keys (K, J, L, comma, period, Home, digits 1–9 seek to that tenth of the film, Shift+arrows, G/H subtitle delay, Shift+G/H lip-sync, S stop) work in the room page through the Settings-pane script; `/` focuses house search in place of Ctrl+F. A ratchet in `tests/test_menu_item_inventory.py` keeps them in step.
- Room access: **Remove guest** and **Sign everyone out** are host-only controls in the Settings pane (`#roomAccessList`, `#roomAccessSignOutAll`, `POST /api/room/access`, `src/portal_room_access.py`). They call the portal server's own revocation methods, so they need no native window (#2156).
- `tests/test_native_button_inventory.py` ratchets every labelled native button outside menus: a web control, a reasoned exemption or a known gap. It only fails when a native button that still exists has no web counterpart; deleting native code never trips it. `KNOWN_GAPS` is empty: every native button has a web control or a reasoned exemption (#2156).
- Receivers: **Add receiver** (a Google Cast receiver by private IPv4) and **Scan again** are host-only controls in the Settings pane (`#hostReceiverAdd`, `#hostReceiverScan`, `POST /api/receivers`, `src/portal_host_receivers.py`). A receiver is never switched while SmoothCast owns a cast, as on the desktop (#2175).
- Host file locations (library folders, buffering/upload storage, subtitle search,
  screenshot destination and one external subtitle file) are editable by the
  host session in the web Folders section, through a server-side directory
  browser limited to the home folder and mount points
  (`portal_host_folders`). Guests never receive paths. Room name has its own
  host-only rename form; the sleep timer remains player-side runtime state.

## Qualification notes

- Source-level parity checks cover declared playback state fields, the shared
  action registry and this table. They do not prove that a physical receiver
  supports a control; a listed control can still be disabled by capability.
- Browser guest and host permissions differ. Any new browser control must keep
  host authorization, session/revision fencing and a disabled state when the
  receiver cannot perform the action.
- Keep this table synchronised with `src/state_parity.py`, `src/actions.py`,
  `src/ui_tokens.py` and the portal and GTK control surfaces in the same commit
  that changes a surface.
- The Info-tab casting console (#3059) is the host-only Maintenance "Casting console" details (`#hostConsole`, `#hostConsoleLog`, `#hostConsoleEmpty`, `#hostConsoleRefresh`, `POST /api/update {action:"console"}`); lines come from the GUI-free `src/console_log.py` (redacted, 60 visible of 200 kept, repeats coalesced) and Clear activity empties it.
- The Info-tab Audio signal meter (#3064) is the host-only Maintenance "Audio signal" details (`#hostSignal`, `#hostSignalBars`, `#hostSignalHint`, `POST /api/update {action:"signal"}`); levels come from the GUI-free `src/signal_meter_log.py`, fed by the native meter tick (dBFS clamped to -60..+6, stale after 1.5 s reads as no signal). The page polls every 500 ms only while the panel is open and the tab visible.
- Check connection and Clear activity are host-only buttons beside the receiver controls (`#hostReceiverCheck`, `#hostActivityClear`, `POST /api/receivers` ops `check` and `clear_activity`). The route diagnostic is opt-in, Cast-only, one at a time and runs off the owner thread; it reports local route facts only. The native-button ratchet has no known gaps left except any added later; Check this film (`#hostFilmCheck`, op `check_film`) previews crop and deinterlace detection for the selected film off the owner thread and changes nothing (#2156).
- Preferred audio and subtitle languages (#38) have no native row; the web Settings pane exceeds the desktop with two host-only comma-separated controls (`preferred_audio_languages`, `preferred_subtitle_languages`, marked `web_only` in `settings_catalog`). Per-series `language_overrides` are a third host-only control (`series: audio=fr, en; subs=en`, `|` separated).

## Owner UI contracts

Owner requests that must never silently regress each have a named test in a real
browser (`tests/test_live_pane_contract.py`, in `scripts/ci/major_browser_smoke.py`; a
skip there is a failure). Red means fix the product; never weaken an assertion (#3254).

**Live pane.** "preview window, start time, end time, and a playhead which moves live;
don't keep the preview window updated; on load look up the file and show cover art with
a smoothcast border; clicking the scrubber shows a still; playing keeps playing, stopped
stays stopped."

- R1 `test_R1_live_pane_has_preview_window_start_end_and_playhead`
- R2 `test_R2_playhead_moves_live_for_local_files`, `test_R2_playhead_moves_live_on_external_streams` (end time reads "Live", bar indeterminate)
- R3 `test_R3_preview_window_is_not_kept_updated_while_playing`
- R4 `test_R4_cover_art_found_is_shown_with_smoothcast_border`, `test_R4_no_art_found_shows_bordered_placeholder_border_only_on_art`
- R5 `test_R5_scrub_click_shows_a_real_still_without_border`, `test_R5a_scrub_while_playing_seeks_keeps_playing_and_still_stays`, `test_R5b_scrub_while_paused_stays_paused_and_shows_the_still`

**Active preview (5 December 2026, #4155):** preview and transport front and centre; a bounded 16:9 preview leads the active Now Playing card, centred above its title, with timeline and transport below. The active preview is not a side thumbnail. `test_live_keeps_primary_actions_visible_and_discloses_fine_controls` pins this layout. The later idle branding contract remains separate.

**Owner extension (6 December 2026, #4409):** adaptive idle vector branding fills
its allocated grid (full width on narrow screens); restrained finite motion respects
reduced motion, contrast and pane visibility. The source timeline labels start,
current position and end independently; unknown length remains unknown.
Explicit browser-local playback is a separate opt-in transport, never a TV command
(#4410). The bounded queue crawler prepares reusable artwork, runtime, stills,
subtitle tracks and permitted lyrics/catalogue metadata (#4411); enrich only verified
media identities. Paused scrubs never resume playback; cached still first, exact
settled frame next. See #4409 for proposed latency targets and full acceptance.

The cover lookup is local to the host (poster/folder/cover image beside the file, embedded
audio picture, filename title and year); nothing is fetched online (`src/portal_cover.py`,
`POST /api/cover`).
