"""Host-only export/import controls in the web Settings pane (#2094 item 14)."""
import os
import re
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import importers
import portal_host_transfer_panel as panel
import settings_catalog


def test_panel_is_served_in_the_settings_pane_and_gated_on_host_controls():
    html = settings_catalog.web_overview_html()
    assert panel.panel_html() in html
    own = panel.panel_html()
    assert re.search(r'<section id="hostTransfer"[^>]*\shidden', own)
    assert 'getElementById("hostSettingsControls")' in own and "box.hidden=gate.hidden" in own


def test_every_importer_source_is_offered_and_routes_are_the_host_only_ones():
    own = panel.panel_html()
    for name in importers.PARSERS:
        assert f'<option value="{name}">' in own
    assert 'fetch("/api/export"' in own and 'post("/api/import"' in own
    assert "apply:applyChanges" in own and "send(false)" in own  # preview is the default
    assert re.search(r'id="hostImportApply"[^>]*disabled', own)  # nothing applies before a preview


def test_dynamic_data_never_uses_html_sinks_or_host_paths():
    own = panel.panel_html()
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert sink not in own, sink
    for needle in ("/home/", "/Users/", "file://"):
        assert needle not in own


def test_import_size_limit_matches_the_server_body_cap():
    import portal
    limit = int(re.search(r"MAX_BYTES=(\d+)\*1024\*1024", panel.panel_html()).group(1)) * 1024 * 1024
    assert (limit * 4 + 2) // 3 + 1024 < portal.IMPORT_MAX_BODY


def test_script_is_valid_javascript(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node unavailable")
    script = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", panel.panel_html(), re.S))
    path = tmp_path / "transfer.js"
    path.write_text(script, encoding="utf-8")
    done = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_out_of_date_notice_is_shown_above_the_downloads():
    own = panel.panel_html()
    assert own.index("files.replaceChildren(...Object.keys") < own.index("if(d.notice)files.prepend(item(d.notice))")
