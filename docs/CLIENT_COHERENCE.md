# Client coherence: native GUI ⇄ web remote

One place that answers "are the desktop GUI and the web room remote in sync, and
is each snappy?" (epic #630). The matrix below is the index of gates: each row
names the property, the surfaces it spans, its bound, the guarding test or job,
and the status of that property today. The work itself lives in the linked
issues; this page holds the claims and `tests/test_client_coherence.py` keeps
them honest.

Read the matrix before claiming, changing or reviewing anything that touches
room state: a row's guard failing means the surfaces disagree, not that the test
is stale.

## Surfaces

| Token | Meaning |
| --- | --- |
| `desktop` | The GTK4 window (`src/cast_ui.py`, `src/cast_control.py`) |
| `web` | The LAN room remote served by `src/portal.py` |
| `mpris` | The D-Bus media session (`src/mpris.py`) |
| `cli` | `smoothcast --control` and the CLI actions |
| `receiver` | The Cast/DLNA device or the fake receiver |

Status vocabulary — no row may be `pending`:

| Status | Meaning |
| --- | --- |
| `present` | The gate exists, passes, and enforces the stated bound |
| `partial` | A gate exists but covers only part of the property |
| `gap` | No gate yet; the row names the ticket that owns it |
| `manual` | A human observation on real hardware is the only evidence |
| `isolated` | Needs the isolated GTK/Xvfb lane, not the headless fast lane |

## Matrix

