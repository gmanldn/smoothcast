# Category tests (#7104)

A category test derives its members from the source of truth (the served page, a registry,
a token table), asserts a property of every member, and names the missing registration on
failure. Never keep a hand-written member list that a new pane, button or font can miss (#6173).

Rules: run in the unit tier; exempt only through an `ALLOW_*` dict with a reason; ratchets
(e.g. tiny-text count) may only go down; prove it bites by deleting one registration and
watching the test fail.

Live: `tests/test_category_consistency.py` — panes (contract, essentials, heading, nav),
buttons (accessible name, explicit type, unique ids), fonts (token families, tiny-text ratchet).
Also live: `tests/test_category_audio_settings.py` (every compressor setting: range-safe, on the page, helped, reaches FFmpeg; every preset and profile).
Next: API route contracts, backend parity, test-tier assignment.

- `tests/test_category_routes.py`: members from `portal_routing.ROUTES`. Public routes, CSRF-exempt mutators and schema debt are allowlisted or ratcheted.
- Colour: every `var(--x)` must be defined; hard-coded hex colours are a ratchet (`HEX_COLOUR_BASELINE`).

- Live primary entry actions (#10652, owner correction 2 January 2027): discover the
  entry rail members from served markup, require the common `data-entry-action`
  role, reject pane-local palette overrides, and keep the paste input and Add
  at a 44px minimum height. Ring1: `tests/test_category_consistency.py`.
  Ring2: `tests/test_live_link_box.py`, computed light/dark paint, enabled and
  disabled controls, hover/focus, 320/390/1280px viewport geometry and no overflow.
  A change in layout, order or emphasis does not authorise reclassifying a
  primary control or rewriting an independent category expectation to match
  the new CSS. Keep the old contract unless the owner expressly changes it;
  document the specific exception and test it separately. Do not use selector
  specificity escalation to defeat shared palette or accessibility state rules.
