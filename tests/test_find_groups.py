"""Magnet results carry a media kind and an honest unknown seed count (#2070)."""
import json

import link_acquisition as links
import portal

LICENCE = "https://creativecommons.org/publicdomain/zero/1.0/"


def _raw(*rows):
    return json.dumps({"response": {"docs": list(rows)}}).encode()


def test_archive_candidates_map_mediatype_to_kind():
    raw = _raw({"identifier": "film-a", "title": "Open film", "licenseurl": LICENCE, "mediatype": "movies"},
               {"identifier": "song-a", "title": "Open film song", "licenseurl": LICENCE, "mediatype": "audio"},
               {"identifier": "book-a", "title": "Open film book", "licenseurl": LICENCE, "mediatype": "texts"},
               {"identifier": "odd-a", "title": "Open film odd", "licenseurl": LICENCE, "mediatype": "software"})
    kinds = {row["archive_id"]: row["kind"] for row in links.archive_candidates(raw, "open film")}
    assert kinds == {"film-a": "film", "song-a": "music", "book-a": "book", "odd-a": "unknown"}


def test_archive_result_never_claims_a_seed_count():
    candidate = {"archive_id": "film-a", "title": "Open film", "license": LICENCE, "kind": "film"}
    source = open(links.__file__, encoding="utf-8").read()
    assert '"seeders": None, "seed_provenance": "unknown"' in source
    assert candidate["kind"] == "film"


def test_room_page_groups_results_by_kind_and_labels_unmeasured_seeds():
    html = portal._HTML
    assert "find-group-head" in html and "Seeds not measured" in html
    # Unknown or missing kinds land in Other, never dropped (rows are keyed by infohash since
    # counts update in place, so the kind is resolved once per row).
    assert 'const groupKind=result=>result.title_match_rank===0?"related":(["book","film","music","show"].includes(result.kind)?result.kind:"other")' in html
    assert "groups[entry.kind].push(entry.row)" in html and "Add to queue" in html


def test_search_results_use_compact_single_column_rows():
    html = portal._HTML
    assert "#findPanel #youtubeResults,#findPanel #magnetResults{grid-template-columns:1fr" in html
    assert 'add.textContent="Add to queue"' in html


def test_groups_are_collapsible_details_with_persistent_state_and_seed_order():
    html = portal._HTML
    assert 'createElement("details")' in html and 'createElement("summary")' in html
    assert "groupOpen" in html  # collapse state survives re-renders
    assert "if(q!==shownQuery||session!==shownSession)forget()" in html  # a repeat query updates rows in place
    assert "const seedRank=" in html  # fresh observed seeds first, unknown after


def test_kind_chips_filter_loaded_torrent_groups_without_requery():
    # Behaviour is proven in tests/test_major_browser_journeys_find.py; this keeps the wiring
    # visible to the default (non-browser) suite.
    html = portal._HTML
    assert 'new CustomEvent("sc-find-kind",{detail:kind})' in html
    assert 'input.addEventListener("sc-find-kind"' in html
    assert "item.dataset.kind=kind" in html and "function applyKind()" in html
    assert "open torrents match this filter" in html


def test_nested_magnet_lists_are_single_column_and_progress_names_known_sources():
    html = portal._HTML
    assert "#findPanel #magnetResults .find-group .find-list,#findPanel #magnetResults .find-season .find-list{grid-template-columns:minmax(0,1fr);gap:0}" in html
    assert "Searching SmoothCast’s known sources…" in html


def test_magnet_row_selection_and_retention_respect_expanded_capacity():
    """Execute the real browser helpers without a network or installed receiver."""
    import re
    import shutil
    import subprocess

    import pytest
    import magnet_sources

    if not shutil.which("node"):
        pytest.skip("node is not installed")
    html = portal._HTML
    limit = re.search(r"const magnetResultLimit=(\d+);", html)
    assert limit is not None and int(limit.group(1)) == magnet_sources.MAX_RESULTS == 50
    assert 'id="magnetSettingLimit" type="number" min="1" max="50"' in html
    start = html.index("function boundedMagnetRows(response)")
    end = html.index("// #8070:", start)
    helpers = html[start:end]
    assert "boundedMagnetRows(response).map" in html
    checks = r"""
const assert=require("node:assert/strict");
const available=Array.from({length:60},(_,i)=>({id:String(i)}));
assert.deepEqual(boundedMagnetRows({results:available}),available.slice(0,50));
assert.deepEqual(boundedMagnetRows({results:null}),[]);
const rows=new Map(),seen=new Set(["fresh"]),groups={film:[]};
let removed=0;
for(const item of available){
  rows.set(item.id,{kind:"film",provider:"archive",freshMeta:"Unknown seeds",
    meta:{textContent:""},row:{remove(){removed++}}});
}
assert.equal(retainUnavailableRows(rows,seen,groups,{unavailable_sources:["archive"]}),49);
assert.equal(seen.size,50);
assert.equal(groups.film.length,49);
assert.equal(removed,11);
assert.ok(rows.get("0").meta.textContent.includes("not refreshed"));
"""
    subprocess.run(["node", "-"], input="const magnetResultLimit=50;\n"+helpers+checks,
                   text=True, check=True, timeout=10)