| Property | Surfaces | Bound | Guard | Status |
| --- | --- | --- | --- | --- |
| Action set parity | desktop ⇄ web ⇄ mpris ⇄ cli | The action registry equals what each surface really offers; closing a gap without updating the registry and its explained entry fails | tests/test_action_parity.py::test_registry_matches_every_real_surface | present |
| Desktop state ⇄ web snapshot | desktop ⇄ web | The declared field table equals what `cast_portal._portal_handle` publishes, covers every field the room change detector observes, and a representative state round-trips through `PublishedStatus` unchanged | tests/test_state_parity.py | present |
| Browser affordances ⇄ desktop markers | desktop ⇄ web | Every `docs/WEB_DESKTOP_PARITY.md` row's desktop marker and browser control still exists, and each `partial`/`gap` row names a ticket | tests/test_web_desktop_parity.py | partial (#635) |
| Snapshot publication | desktop → web | One detached copy per published state; a reader cannot mutate the snapshot or another reader's result; `snapshot_version` advances only when the state changes and `snapshot_age_ms` is monotonic | tests/test_portal_status.py | present |
| Replayable room events | web | Event ids are `<epoch>:<n>` with strictly increasing `n`, only the same participant may replay, and the replay cache stays inside its cap | tests/test_room_event_replay.py | present |
| Multi-client conformance | desktop ⇄ web | Independent authenticated clients over the real loopback portal converge on the same room and queue view for the same revision | tests/test_room_conformance.py | present |
| Out-of-band changes reach every client | receiver → desktop ⇄ web | An out-of-band change (TV remote, Google Home, CLI, MPRIS) reaches every connected client within 1 s and names the actor | none | gap (#445) |
| Receiver capabilities drive remote affordances | receiver → web | No remote control is offered for a capability the receiver does not report | none | gap (#337) |
| Buffering and recovery visible on every remote | desktop ⇄ web | A stall or recovery is reported on every connected client, never inferred from an upload or progress counter | none | gap (#338) |
| Web control latency | web → desktop | Tap-to-acknowledged p95 ≤ 100 ms and tap-to-receiver-confirmed p95 ≤ 1 s at 1, 8 and 32 clients against a fake receiver, with no p95 regression over the checked-in baseline | tests/perf/test_control_latency.py::test_control_latency_meets_the_slos_and_the_baseline | present |
| Cross-surface freshness | desktop ⇄ web | A change on one surface reaches the other within 500 ms p95 in both directions, with no p95 regression over the checked-in baseline | tests/perf/test_cross_surface_freshness.py::test_cross_surface_freshness_meets_the_bound_and_the_baseline | present |
| Native interaction budget | desktop | With a 1,000-item queue and 32 phone pollers: play/pause, seek, volume and 1,000-item remove p95 ≤ 16 ms, 1,000-item queue rebuild p95 ≤ 150 ms, worst stall ≤ 250 ms — the load definition, SLOs and baseline check are guarded, the live measurement is not yet a CI job | tests/test_interaction_latency_benchmark.py | partial (#627) |
| UI-thread jank detection | desktop | A main-loop stall over the 100 ms threshold is recorded once per rate-limit window with at most 200 scrubbed stack samples, and a failing capturer never breaks the loop | tests/test_jank_watchdog.py, tests/test_jank_ui.py | partial (#442) |
| Desktop queue at 1,000+ items | desktop | A 1,000-item queue stays usable: bounded per-edit row work, no full rebuild per change, focus and scroll preserved | none | gap (#462) |
| Real-hardware coherence | desktop ⇄ web ⇄ receiver | Two surfaces driven side by side against a real handset and receiver, observed by a human | none | manual (#208) |

`none` means no automated gate exists yet; it is only allowed on a row whose
status is `gap`, `manual` or `isolated` and which names the owning ticket.

## How the claims are checked

- `tests/test_client_coherence.py` fails when a cited guard file or node
  disappears, when a `partial`, `gap`, `manual` or `isolated` row drops its
  ticket, when a status leaves the vocabulary above, when a row names no bound,
  or when a property listed here is deleted from the matrix.
- Fast-lane gates (`tests/test_action_parity.py`, `tests/test_state_parity.py`,
  `tests/test_web_desktop_parity.py`, `tests/test_portal_status.py`,
  `tests/test_room_event_replay.py`, `tests/test_room_conformance.py`,
  `tests/test_interaction_latency_benchmark.py`) run in the Verify *Fast syntax*
  job, and the jank detector gates (`tests/test_jank_watchdog.py`,
  `tests/test_jank_ui.py`) run in their own step of that job, so a GTK-less
  runner skips the PyGObject-dependent case instead of failing the coherence
  gates with it.
- The two opt-in performance gates run in the Verify *Search performance* job
  (full lane, `SMOOTHCAST_PERF=1`, `SMOOTHCAST_PERF_SLACK=3`) and compare against
  `docs/control-latency-baseline.json` and
  `docs/cross-surface-freshness-baseline.json`.
- Rows with no gate are statements about the present, not promises: they are the
  remaining work of #630, and the epic closes only when every row is `present`
  or `manual` with its evidence recorded.

## Linked work (#630 children)

- `partial (#635)` browser affordances ⇄ desktop markers: #635 owns the remaining
  parity gaps recorded in `docs/WEB_DESKTOP_PARITY.md`.
- `partial (#627)` native interaction budget: the evaluator, SLOs and baseline
  compare are guarded, but the live 1,000-item/32-poller measurement needs a
  runner-owned job before the row can be `present`.
- `partial (#442)` UI-thread jank detector: the detector is guarded; it is not
  yet consumed by a CI budget.
- `gap (#445)` out-of-band changes: needs a headless gate that drives an
  out-of-band actor and asserts arrival ≤ 1 s with attribution on every client.
- `gap (#337)` receiver capabilities: needs a gate that proves no remote
  affordance exists for an unreported capability.
- `gap (#338)` buffering/recovery on every remote: needs a gate over the fake
  receiver's stall and recovery sequence.
- `gap (#462)` desktop queue at 1,000+ items: needs a bounded-work gate over the
  GTK queue model without launching the real GUI.
- `manual (#208)` real-hardware coherence stays tracked in the device lane.
- #628 (state-parity ratchet) is guarded by the `Desktop state ⇄ web snapshot`
  row; keep it open until its remaining out-of-band fields land.
- #629 (cross-surface freshness) and #466 (control latency) are guarded by the
  two performance rows.

