# WebUI visual acceptance (#455)

Owner-approved 8 December 2026. The committed `tests/visual_contract.json` is the
normative computed-layout baseline: every one of eight panes, phone (320px)
and desktop (1440px), light/dark, single selected pane, full width, no sideways
overflow, blue navigation outline/selected colour, bold text and 44px targets.
The existing exact-SHA browser gate renders 32 first-viewport screenshots using
the real loopback room, fixed paused media and queue/transfer data, no real LAN
or receiver, a fixed viewport, locale, time zone and reduced motion. The test
does not launch another qualification job. Header version and ephemeral room
address are masked only in the images, not in geometry assertions.

Pixel comparison is a separate explicit acceptance stage. There were no
committed PNG baselines when this work began. CI uploads candidate images from
the actual admitted SHA; download and inspect all 32 before committing the
approved images to `tests/visual_baselines/` and set the committed contract's
`pixel_baseline_status` to `approved` in the same PR. The capture artifact's
`visual-status.json` distinguishes geometry passed from pixel pending/failed/passed.
Deleting all approved PNGs cannot disable the gate. Do not claim pixel acceptance
during bootstrap. Never auto-rebaseline from CI, never change the threshold to
hide a regression. Once any PNG is committed, every required baseline/render
must exist and pass the existing 0.2% changed-pixel/8-channel tolerance.
CI uploads current images and red diffs even when comparison fails.

Local isolated capture: `python3 scripts/visual_gallery.py --capture --out visual-out`.
Review candidates, commit via normal ticket PR. Comparison:
`python3 scripts/visual_gallery.py --out visual-out`. Missing on both sides
is failure. No command rewrites committed baselines. Pixel capture should be
performed on a consistent Ubuntu/Chromium/font environment; if renderer drift
occurs, investigate and review rather than silently accept. Full-page and
GTK captures are outside this first-viewport web scope.


## Reviewed baseline integrity (#7553)

The gallery now retains the original scenarios plus 12 authenticated Audio
host/guest captures (1672×941, 820×900, 390×844, both themes). Use the complete
`room_names()` inventory rather than the historical screenshot count above.

On explicit owner approval, commit the full required PNG inventory and
`tests/visual_baselines/approval.json` atomically with the approved contract.
The JSON has schema 1, an `owner_approval` reference to the actual review
decision, the exact reviewed 40-hex `candidate_sha`, and a `sha256` mapping
from every required PNG filename to its lowercase 64-hex digest. Do not invent
approval or derive it from current implementation. Missing, replaced, extra or
symlinked images, missing/invalid manifest, and scenario changes invalidate
comparison. Ring1 checks the committed inventory; the browser and CLI gates
recheck before comparison. Capture-only still creates unapproved candidates.

This is an integrity/audit fence, not authentication: editing the manifest and
images together or deleting the entire evidence set and downgrading status
requires a separate base-vs-head owner-authorisation gate. Pending review with
no evidence remains unverified, not release acceptance. Do not mark approval
until the owner has actually approved the reference.
