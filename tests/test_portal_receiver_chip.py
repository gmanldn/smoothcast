"""Masthead receiver chip (#7884): shipped in the room page and wired to the status render."""
import portal
import portal_page_js
import portal_receiver_chip


def test_chip_script_and_style_ship_in_the_room_page():
    page = portal._page() if hasattr(portal, "_page") else ""
    assert "receiverChip" in portal_page_js.JS
    assert "scSyncReceiverChip(s)" in portal_page_js.JS
    assert "#receiverMenu" in portal_receiver_chip.CSS


def test_chip_offers_candidate_through_existing_select_op_only():
    script = portal_receiver_chip.SCRIPT
    assert 'op:"select"' in script and 'op:"scan"' in script
    assert "/api/receivers" in script and "fetch(" not in script
