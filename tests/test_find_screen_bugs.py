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
    assert "if(rows.size+progressRows.size>=magnetResultLimit)continue;" in JS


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


def test_progressive_magnets_follow_filter_and_share_previous_result_cap():
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("node is not installed")
    start = JS.index("  function visibleProgressCount(){")
    end = JS.index('  input.addEventListener("sc-find-kind"', start)
    filter_source = JS[start:end]
    start = JS.index("  function updateProgressRows(payload,current){")
    end = JS.index("  async function drain(){", start)
    harness = r"""
const assert=require("node:assert/strict");
class Node{
  constructor(){this.children=[];this.dataset={};this.hidden=false;this.events={};this.textContent=""}
  append(...items){this.children.push(...items)}
  before(){}
  setAttribute(){}
  addEventListener(name,fn){this.events[name]=fn}
  querySelectorAll(selector){return this.children.flatMap(child=>[
    ...(selector==="."+child.className?[child]:[]),...child.querySelectorAll(selector)])}
}
const node=()=>new Node(),document={createElement:node},out=node(),status=node();
const previous=node();previous.className="find-group";previous.dataset.kind="film";
for(let i=0;i<48;i++){const item=node();item.className="queue-item";previous.append(item)}
out.append(previous);
const rows=new Map(Array.from({length:48},(_,i)=>[i.toString(16).padStart(40,"0"),{}]));
const progressRows=new Map();let progressBox=null,kindFilter="",searchNote="",staleNote="",lastStatus="",magnetIncomplete=false;
const magnetResultLimit=50,applyWorkKind=()=>{},groupKind=r=>r.kind||"other",metaText=r=>r.title;
let summary="",copies=0,current=true;const paintMagnetSummary=text=>summary=text;
const copyField=async()=>{copies++;return true};
"""
    checks = r"""
(async()=>{
const film={id:"a".repeat(40),kind:"film",title:"Open film"};
const music={id:"b".repeat(40),kind:"music",title:"Open music"};
const extra={id:"c".repeat(40),kind:"film",title:"Beyond cap"};
kindFilter="music";searchNote="Searching SmoothCast’s known sources…";
updateProgressRows({results:[film,music,extra]},()=>current);
assert.equal(progressRows.size,2);
assert.equal(progressRows.get(film.id).hidden,true);
assert.equal(progressRows.get(music.id).hidden,false);
applyKind();assert.match(summary,/1 result found/);
assert.equal(previous.hidden,true);
const filmCopy=progressRows.get(film.id).children[1].children[0];
await filmCopy.events.click();assert.equal(copies,0);
kindFilter="film";applyKind();
assert.equal(progressRows.get(film.id).hidden,false);
assert.equal(progressRows.get(music.id).hidden,true);
await filmCopy.events.click();assert.equal(copies,1);
assert.match(summary,/48 of 48 previous results/);
searchNote="";magnetIncomplete=true;
assert.deepEqual(applyKind(),{count:49,total:50});
assert.equal(summary,"49 magnet results · Search incomplete");
kindFilter="";assert.deepEqual(applyKind(),{count:50,total:50});
kindFilter="book";assert.deepEqual(applyKind(),{count:0,total:50});
assert.equal(summary,"No magnets match this filter · Search incomplete");
kindFilter="film";progressBox.hidden=true;
assert.deepEqual(applyKind(),{count:48,total:48});
await filmCopy.events.click();assert.equal(copies,1);
})().catch(err=>{console.error(err);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + filter_source + JS[start:end] + checks,
                   text=True, check=True, timeout=30)
