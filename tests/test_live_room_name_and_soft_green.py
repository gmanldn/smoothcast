"""Live room name glows instead of sitting in a box; entry actions use Signature Sweep; update rollover stays quiet."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import design_tokens as dt
import portal
import portal_page_finish_css as finish
from portal_pane_identity_css import CSS as IDENTITY

HTML = portal._HTML
SCRIPT = HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def _rule(selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", finish.CSS)
    assert match, selector
    return match.group(1)


def test_room_identity_box_has_no_green_box():
    rule = _rule("#dashboard #roomIdentityBox")
    assert "border:0" in rule and "background:none" in rule and "box-shadow:none" in rule
    assert "--nav-active" not in rule and "--nav-outline" not in rule


def test_room_name_is_bold_with_green_glow_around_letters():
    identity_rule = IDENTITY.split("{", 1)[1].split("}", 1)[0]
    assert "#homeHeading" in IDENTITY.split("{", 1)[0]
    assert IDENTITY in finish.CSS
    rule = _rule("#dashboard h2.pane-title")
    assert "text-shadow" in identity_rule and "var(--room-glow)" in identity_rule
    weight = int(re.search(r"font-weight:(\d+)", rule).group(1))
    assert weight >= 700
    assert "text-shadow" in rule and "var(--room-glow)" in finish.CSS


def test_prefix_stays_plain_and_rename_link_stays_clickable():
    assert "text-shadow" not in _rule("#dashboard #roomIdentityPrefix")
    link = _rule("#dashboard #roomRenameLink")
    assert "position:absolute" in link and "inset:0" in link


def test_high_contrast_drops_glow_for_underline():
    tail = finish.CSS[finish.CSS.index("#roomRenameLink:focus-visible"):]
    assert "prefers-contrast:more" in tail and "text-shadow:none" in tail and "underline" in tail


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_room_glow_token_is_green_and_served(scheme):
    glow = dt.SCHEMES[scheme]["room_glow"]
    r, g, b = (int(glow[i:i + 2], 16) for i in (1, 3, 5))
    assert g > r and g > b
    assert "--room-glow" in dt.css()


def test_entry_green_is_softer_but_still_green_and_readable():
    """Stable historical test ID; owner-approved #8595 replaces green with blue.

    Preserve the readability and cross-scheme contract; pin the new identity.
    """
    assert (dt.DARK["entry_fill"], dt.DARK["entry_fill_end"]) == ("#24E3ED", "#50ADFF")
    for scheme in dt.SCHEMES.values():
        for fill in (scheme["entry_fill"], scheme["entry_fill_end"]):
            r, g, b = (int(fill[i:i + 2], 16) for i in (1, 3, 5))
            assert b > r and b > g
            assert dt.contrast_ratio(scheme["entry_text"], fill) >= 7
    assert dt.LIGHT["entry_fill"] == dt.DARK["entry_fill"]


def test_entry_action_background_is_soft_and_translucent():
    """Stable historical test ID; #8595 explicitly replaces translucency."""
    assert "color-mix(in srgb,var(--entry-fill) 74%,transparent)" not in finish.CSS
    assert "color-mix(in srgb,var(--entry-fill-end) 74%,transparent)" not in finish.CSS
    assert "linear-gradient(135deg,var(--entry-fill),var(--entry-fill-end))" in finish.CSS
    assert "background:var(--entry-fill);box-shadow:none" in finish.CSS
    assert "var(--button-disabled)" in finish.CSS
    assert "var(--button-focus)" in finish.CSS


def test_rollover_snapshot_survives_failed_poll_and_window_is_long():
    assert "function updateRolloverState(" in SCRIPT
    assert "<240000" in SCRIPT
    assert "else if(!updateRolloverState(window.scUpdateSnapshot?.d))window.scUpdateSnapshot=null" in SCRIPT
    # #8870: failures publish through the recovery strip; both routes stay quiet in a rollover.
    assert 'if(!strip&&!updateRolloverExpected())showError("errorDash",recoveryNoticeError)' in SCRIPT
    assert "if(updateRolloverExpected()){if(!strip.hidden)strip.hidden=true;return}" in SCRIPT


NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_rollover_state_logic_in_node():
    start = SCRIPT.index("function updateRolloverState(")
    end = SCRIPT.index("function updateRolloverExpected(){")
    end = SCRIPT.index("\n}\n", end) + 3
    body = SCRIPT[start:end]
    prog = body + r"""
const assert=require("node:assert/strict");
let now=1e6;Date.now=()=>now;const window={};let scReloadWhenBack;
assert.equal(updateRolloverExpected(),false);
window.scUpdateSnapshot={at:now,d:{state:"restarting"}};
now+=200000;assert.equal(updateRolloverExpected(),true);
now+=50000;assert.equal(updateRolloverExpected(),false);
now=1e6;window.scUpdateSnapshot={at:now,d:{state:"idle"}};assert.equal(updateRolloverExpected(),false);
window.scUpdateSnapshot={at:now,d:{state:"deferred",needs_restart:true,auto_restart:true}};assert.equal(updateRolloverExpected(),true);
window.scUpdateSnapshot={at:now,d:{state:"deferred",needs_restart:false,auto_restart:true}};assert.equal(updateRolloverExpected(),false);
window.scUpdateSnapshot=null;assert.equal(updateRolloverExpected(),false);
"""
    result = subprocess.run([NODE, "-e", prog], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_soft_green_composited_text_stays_legible(scheme):
    """Stable historical test ID; sample the new opaque gradient at 101 points."""
    colors = dt.SCHEMES[scheme]
    for fraction in range(101):
        composite = "#" + "".join(
            f"{round((1 - fraction / 100) * int(colors['entry_fill'][i:i+2], 16) + fraction / 100 * int(colors['entry_fill_end'][i:i+2], 16)):02x}"
            for i in (1, 3, 5))
        assert dt.contrast_ratio(colors["entry_text"], composite) >= 7


def test_static_heading_focus_does_not_draw_a_box_but_rename_focus_does():
    assert _rule("#dashboard h2.pane-title:focus") == "outline:none"
    assert "outline:3px solid var(--focus)" in _rule("#dashboard #roomRenameLink:focus-visible")
