# Preferences, GUI hierarchy and threading safety

## UX and orchestration

Owner directive (24 November 2026): user experience is paramount. Sophisticated
plumbing must remain elegant, fast and largely invisible to the user.

- **Competitive-grade design (owner, 9 December 2026):** professional polish,
  intuitive interaction, predictable behaviour and efficient architecture
  are standing requirements, not optional enhancements. Judge improvements
  against observable outcomes, not claims of superiority. Follow the
  [Granite engineering standard](../GRANITE_1.md#competitive-grade-engineering-is-non-negotiable).
- **Flagship Live experience (owner, 9 December 2026):** Live is the first
  impression for new users and a primary product-quality acceptance surface.
  Prefer one intuitive media-first journey, unmistakably distinct local and
  device playback actions, compact title and timeline, and progressive
  disclosure of specialist controls. A TV is optional for local playback.
  Never claim a selected device is ready without evidence. Preserve keyboard
  access, useful focus order, touch targets and compact narrow-screen layouts;
  test real first-run, idle, playing, buffering and recovery states. Cosmetic
  polish must not undermine playback continuity or explicit device consent.
- **One clear journey:** discover or join, choose media, then play locally,
  choose a receiver for device playback, or queue. Make shared Up Next prominent, including contributor, actual
  selected target and waiting items. Keep Settings and Live accessible even
  without a mesh; place idle diagnostics behind disclosure, not in the happy path.
- **Automatic plumbing:** use the existing discovery, queue, transfer, dependency
  and worker authorities. Choose eligible routes and workers automatically;
  revalidate and fail over safely. Provision supported prerequisites through
  setup with explicit owner approval. Guests must not install host software or
  manually route work. Unsupported or unavailable features need one actionable
  explanation, not instructions to defeat isolation, policy or receiver ownership.
- **Responsive by design:** GTK owns widgets and state; offload disk, network,
  subprocess and heavy media work to bounded existing worker domains. Coalesce
  updates, reuse models, avoid unchanged DOM/GTK rebuilds and stop idle/hidden
  timers. Bound retained data, queues and retries. Fence stale results against
  session and generation changes. Never add a second controller or poller just
  to make a new view work.
- **Shared room control (5 December 2026):** authenticated house guests have
  direct upload, queue and playback control by default; no host approval step.
  Administration remains host-only. Explicit restrictive room policies remain
  opt-in. Do not show idle approval notices; show actual action results and
  failures only.
- **Truthful feedback and recovery:** distinguish requested, queued, transferring,
  verifying, accepted, confirmed, failed and uncertain. Show real progress and
  units only when reported; preserve user input and unrelated playback. Retry
  idempotently within a budget and present a useful recovery action when needed.
  A status receipt is not proof of playback. No silent failure or invented metrics.
- **Acceptance:** exercise narrow/mobile and desktop layouts, keyboard focus,
  offline/disabled/slow dependencies, stale callbacks, concurrent clients and
  recovery as applicable. Add deterministic regressions. For performance claims,
  measure CPU/memory, latency, callback/DOM churn or queue scale as relevant;
  distinguish expected gains from measured gains. Never launch a real receiver
  or the normal desktop app for routine tests.

## Owner decisions — 2.7 release (5 December 2026, #4377)

- Prioritise all work by severity and release impact: correctness, data/media
  continuity, recovery, security, GTK-free launch and qualification before
  discretionary polish. Do not starve product reliability to chase CI counts.
- Automatically activate buffer-protected selective service updates only when
  measured continuity is demonstrated under the owner-fenced preparation,
  exact-candidate acknowledgement and rollback contract in
  [update architecture](../UPDATE_ARCHITECTURE.md). Never bounce the active
  media owner, guess buffer duration or interrupt transfers or the healthy UI.
- 2.7 release acceptance requires strict automated Linux, macOS and Windows
  qualification, real headless browser journeys and simulated receivers at the
  exact candidate SHA. No baseline-red, missing, stale or skipped applicable
  tests count as acceptance. Physical hardware evidence remains separate (#208).
  This is not an additional gate on normal source integration or installed
  develop updates. See [release flow](../RELEASE_FLOW.md).

## Installation directory invariant (8 December 2026, #4582, #4592)

- The default application directory basename is exactly `smoothcast` (all
  lowercase) on every supported platform: Linux `~/.local/opt/smoothcast`,
  macOS `~/Applications/smoothcast`, Windows `%LOCALAPPDATA%\Programs\smoothcast`
  (including the per-user fallback and MSI). Keep installer, bootstrap,
  repair, update, discovery, recovery commands and documentation aligned.
- Product display branding remains **SmoothCast**. Branded shortcuts and app
  bundles are distinct from the actual installation directory; do not rename
  unrelated configuration or media storage to satisfy this invariant.
- Preserve explicit custom destinations and valid registered legacy paths;
  never silently rename or delete an existing installation or its data.
  A removed former default must not be recreated with uppercase spelling.
- Regression tests must compare the basename as an exact string, not only as
  a filesystem path (Windows and some macOS volumes are case-insensitive).
  Cover fresh install, reinstall after uninstall, repair, upgrade and custom
  path preservation; native installer qualification must enumerate the parent
  directory and verify the actual on-disk spelling. Keep unverified native
  checks explicit and do not treat path existence alone as casing evidence.

## Clean install and restart contract (8 December 2026, owner #4595)

All agents are responsible for preserving and improving this invariant on Linux,
macOS and Windows, including developer and end-user entry points. `python3 sc.py
--clean` (Windows `py -3 sc.py --clean`; `--fresh` is the alias) is explicit
consent to interrupt local SmoothCast playback and perform a full application
reinstall, not an ordinary rolling update or a request to attach to an old node.

- Resolve the current official remote `develop` to an immutable SHA and verify
  its source before destructive maintenance. Obtain the latest verified remote
  snapshot without relying on the caller's branch, dirty checkout, old cached
  build, or hosted CI/test promotion. Never rewrite the developer's checkout.
  If the remote cannot be verified, report failure clearly, not a fresh install.
- Quiesce all recognised owned SmoothCast schedulers, persistent services,
  installers, detached updaters, primaries and workers; stop them with bounded
  graceful shutdown followed by forced termination where necessary. Revalidate
  user, PID/birth identity and ownership; protect unrelated and test processes.
  Stop service respawn before claiming its locks; never wait two minutes behind
  a lifetime owner or unlink a live kernel lock to simulate exclusivity.
- Reinstall app-managed sources and rebuild the application-owned runtime even
  when the installed SHA already matches. Reset stale transient process/stream
  state; do not silently attach to old generations. Use the lowercase default
  on new installs, respect legitimate custom paths, preserve settings, media
  and durable transfer data. Repair/reinstall after uninstall or interrupted
  setup; no manual deletion, uninstall or reboot should be a prerequisite.
- Launch the newly installed WebUI once, restore previously authorised services
  and normal updater scheduling without a competing restart, and positively
  verify a single live instance and the exact selected commit before success.
  Report the actual installed and live SHA, cleanup and failure reasons.
  If develop advances during installation, disclose the verified snapshot;
  subsequent automatic updates may converge without an unbounded chase.
- Treat violations as P0 regressions. Use isolated fake-process and native
  temporary-install fixtures on all three operating systems, including
  already-running, wedged, stale/updater-owned locks, persistent service,
  missing installation, same-SHA reinstall, failure and rollback paths.
  No live receiver or user desktop needed; no unverified acceptance claims.

## Media-first presentation

`panel_ui.PanelMixin` builds the window (player beside a tabbed side panel) and
reflows it; `cast_ui.UiMixin` builds the player and the cards placed in the tabs. `cast_settings.SettingsCardMixin`
builds the collapsible inline player settings card; its original widgets
remain active while collapsed. `preferences_ui.PreferencesWindow` is the
searchable native libadwaita window, created only on request.
`preference_choices.py` provides pure options mapped to existing handlers.

The Preferences window reads `MainWindow.cfg` and delegates updates through
the **existing** GTK widget callbacks. Do not persist a second state store,
duplicate subtitle validation, or issue receiver commands in preferences.
The colour scheme uses the registered application action, retaining automatic
theme semantics. GTK-free tests verify mappings and source wiring.

## Threading and module opportunities (19 November 2026)

- Media probing, encoding and LAN work **already use background threads**.
  Prefer profiling event-loop jank to inventing additional workers.
- `cast_widgets.Async.run` creates one daemon thread **per invocation**.
  Bursts of device polling or volume commands can create unbounded workers.
- Short transport/status requests and long DLNA/FFmpeg conversions require
  separate bounded domains. One shared FIFO pool would starve critical
  playback commands behind long conversions.
- Carry receiver/session generation and cancellation identity into callbacks;
  discard stale replies before touching GTK or another receiver. Coordinate
  with existing issues #16, #68 and #93.
- GTK4 widgets stay on the **main GLib context**. Use `GLib.idle_add` for
  worker results, not direct background widget access.
- Configuration persistence is synchronous but bounded; if profiling shows
  UI stalls, coalesce writes with a *serialised* worker and flush on exit.
- Keep new GUI features outside the growing `cast_ui.py` mixin; this change
  extracted `cast_settings.py` specifically to meet code-size budgets.

Tracked worker-lifecycle follow-up:
[#194](https://github.com/gmanldn/smoothcast/issues/194).

## Research and design basis

- [GNOME adaptive layouts](https://developer.gnome.org/hig/guidelines/adaptive.html):
  readable controls across small and large windows.
- [GNOME menu and preferences conventions](https://developer.gnome.org/hig/patterns/controls/menus.html)
  and [Ctrl+, shortcut](https://developer.gnome.org/hig/reference/keyboard.html).
- [libadwaita PreferencesWindow](https://gnome.pages.gitlab.gnome.org/libadwaita/doc/main/class.PreferencesWindow.html):
  searchable grouped settings with standard accessible rows.
- [GTK threading](https://docs.gtk.org/gtk4/section-threading.html):
  UI object access is restricted to the main loop.


### Adaptive Queue workspace (5 December 2026)

**Owner-approved 16 December 2026 (#7791): preserve the compact Queue bar / expanded inspection interaction.** Accepted idle rows are compact by default; pointer hover or keyboard focus reveals the larger, in-row factual detail, without expanding unrelated rows. Moving the pointer into the detail keeps it visible; leaving the row and moving focus away restores its original compact geometry. Active playback, preparation and transfers remain automatically expanded; suppress incidental hover/focus expansion while dragging, not active detail. Preserve the current masthead-blue semantic tint, classic action rail and narrow-width wrapping (#7780); theme changes must not alter this interaction. This is a regression-protected product contract, not an invitation to redesign. Retain the Ring1 served-page disclosure guard in `tests/test_ring1_queue_actions.py` and real-browser adaptive/rail checks in `tests/test_portal_queue_browser.py`.
The Queue list is the primary transfer and playback workspace. No separate Up Next heading or duplicate live transfer dashboard. Automatically expand active playback, preparation, upload, download and mesh-copy rows; compact accepted idle rows and reveal known detail on hover or keyboard focus. Display size, received and durable offsets, measured rate, remaining time, type, route and real status; unknown data remains unknown. Preserve cancellation, pause/resume, reorder, permissions, stable identities and diagnostic history. Owner 16 December (#7794): expose one Add To Queue button which opens an explained accessible dialog for choosing/reviewing files (Up Next by default, optional video Play now) or pasting a supported link; neither choice submits automatically. Keep Find Media and host-only Add A Library Folder As A Mesh Shared Source as separate toolbar actions. Preserve Live shortcuts, drag/drop, music-folder import, and all existing transfer controls. Keep both chooser options visibly grouped with their explanations and classic controls. Clear selection (#7802) discards only unsubmitted local file drafts, restores compact review and safe Up Next intent, never cancels a live/resumable transfer or changes accepted media or link drafts. Distinct priority insertion requires a durable server-side intent, not a client guess or filename match.
