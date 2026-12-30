"""The header, rail and invite keep their size and place at every width (#10333).

The page-wide layout rules read attributes on <html> that the page sets itself. The sizes
below are the owner-approved ones, not values read back from the stylesheet.
Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

# Set the state the way the page does, let its observer run, then measure: all in one task,
# so a status update cannot put the room's own state back in between.
MEASURE = r"""async ({open, update, transfer, playing, float, collapsed}) => {
  const at = id => document.getElementById(id), box = node => node.getBoundingClientRect();
  const shown = id => at(id).getClientRects().length > 0;
  at('dashboard').hidden = !open;
  at('dashboard').toggleAttribute('data-room-rail-collapsed', false);
  if (collapsed) at('dashboard').setAttribute('data-room-rail-collapsed', 'true');
  await null;  // opening the room makes the page set its own now-playing chip; set ours after it
  at('updateBtn').hidden = !update; at('barTransfers').hidden = !transfer;
  at('barNow').hidden = !playing; at('floatBar').hidden = !float;
  at('barTransferCount').textContent = '2 transfers';
  await null;
  const main = getComputedStyle(document.querySelector('main'));
  return {bar: box(at('appBar')).height, padding: parseFloat(main.paddingInlineStart),
    transfers: shown('barTransfers'), now: shown('barNow'), float: shown('floatBar'),
    invite: shown('roomInvite'), intro: getComputedStyle(at('roomTop')).position,
    nav: open ? parseFloat(getComputedStyle(document.querySelector('#dashboard>nav')).top) : null,
    offset: parseFloat(getComputedStyle(at('hostFolders')).scrollMarginTop)};
}"""
BASE = {"open": True, "update": False, "transfer": False, "playing": False, "float": False, "collapsed": False}


def _bar(width, update, transfer, playing):
    second_row = (width <= 960 and (update or transfer)) or (width <= 760 and playing)
    return (100 if width <= 560 else 112) if second_row else 76 if width <= 560 else 92


@pytest.mark.parametrize("width", [320, 390, 760, 1280])
def test_header_rail_and_invite_keep_their_place(width):
    room = Room(["/media/film-1.mp4"])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (width, 800))
            page = ann.page
            ann.open("queuePanel")
            for bits in range(8):
                state = dict(zip(("update", "transfer", "playing"), (bool(bits & bit) for bit in (1, 2, 4))))
                seen = page.evaluate(MEASURE, {**BASE, **state})
                bar = _bar(width, **state)
                assert abs(seen["bar"] - bar) <= 1, (width, state, seen)
                assert seen["transfers"] == state["transfer"], (width, state, seen)
                assert seen["intro"] == "absolute" and not seen["invite"], (width, state, seen)
                assert not seen["float"], (width, state, seen)

                closed = page.evaluate(MEASURE, {**BASE, **state, "open": False, "float": True})
                assert not closed["transfers"] and not closed["float"], (width, state, closed)
                assert closed["intro"] != "absolute" and closed["invite"], (width, state, closed)

            plain, floating = page.evaluate(MEASURE, BASE), page.evaluate(MEASURE, {**BASE, "float": True})
            assert floating["float"]
            bar = _bar(width, False, False, False)
            below = 0 if width >= 1100 else 47 if width <= 760 else 59
            assert abs(floating["nav"] - (bar + below)) <= 1, floating
            # A Settings section jumped to must clear the floating bar as well as the header.
            assert plain["offset"] == 72, plain
            assert floating["offset"] == bar + (112 if width <= 760 else 140), floating
            if width >= 1100:
                collapsed = page.evaluate(MEASURE, {**BASE, "collapsed": True})
                assert abs(plain["padding"] - collapsed["padding"] - 80) <= 1, (plain, collapsed)
                assert plain["padding"] >= 136 and collapsed["padding"] >= 56, (plain, collapsed)
            else:
                assert plain["padding"] < 56, plain

            page.evaluate(MEASURE, BASE)
            ann.open("homePanel")
            live = page.evaluate(MEASURE, {**BASE, "playing": True})
            assert live["invite"] and not live["now"], live
            ann.assert_clean()
    finally:
        room.close()
