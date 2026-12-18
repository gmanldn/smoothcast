"""Fast checks for honest Companion disclosures at the point of consent."""
from pathlib import Path

import pytest
import sender_companion_files as companion


@pytest.mark.unit
@pytest.mark.parametrize("surface", [
    companion.POPUP_HTML, companion.GUIDE_HTML, companion.OFFER_SCRIPT,
])
def test_room_and_online_lookup_disclosed_on_each_customer_surface(surface):
    assert "Room members can see" in surface
    assert "parsed title to catalogue providers" in surface


@pytest.mark.unit
def test_audio_consent_and_metadata_lookup_disclosed_before_share():
    popup = companion.POPUP_HTML
    button = popup.index('id="share"')
    assert popup.index('id="estimateAudio"') < button
    assert popup.index("Room members can see") < button
    assert popup.index("parsed title to catalogue providers") < button
    assert popup.index("never audio") < button
    assert 'id="estimateAudio" type="checkbox" style="width:auto"' in popup


@pytest.mark.unit
def test_policy_distinguishes_live_expiry_from_host_retention():
    policy = (Path(__file__).resolve().parents[1] / "docs" / "COMPANION_PRIVACY_DRAFT.md").read_text(
        encoding="utf-8")
    for phrase in ("Not published or approved", "three seconds", "ten seconds",
                   "not promises of deletion", "catalogue providers", "plaintext LAN HTTP"):
        assert phrase in policy
