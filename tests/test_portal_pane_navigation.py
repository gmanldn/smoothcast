"""Pane navigation contract (#3983, Refs #3254 #3963).

The owner reported twice that the panes keep scrolling and show other panes. The
root cause of the second report: the Settings sub-navigation re-wrote
``hidden`` on its own links from a MutationObserver watching ``hidden``; writing
``hidden=true`` over ``hidden`` is still a mutation record, so the observer
re-fired forever, froze the page before DOMContentLoaded and left the pane
state stale. These checks need no browser (the real-browser journey lives in
``test_major_browser_journeys_panes.py``).
"""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest

import portal
import portal_page_css
from test_portal_pane_contract import PANES, _tree

NAV_ONLY = ("nav", "errorDash")


def _hidden_by_css(blade):
    """Panes a ``data-room-blade`` value (None = unset) hides, computed from the shipped rules."""
    hidden = set()
    for selector in re.findall(r"([^{}]+)\{display:none!important\}", portal_page_css.CSS):
        for part in (p.strip() for p in selector.split(",")):
            m = re.fullmatch(r'#dashboard(\[data-room-blade="(\w+)"\]|:not\(\[data-room-blade\]\))'
                             r">:not\(nav\):not\(#errorDash\):not\(#(\w+)\)", part)
            if not m:
                continue
            active = m.group(2)
            if (active is None and blade is None) or (active is not None and active == blade):
                hidden |= {p for p in PANES if p != m.group(3)}
                hidden -= {m.group(3)}
    return hidden


@pytest.mark.parametrize("blade", PANES)
def test_each_blade_shows_only_its_pane(blade):
    hidden = _hidden_by_css(blade)
    assert blade not in hidden
    assert hidden == set(PANES) - {blade}


def test_no_blade_shows_home_only():
    assert _hidden_by_css(None) == set(PANES) - {"homePanel"}


def test_no_later_rule_unhides_a_pane():
    css = portal_page_css.CSS
    for pane in PANES:
        for m in re.finditer(r"([^{}]*#" + pane + r"\b[^{}]*)\{([^{}]*)\}", css):
            body = m.group(2)
            assert not re.search(r"(^|;)display:(?!none)[^;]*!important", body), m.group(0)[:160]


def _anchor_targets():
    page = portal._page().decode("utf-8")
    targets = set(re.findall(r'href="#([\w-]+)"', page))
    targets |= {t for v in re.findall(r'data-settings-jump="([^"]+)"', page) for t in v.split()}
    select = re.search(r'<select id="settingsGroupSelect"[^>]*>(.*?)</select>', page, re.S).group(1)
    targets |= set(re.findall(r'<option value="([\w-]+)"', select))
    return targets


def test_every_generated_anchor_resolves_to_a_pane_or_to_chrome_outside_the_dashboard():
    tree = _tree()
    for target in sorted(_anchor_targets()):
        assert target in tree.ancestors, f"#{target} points at nothing"
        owners = [p for p in tree.ancestors[target] if p in PANES] or ([target] if target in PANES else [])
        if "dashboard" in tree.ancestors[target] or target == "dashboard":
            assert len(owners) == 1, f"#{target} is inside #dashboard but owned by {owners}: it would leave every pane hidden"


def test_settings_jump_targets_all_live_in_the_settings_pane():
    import settings_catalog
    tree = _tree()
    for _label, ids in settings_catalog.SETTINGS_JUMP_GROUPS:
        for ident in ids:
            assert "advancedPanel" in tree.ancestors[ident] or ident == "advancedPanel", ident


def _settings_iife(js: str | None = None) -> str:
    js = js or portal._HTML
    start = js.index("// Settings sub-navigation")
    # Only the sub-navigation IIFE: later page scripts need their own globals.
    return js[start:js.index("\n})();\n", start) + len("\n})();\n")]


def test_settings_subnav_never_rewrites_hidden_unchanged():
    """Every write of hidden/value inside the sub-nav show() is guarded by a change test."""
    body = _settings_iife()
    assert not re.search(r"link\.hidden=!groupVisible", body)
    assert not re.search(r"option\.hidden=!groupVisible", body)
    assert not re.search(r"pick\.value=links", body)


