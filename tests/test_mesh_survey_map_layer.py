"""Run the actual survey SVG layer against synthetic role-filtered snapshots."""
import shutil
import subprocess

import pytest

import portal_network_panel


def test_map_includes_survey_only_devices_without_inventing_links():
    if not shutil.which("node"):
        pytest.skip("Node is unavailable")
    script = portal_network_panel.panel_html()
    layer = script[script.index("  let surveyRows="):script.index("  function drawMap(m)")]
    harness = r"""
const assert=require("node:assert/strict"),window={};
const svg=(tag,attrs,text)=>({tag,attrs,text,children:[],
  append(...nodes){this.children.push(...nodes)},
  remove(){map.children=map.children.filter(n=>n!==this)}
});
const map=svg("svg",{});
map.style={};
map.setAttribute=(key,value)=>map.attrs[key]=value;
const short=(name,max)=>name.slice(0,max);
"""
    checks = r"""
const other={id:"other",entries:[{name:"<printer>",status:"away",ip:"private"}]};
const mesh={id:"smoothcast",entries:[{name:"Laptop",presence:"mesh"}]};
const doc={role:"host",groups:[mesh,other]};
window.scMapSurvey(doc);
assert.equal(surveyRows.length,2);
assert.equal(map.children.length,1);
assert.equal(map.attrs.viewBox,"0 0 720 462");
assert.equal(surveyRows[1].away,true);
assert.equal(surveyRows[0].kind,"Mesh · seen");
assert.equal(surveyLayer.children[2].children[0].text,"<printer> · LAN · last seen");
assert.ok(!JSON.stringify(map).includes("private"));
assert.ok(!JSON.stringify(map).includes('"tag":"line"'));
const before=surveyLayer;
window.scMapSurvey(doc);
assert.equal(surveyLayer,before);
window.scMapSurvey({...doc,role:"guest"});
assert.equal(map.children.length,1);
assert.equal(surveyRows.length,1);
assert.ok(!JSON.stringify(map).includes("<printer>"));
window.scMapSurvey({role:"host",state:"unavailable",groups:[mesh]});
assert.ok(surveyRows[0].away);
window.scMapSurvey({role:"host",groups:[{id:"other",entries:Array.from({length:96},(_,i)=>({name:String(i)}))}]});
assert.equal(surveyLayer.children.length,97);
window.scMapSurvey(null);
assert.equal(map.children.length,0);
assert.equal(map.attrs.viewBox,"0 0 720 400");
"""
    subprocess.run(["node", "-"], input=harness + layer + checks, text=True, check=True, timeout=15)
