"""SmartShare actions share the green primary-action style of the Live pane (Refs #7415)."""
import re

import portal_pool_panel


def _tag(html: str, ident: str) -> str:
    return re.search(r'<button[^>]*\bid="%s"[^>]*>' % ident, html).group(0)


def test_smartshare_actions_use_primary_action_style_not_secondary():
    html = portal_pool_panel._PANEL
    for ident in ("smartShareOpen", "smartShareImport"):
        tag = _tag(html, ident)
        assert 'class="primary-action"' in tag and "secondary" not in tag
        assert 'type="button"' in tag and "title=" in tag
    assert 'class="secondary"' in _tag(html, "smartShareImportPause")
