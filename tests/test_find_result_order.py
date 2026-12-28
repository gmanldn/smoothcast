"""A title sharing no word with the search is listed below those that do (Refs #9521)."""
import shutil
import subprocess

import pytest

import find_query
import portal_page_js


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_titles_sharing_no_search_word_are_listed_below_those_that_do():
    js = portal_page_js.JS
    start = js.index("      const ranks=response.title_matches&&")
    helper = js[start:js.index("      const active=document.activeElement", start)]
    harness = r"""
const assert=require("node:assert/strict");
const job={q:"Sintel film"},seedRank=r=>r.seeds||0,boundedMagnetRows=r=>r.results;
const response={results:[{id:"a",title:"Free Culture and Open Animation",seeds:9},
  {id:"b",title:"Sintel subtitles"}],title_matches:{a:0,b:0}};
""" + helper + r"""
assert.deepEqual(results.map(r=>r.id),["b","a"]);
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    ordered = sorted(["Open Culture", "Sintel subtitles", "Sintel film"],
                     key=lambda title: find_query.title_order("Sintel film", title))
    assert ordered == ["Sintel film", "Sintel subtitles", "Open Culture"]
