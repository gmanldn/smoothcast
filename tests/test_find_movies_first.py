"""#8957 Find: which film matches lead the results, and when the catalogue may move.

Runs the production page functions under node; the layout itself is covered by
``test_find_movies_first_browser.py``.
"""
import shutil
import subprocess

import pytest

from portal_page_js import JS

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")

SCENARIO = r"""
const film=(title,rank,extra={})=>({kind:"film",title,match_rank:rank,...extra});
assert.ok(filmTitleHit(film("Alien",2),"alien"));
assert.ok(filmTitleHit(film("The Godfather",1),"godfather"));
assert.ok(filmTitleHit(film("The Godfather",0),"godfahter"));
assert.ok(filmTitleHit(film("Interstellar",0),"intersteller"));
assert.ok(!filmTitleHit(film("Alien Nation",1),"alien"));
assert.ok(!filmTitleHit(film("Alien",0),"ridley scott"));
assert.ok(!filmTitleHit(film("Up",0),"us"));
assert.ok(!filmTitleHit(film("Alien",0,{matched_person:"Alien"}),"alien"));
assert.ok(!filmTitleHit({kind:"music",title:"Alien",match_rank:2},"alien"));

const mixed=[{kind:"show",title:"Strike"},{kind:"book",title:"The Running Grave"}];
assert.ok(compactCrossMedia(mixed));
assert.ok(!compactCrossMedia(mixed.slice(0,1)));
assert.ok(!compactCrossMedia([...mixed,...Array(3).fill(mixed[1])]));
assert.ok(!compactCrossMedia([{kind:"show",title:"Strike"},{kind:"book",title:" "} ]));

const run=({videos=0,hover=false,focus=false,resting=false,title="Alien",records=null}={})=>{
  panel={matches:()=>resting};
  const home={moved:0,matches:()=>hover,before(node){node.nextSibling=this;this.moved++}};
  nodes.youtubeResultsPanel=home;
  nodes.youtubeResults={children:Array(videos),contains:()=>focus};
  workBox={nextSibling:null};worksHeld=false;
  placeWorks(records||[film(title,0)]);
  return home;
};
assert.equal(run().moved,1);
assert.equal(run({title:"Something else"}).moved,0);
assert.equal(run({videos:10}).moved,1);
assert.equal(run({hover:true}).moved,1);
assert.equal(run({videos:10,focus:true}).moved,0);
const held=run({videos:10,hover:true});
assert.equal(held.moved,0);
held.matches=()=>false;
placeWorks([film("Alien",2)]);
assert.equal(held.moved,0,"one decision per query");
// Painted with no title hit, then the film arrives while they point at the catalogue.
const painted=run({title:"Something else"});
panel.matches=()=>true;
placeWorks([film("Alien",2)]);
assert.equal(painted.moved,0);
assert.equal(run({resting:true}).moved,0);
assert.equal(run({records:mixed,videos:10}).moved,1);
assert.equal(run({records:mixed,videos:10,hover:true}).moved,0);
assert.equal(run({records:mixed,videos:10,focus:true}).moved,0);
"""


def test_title_matches_lead_without_moving_rows_in_use():
    start = JS.index("  // The recognised film the person typed goes above")
    end = JS.index("  // Metadata works are independent of acquisition rows.", start)
    harness = ('const assert=require("node:assert/strict");const nodes={};const $=id=>nodes[id];\n'
               'const input={value:"alien"},document={activeElement:null};let workBox=null,worksHeld=false,panel=null;\n')
    done = subprocess.run(["node", "-"], input=harness + JS[start:end] + SCENARIO,
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
