"""The identify box shows passive context (service, length) before asking (#7969)."""
import headless_external
import portal_identify_panel


def test_hint_names_known_service_and_length():
    hint = headless_external._identity_hint({"display_name": "Netflix", "duration": 7140})
    assert hint == {"provider": "Netflix", "length": "1:59:00"}


def test_hint_omits_unknown_service_and_unknown_length():
    assert headless_external._identity_hint({"display_name": "Mystery App"}) is None


def test_panel_renders_hint_element():
    assert 'id="identifyHint"' in portal_identify_panel.HTML
    assert "identity_hint" in portal_identify_panel.JS