def test_find_rows_have_multiselect_with_group_select_all_and_sticky_bar():
    """#8622: checkbox per row, per-group select-all, sticky 'N selected' bar reusing Add to queue."""
    html = portal._HTML
    assert 'pick.type="checkbox"' in html and 'all.type="checkbox"' in html
    assert 'pick.setAttribute("aria-label","Select "' in html
    assert 'all.setAttribute("aria-label","Select all "' in html
    assert 'pickBar.text.textContent=n+" selected:"' in html
    assert '.queue-actions button");if(b&&!b.disabled)b.click()' in html  # existing add action, no new endpoint
    assert "#findPanel .find-bar{position:sticky;bottom:0" in html


def test_shown_seed_counts_expire_while_the_page_stays_open():
    """#8747: an idle Find list must not keep presenting an old measurement as current."""
    import shutil
    import subprocess

    import pytest
    import find_schema

    if not shutil.which("node"):
        pytest.skip("node is not installed")
    html = portal._HTML
    start = html.index("\n", html.index('input.addEventListener("sc-find-kind"'))
    helpers = html[start:html.index("  // A row stays live", start)]
    harness = r"""
const assert=require("node:assert/strict");
let clock=1000,wall=1e12,serial=0;const timers=new Map();
Date.now=()=>wall;globalThis.performance={now:()=>clock};
globalThis.setTimeout=(fn,delay)=>{const id=++serial;timers.set(id,{at:clock+delay,fn});return id};
globalThis.clearTimeout=id=>timers.delete(id);
const rows=new Map(),progressRows=new Map();
function advance(ms){clock+=ms;wall+=ms;for(const [id,t] of [...timers])if(timers.has(id)&&t.at<=clock){timers.delete(id);t.fn()}}
"""
    checks = r"""
const FRESH=%d,counted=" seeds (tracker-reported)";
const row=(id,seeders,at,server=at,provenance="observed")=>({id,seeders,seeders_observed_at:at,seed_clock:server,seed_provenance:provenance,creator:"9"+counted});
assert.ok(seedText(row("zero",0,10000)).startsWith("0 seeds"));
assert.equal(seedText(row("old",100,10000,10000+FRESH)),"Seeds not measured");
assert.equal(seedText(row("future",100,10001,10000)),"Seeds not measured");
assert.equal(seedText(row("fake",100,10000,10000,"catalogue")),"Seeds not measured");
assert.equal(seedText({...row("absent",100,10000),seed_clock:undefined}),"Seeds not measured");
assert.equal(seedText(row("missing",100,null)),"Seeds not measured");
const a=row("a",3,10000,10000+FRESH-300),b=row("b",0,11000,11000+FRESH-50);
const first={meta:{textContent:metaText(a)}};first.freshMeta=first.meta.textContent;rows.set("a",first);
advance(100000);
const later={_meta:{textContent:metaText(b)}};progressRows.set("b",later);
assert.ok(seedText(a).startsWith("3 seeds"));
advance(50000);
assert.ok(later._meta.textContent.includes("Seeds not measured"));
assert.ok(first.meta.textContent.includes("3"+counted));
wall-=1e10;advance(150000);
for(const text of [first.meta.textContent,first.freshMeta,metaText(a)]){
  assert.ok(!text.includes("3"+counted)&&text.includes("Seeds not measured"),text);
  assert.ok(text.includes("9"+counted),"only the seed segment changes");
}
assert.equal(seedText({...a,seed_clock:10000}),"Seeds not measured");
assert.equal(seedRank(a),-1,"expired count cannot rank above fresh evidence");
advance(FRESH*1000);
assert.equal(timers.size,0,"no polling once everything has expired");
assert.ok(seedText(row("a",4,12000)).startsWith("4 seeds"));
assert.equal(seedRank(row("a",4,12000)),4);
""" % find_schema.FRESH_SECONDS
    ran = subprocess.run(["node", "-"], input=harness + helpers + checks, text=True, capture_output=True, timeout=10)
    assert ran.returncode == 0, ran.stderr
