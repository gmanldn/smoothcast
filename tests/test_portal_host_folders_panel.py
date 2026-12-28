"""Direct tests for portal_host_folders_panel (#2823): static host-only folder editor markup."""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import portal_host_folders_panel as panel
import settings_catalog


def test_panel_is_static_and_deterministic():
    assert panel.panel_html() == panel.panel_html()
    assert isinstance(panel.panel_html(), str) and panel.panel_html().strip()


def test_panel_starts_hidden_and_is_gated_on_host_controls():
    html = panel.panel_html()
    assert re.search(r'<section id="hostFolders"[^>]*\shidden', html)
    assert 'getElementById("hostSettingsControls")' in html
    assert "box.hidden=gate.hidden" in html


def test_no_embedded_paths_or_names():
    html = panel.panel_html()
    home = os.path.expanduser("~")
    assert home not in html and os.environ.get("USER", "\0") not in html.replace("\0", "")
    for needle in ("/home/", "/Users/", "/media/", "/mnt/", "C:\\", "file://"):
        assert needle not in html, needle
    # the only values rendered into elements come from the host-session reply
    assert 'class="host-folder-list"></ul>' in html
    assert 'id="hostSubtitleFileCurrent" class="field-hint"></p>' in html
    assert 'id="hostStorageCurrent" class="field-hint"></p>' in html


def test_dynamic_data_never_uses_html_sinks_or_inline_handlers():
    html = panel.panel_html()
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
                 "createContextualFragment", "srcdoc", "eval(", "new Function"):
        assert sink not in html, sink
    assert not re.search(r"<[^>]+\son[a-z]+\s*=", html)
    assert "javascript:" not in html.lower()
    assert "textContent" in html
    # element helper writes text via textContent only
    assert "n.textContent=text" in html


def test_paths_are_written_with_textcontent_or_aria_labels_only():
    html = panel.panel_html()
    assert 'el("strong",f.path)' in html
    assert 'el("span",path)' in html
    assert 'byId("hostFolderBrowserPath").textContent=d.path' in html
    assert '"Current: "+d.storage.path' in html


def test_control_ids_are_unique():
    ids = re.findall(r'\sid="([^"]+)"', panel.panel_html())
    assert len(ids) == len(set(ids))
    for needed in ("hostFolders", "hostLibraryAdd", "hostSubtitleAdd", "hostStorageChoose",
                   "hostFolderBrowser", "hostFoldersStatus"):
        assert needed in ids


def test_catalogue_embeds_panel_once_and_stays_stable():
    first = settings_catalog.web_overview_html()
    assert first == settings_catalog.web_overview_html()
    assert first.count(panel.panel_html()) == 1
    assert first.count('id="hostFolders"') == 1


def test_panel_shows_the_indexer_failure_notice_from_state():
    html = panel.panel_html()
    assert re.search(r'<p id="hostLibraryIndexNote"[^>]*\shidden></p>', html)
    assert "d.indexer.failed" in html and "d.indexer.message" in html
    assert "innerHTML" not in html
