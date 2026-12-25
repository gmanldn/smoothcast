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


def test_magnet_section_owns_only_torrent_rows_and_metadata_is_a_sibling():
    import portal
    html = portal._HTML.split('id="magnetResultsPanel"', 1)[1].split("</section>", 1)[0]
    assert 'id="magnetResults"' in html and 'id="magnetLiveSummary"' in html
    for ident in ("magnetManualSearches", "magnetSearchLinks", "findOnlineOffers", "findOnlineWatch"):
        assert f'id="{ident}"' not in html
    assert 'workBox.setAttribute("aria-label","Recognised media (not magnet results)");panel.after(workBox)' in JS
    assert "out.before(workBox)" not in JS and "out.after(workBox)" not in JS
    assert 'kindBox.append(kindChip,kindMenu);panel.before(kindBox)' in JS
    assert 'summary.textContent=workSummary(response?.work)' in JS
