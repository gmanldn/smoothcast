# 2.8 journey coverage and playback qualification (Refs #5914 #5056)

The owner requires hundreds of meaningful journeys through the application, and
VLC-grade everyday playback backed by a complete test set. This plan extends
the existing Granite 1, browser, native and virtual-device gates; it is not a
new runner or a replacement for existing coverage. #5056 remains the release
acceptance ledger. A planned scenario is not a pass.

## First executable slice: navigation graph

`tests/test_major_browser_journeys_navigation_matrix.py` is automatically
discovered by `scripts/ci/major_browser_smoke.py`. It drives the real served
portal with the existing hermetic Room/Guest Chromium harness.

- Every directed distinct pair of top-level panes, in desktop and phone
  viewports, for idle, playing and paused host states.
- Every distinct ordered triple of panes during active desktop playback.
- Deterministic Euler walks share setup and navigation steps. Triple batches
  overlap by two nodes; independent permutation enumeration detects missing
  and duplicated windows.
- At each step assert one visible blade, one correct current navigation link,
  no horizontal page overflow, no unintended command, stable host queue,
  playback identity/state/position/volume/receiver and session/queue revision,
  no receiver scans, browser exceptions, unexpected HTTP failures or foreign
  network traffic.
- Back/forward and actual reload in each pair profile. Six additional
  two-guest workflows pause, detour via Find/Media/Mesh, observe a concurrent
  queue edit, return and resume without restarting the media.

For n=9, 6*n*(n-1) + n*(n-1)*(n-2) = 936 state-qualified route
windows (432 pairs + 504 triples). For n=8 after Screens is folded into Mesh,
the same contract produces 672 (336 + 336). These are overlapping route
windows within batched browser cases, not hundreds of separately launched
browsers or hundreds of independently certified functional outcomes.
The additional six workflows are separately parametrized. Pane count comes
from the current navigation model, and the served navigation must match it.
Dedicated pane inventory tests remain the authority for owner-directed tabs.

## Functional coverage backlog: executable acceptance, not a checklist of clicks

Use equivalence classes and pairwise coverage across the axes below; use
exhaustive combinations for small safety-critical state machines. Add three-way
coverage for known interaction risks. Do not multiply all axes blindly.
Every journey must assert the relevant user-visible result and independent
host/receiver/media oracle, not merely absence of errors.

| Family / acceptance authority | Scenario dimensions and critical outcomes |
| --- | --- |
| First run, session, consent (#5291 #5298 #5142) | host/guest, PIN/no PIN, valid/invalid/expired session, reload, offline join, reconnect, explicit/cancelled receiver selection, room switch; no unintended input seizure or privilege escalation |
| Acquisition (#570 #1244 #4930) | chooser/drop/link/library, single/batch, compatible/incompatible, duplicate, interruption, retry, disk full, source removed, host failover; verified bytes/catalogue, no duplicate queue item or false complete |
| Search and metadata (#4173 #4918 #5027) | exact/ambiguous/no match, multilingual, stale/slow provider, malformed artwork, cancellation and changed query; independent identity/provenance and no stale result |
| Queue (#5031 #5069 #4974) | add, reorder, remove, vote, clear, next/previous; empty/single/many, active item, concurrent guest edit, stale revision, back/reload; order convergence, no unintended playback |
| Codec/container and fallback (#5110 #5062 #5063) | real synthetic MP4/MOV/MKV/WebM/AVI/TS/MPG plus supported legacy/audio, H.264/HEVC/VP8/VP9/AV1/MPEG-2/MPEG-4 and common audio; direct/remux/transcode/typed refusal, corrupt/DRM/unsupported, seek and completion; decoded samples/frames and route proof |
| Transport and restoration (#5030 #5067 #4409) | local vs cast, play/pause/seek/frame-step/speed/volume/track, rapid changes, generation replacement, reload/update; source position and intent preserved; never auto-resume paused media or mutate unrelated receiver |
| Timing (#5133 #5134) | synthetic visual/audio/cue markers, positive/negative PTS, VFR and fixed fps, seeks, buffering, speed and track switch, native/remux/transcode/HLS; worst absolute A/V <=40 ms for controlled 25+ fps and caption <=100 ms (quantisation-aware), no drift or stale cues |
| Audio/picture (#5042 #5043 #5044 #4410) | local/receiver target, actual stereo meters, mute/gain/EQ/rotation/zoom, unsupported capability, restore defaults; decoded output, no unnecessary restart or DSP on wrong target |
| Mesh, Screens, receivers (#5123 #5131 #5132) | discovery/absence/staleness, reconnect, offline node, simulated protocol/capability profiles, 1/2/5/20 nodes, selected versus other receiver; truthful topology and authorised commands only |
| Settings and accessibility (#5111 #3148) | host/guest visibility, all groups, dirty drafts, persistence, keyboard, screen reader semantics, themes, reduced motion, phone/tablet/desktop; no hidden pane leaks or lost focus |
| Updates and continuity (#5086 #5092 #1976 #5107) | routine update, staged/rejected/rollback, active/paused/idle, upload ongoing, reconnect, changed build, dirty draft; no duplicate command, stale state, unintended restart or playback disruption |
| Failure and resource pressure (#5144 #1235 #1243 #5766) | timeouts, malformed response, dropped acknowledgement, disk/CPU/memory pressure, cache corruption, cancellation, peer loss; bounded retries/cleanup, honest state, preserve durable media and unaffected sessions |

Each functional slice needs stable scenario IDs, starting state and fixture,
ordered human actions, expected intermediate and terminal invariants,
positive and negative controls, required platform/device evidence, exact
source SHA and JUnit/logs. Where media is involved, use the shipped FFmpeg
and independently decoded sample/frame/cue evidence. Browser routing with
a fake receiver is not physical-device or actual codec proof. Physical
receiver evidence is separate; do not touch the user's devices in CI.

## Coverage metrics and performance

Report required/executed/passed/failed/skipped by scenario family and
platform, covered ordered transitions and combinations, uncovered
requirements, actual wall time and slowest batches. Keep raw route counts
separate from functional acceptance and line/branch coverage. Require
100% of the explicitly required finite matrix with no mandatory skips for
release; unknown and unsupported combinations must be documented, not
counted as playable. A new feature or regression adds an explicit oracle and
a scenario, not a waiver. Reuse existing suites before adding duplication.

Run the focused lane:
```sh
python3 scripts/ci/major_browser_smoke.py tests/test_major_browser_journeys_navigation_matrix.py
```
Then run the normal complete exact-SHA browser gate and native/FFmpeg/
virtual-receiver qualification. Focused runs are not release sign-off.
No claim of achieved VLC parity or completed functional matrix is made.
