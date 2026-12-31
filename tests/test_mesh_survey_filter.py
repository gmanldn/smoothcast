"""Exercise Mesh filtering with the real survey script and synthetic room snapshots."""
import shutil
import subprocess

import pytest

import portal_mesh_panel
import portal_survey_panel


def test_survey_filter_tracks_refresh_and_room_changes_without_requests():
    if not shutil.which("node"):
        pytest.skip("Node unavailable")
    markup = portal_mesh_panel.panel_html()
    for control in ("meshSurveyFilter", "meshSurveyClear"):
        assert markup.count(f'id="{control}"') == 1
    script = portal_survey_panel.panel_html().split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
class Element {
  constructor(){this.dataset={};this.events={};this.children=[];this.offsetParent={};this.value=""}
  append(...items){this.children.push(...items)}
  replaceChildren(...items){this.children=items}
  setAttribute(){}
  closest(){return null}
  addEventListener(key,fn){this.events[key]=fn}
  focus(){}
}
const elements=new Map();
const get=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id)};
const document={getElementById:get,createElement:()=>new Element(),addEventListener(){}};
const window=new Element();
let map,requests=0,poll,csrf="first";
window.scMapSurvey=doc=>{map=doc};
class MutationObserver{observe(){}}
const setInterval=fn=>{poll=fn;return 1};
const tv={name:"Lounge TV",age_s:3,presence:"lan"};
const printer={name:"Study printer",what:"Laser",ip:"192.0.2.7",age_s:80,status:"away"};
let snapshot={role:"host",state:"ok",count:2,groups:[
  {id:"cast",label:"Cast",entries:[tv]},
  {id:"other",label:"Other",entries:[printer]}
]};
async function fetch(){requests++;return {ok:true,json:async()=>snapshot}}
"""
    cases = r"""
setImmediate(async()=>{
  const field=get("meshSurveyFilter"),clear=get("meshSurveyClear"),groups=get("meshLanSurveyGroups");
  const search=value=>{field.value=value;field.events.input()};
  const names=()=>map.groups.flatMap(g=>g.entries.map(e=>e.name));
  assert.deepEqual(names(),["Lounge TV","Study printer"]);
  search("  LASER   192.0.2  ");
  assert.deepEqual(names(),["Study printer"]);
  assert.equal(groups.children.length,1);
  assert.match(get("meshLanSurveyState").textContent,/1 of 2/);
  search("Cast lounge");
  assert.deepEqual(names(),["Lounge TV"]);
  search("missing");
  assert.deepEqual(names(),[]);
  assert.match(groups.children[0].textContent,/No matching/);
  assert.equal(requests,1);
  clear.events.click();
  assert.deepEqual(names(),["Lounge TV","Study printer"]);
  search("study");
  await poll();
  assert.deepEqual(names(),["Study printer"]);
  csrf="second";
  map=null;
  search("printer");
  assert.equal(map,null,"a retired snapshot must not repaint the new session");
  await poll();
  assert.equal(field.value,"");
  search("study");
  snapshot={role:"guest",state:"partial",count:1,groups:[snapshot.groups[0]]};
  await poll();
  assert.equal(field.value,"");
  assert.deepEqual(names(),["Lounge TV"]);
  search("printer");
  assert.deepEqual(names(),[]);
  assert.match(get("meshLanSurveyState").textContent,/Partial discovery/);
  window.events["sc-rejoined"]();
  assert.equal(field.value,"");
  assert.equal(map,null);
  assert.equal(groups.children.length,0);
  await new Promise(resolve=>setImmediate(resolve));
  snapshot={role:"guest",state:"unavailable",count:0,groups:[]};
  await poll();
  assert.match(get("meshLanSurveyState").textContent,/Discovery unavailable/);
  assert.deepEqual(names(),[]);
  assert.equal(requests,6);
});
"""
    subprocess.run(["node", "--unhandled-rejections=strict", "-"], input=harness + script + cases,
                   text=True, check=True, timeout=15)