def test_settings_subnav_settles_instead_of_looping_on_its_own_mutations(source: str | None = None):
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the observer settle check")
    harness = r"""
let observer=null,queued=0,runs=0;
class MutationObserver{constructor(cb){this.cb=cb;observer=this}observe(){}}
const note=()=>{queued++};
function el(id,tag="div"){
  const e={id,tag,dataset:{},children:[],_attrs:{},classList:{toggle(){},contains(){return false}},
    closest(){return e},addEventListener(){},querySelectorAll(){return []},
    setAttribute(){},removeAttribute(){},
    set hidden(v){if(v){this._attrs.hidden="";note()}else if("hidden" in this._attrs){delete this._attrs.hidden;note()}},
    get hidden(){return "hidden" in this._attrs}};
  return e;
}
const panel=el("advancedPanel"),box=el("settingsFilter");box.value="";
const status=el("settingsFilterStatus"),pick=el("settingsGroupSelect");pick.value="";
const mk=(id,vis)=>{const e=el(id);e.dataset.settingsGroup="";e.vis=vis;return e};
const links=[0,1,2].map(i=>{const a=el("l"+i,"a");a.dataset.settingsJump="t"+i;return a});
const targets=links.map((_l,i)=>{const t=el("t"+i);if(i>0)t._attrs.hidden="";return t});
pick.options=links.map(()=>el("o"));
const nav=el("settingsJump");nav.querySelectorAll=()=>links;
panel.querySelectorAll=sel=>sel==="[data-settings-group]"?targets:[];
panel.contains=()=>true;
const byId={settingsJump:nav,settingsFilter:box,settingsFilterStatus:status,advancedPanel:panel,settingsGroupSelect:pick,
  t0:targets[0],t1:targets[1],t2:targets[2]};
const $=id=>byId[id]||null;
const location={hash:""},window={addEventListener(){}};
"""
    run = r"""
// Re-run the observer callback the way the browser would: once per batch of mutation records.
let guard=0;
while(queued>0&&guard<20){queued=0;observer.cb();guard++}
if(queued>0||guard>=20)throw Error("settings sub-nav keeps mutating hidden (observer loop), batches="+guard);
"""
    subprocess.run(["node", "-"], input=harness + _settings_iife(source) + run, text=True, check=True, timeout=30)


def test_hash_navigation_scrolls_once_per_hash_not_per_render():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the scroll guard check")
    html = portal._HTML
    router = html[html.index("  let lastNavigatedHash=null;"):
                  html.index('  window.addEventListener("hashchange",()=>syncRoomBlade(true));')]
    harness = r"""
const location={hash:""},document={activeElement:null};
const window={scrolls:0,scrollTo(){this.scrolls++}};
const make=id=>({id,attrs:{},sil:0,hidden:false,parentElement:null,closest(){return this},contains(x){return x===this},
  getClientRects(){return [1]},scrollIntoView(){this.sil++},focus(){},
  setAttribute(k,v){this.attrs[k]=v},removeAttribute(k){delete this.attrs[k]},getAttribute(k){return this.attrs[k]??null}});
const dash=make("dashboard");
const panes=["homePanel","queuePanel","findPanel","mediaPanel","audioPanel","videoPanel","peoplePanel","meshPanel","advancedPanel"].map(id=>{const p=make(id);p.parentElement=dash;return p});
const inner=make("uploadCard");inner.parentElement=panes[1];inner.closest=()=>panes[1];
const all=Object.fromEntries([...panes,inner].map(e=>[e.id,e]));
dash.contains=x=>!!x&&x!==dash;dash.querySelectorAll=()=>[];
const $=id=>all[id]||null;
const check=(ok,msg)=>{if(!ok)throw Error(msg)};
"""
    checks = r"""
// Passive boot restoration must select the route without focusing a heading.
const heading=make("meshTitle");
heading.focuses=0;heading.focus=()=>{heading.focuses++};
all.meshTitle=heading;
location.hash="#meshPanel";
window.scBootRoute();
check(dash.getAttribute("data-room-blade")==="meshPanel","boot restores Mesh");
check(heading.focuses===0,"boot must not focus Mesh title");
syncRoomBlade(true);
check(heading.focuses===0,"a repeated route sync must not steal focus");
location.hash="#uploadCard";
for(let i=0;i<6;i++)syncRoomBlade(true);          // polls / re-renders / boot route re-run it
check(inner.sil===1,"scrolled "+inner.sil+" times for one hash");
check(dash.getAttribute("data-room-blade")==="queuePanel","blade follows the hash");
location.hash="#findPanel";
for(let i=0;i<6;i++)syncRoomBlade(true);
check(window.scrolls===2,"boot and explicit pane hashes each scroll once, got "+window.scrolls);
location.hash="#videoPanel";syncRoomBlade(true);
check(dash.getAttribute("data-room-blade")==="videoPanel","Video is a real routed blade");
location.hash="#nonsense";syncRoomBlade(true);
check(!dash.getAttribute("data-room-blade"),"an unknown hash falls back to Home, never to all panes");
"""
    subprocess.run(["node", "-"], input=harness + router + checks, text=True, check=True, timeout=30)
