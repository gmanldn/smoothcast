"""#9117: no dead torrent buttons, an honest works heading, and singular counts."""
import portal_page_js

JS = portal_page_js.JS


def test_no_worker_greys_out_add_and_cast_but_leaves_the_layout():
    assert "if(linkCapabilities.magnet===false){add.disabled=cast.disabled=true;" in JS
    assert "pickBar.add.disabled=pickBar.cast.disabled=linkCapabilities.magnet===false;" in JS


def test_catalogue_cards_have_their_own_heading():
    assert 'heading.textContent="Titles found online";sections.unshift(heading);' in JS


def test_single_counts_read_as_singular():
    for plural in (' results found; checking', ' previous results.":""',
                   '+" catalogue results. "', '+" YouTube results. Choose'):
        assert plural not in JS


def test_magnet_results_and_manual_sites_are_separate_and_status_visible():
    import portal
    import portal_page_css
    html = portal._HTML
    assert html.index('id="magnetLiveSummary"') < html.index('id="magnetResults"')
    assert html.index('id="magnetResults"') < html.index('id="magnetManualSearches"')
    assert "Manual website searches" in html
    assert "#magnetResultsPanel #magnetLiveSummary{" in portal_page_css.CSS
    assert "function updateProgressRows(payload,current)" in JS
    assert "if(progressRows.size>=magnetResultLimit)continue;" in JS
