"""Static contract for the Media pane markup/script (no browser needed)."""
import re
import shutil
import subprocess

import pytest

import portal_pool_panel as pp


@pytest.fixture(scope="module")
def html():
    return pp.panel_html()


def test_returns_same_non_empty_string(html):
    assert html and pp.panel_html() is html


def test_balanced_top_level_blocks(html):
    for tag in ("style", "script", "section"):
        assert html.count(f"<{tag}") == html.count(f"</{tag}>") == 1


@pytest.mark.parametrize("kind", ["Video", "Music", "Pictures", "Other"])
def test_each_category_has_tab_count_and_glyph(html, kind):
    assert f'id="mediaTab{kind}"' in html
    assert f'id="mediaCount{kind}"' in html
    assert f'id="mediaGlyph{kind}"' in html
    assert f'data-kind="{kind.lower()}"' in html


def test_only_first_tab_selected_and_tabbable(html):
    from html.parser import HTMLParser

    class Tabs(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tabs = []

        def handle_starttag(self, tag, attrs):
            attributes = dict(attrs)
            if tag == "button" and attributes.get("role") == "tab":
                assert len(attributes) == len(attrs), "duplicate tab attributes"
                self.tabs.append(attributes)

    parser = Tabs()
    parser.feed(html.split("</style>", 1)[1].split("<script>", 1)[0])
    assert [tab["id"] for tab in parser.tabs] == [
        "mediaTabVideo", "mediaTabMusic", "mediaTabPictures", "mediaTabOther"]
    for index, (tab, kind) in enumerate(zip(parser.tabs, ("video", "music", "pictures", "other"))):
        assert tab["data-kind"] == kind
        assert tab["type"] == "button" and tab["aria-controls"] == "mediaList"
        assert tab["aria-selected"] == ("true" if index == 0 else "false")
        assert tab.get("tabindex", "0") == ("0" if index == 0 else "-1")
        assert tab.get("title", "").strip()
        assert ("secondary" in tab.get("class", "").split()) == (index != 0)
        assert (tab.get("data-entry-action") == "true") == (index == 0)


def test_no_external_assets(html):
    assert not re.search(r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//""", html)
    assert "@import" not in html
    assert not re.search(r"url\(\s*['\"]?(?:https?:)?//", html)


def test_text_is_never_injected_as_html(html):
    script = html.split("<script>", 1)[1]
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert banned not in script


def test_every_getElementById_target_exists(html):
    script = html.split("<script>", 1)[1]
    ids = set(re.findall(r'\$\("([A-Za-z]+)"\)', script))
    ids |= set(re.findall(r'getElementById\("([A-Za-z]+)"\)', script))
    ids -= {"dashboard", "videoFile"}  # supplied by the host page
    for ident in ids:
        assert f'id="{ident}"' in html, ident


def test_unavailable_rows_say_why_and_nothing_autoplays(html):
    assert "Unavailable · " in html
    assert "never downloads in the background" in html
    assert "/api/pool" in html


def test_empty_states_and_pagination_wired(html):
    for kind in ("video", "music", "pictures", "other"):
        assert f"{kind}:" in html
    assert 'id="mediaMore"' in html and "hidden" in html
    assert "AbortController" in html     # superseded loads are cancelled


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_media_resend_buttons_open_guarded_file_chooser(html):
    import portal
    import portal_page_js

    assert 'id="videoFile"' in portal._HTML
    main = portal_page_js.JS
    helper = main.split("function chooseQueueUpload(){", 1)[1].split(
        '$("homeUpload").addEventListener', 1)[0]
    helper = "function chooseQueueUpload(){" + helper
    start = "  function chooseResendFile(){"
    # Include the actual action handlers and the host's guarded queue entry.
    actions = start + html.split(start, 1)[1].split("  function cell(", 1)[0]
    asks = "  function renderAsks(" + html.split("  function renderAsks(", 1)[1].split(
        "  function renderNodes(", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
let uploading=false,pendingUpload=null,batchFiles=null,quickCastIntent=true;
let clicks=0,updates=0,errors=[],requests=0,ended=0;
function endQuickCastFlow(keep){assert.equal(keep,0);ended++}
const location={hash:"#mediaPanel"};
class Element{
  constructor(){this.children=[];this.dataset={};this.listeners={};this.checked=false}
  setAttribute(){}
  append(...kids){this.children.push(...kids)}
  replaceChildren(...kids){this.children=kids}
  addEventListener(name,fn){this.listeners[name]=fn}
  click(){if(this.listeners.click)this.listeners.click();else clicks++}
  focus(){}
}
const nodes={videoFile:new Element(),uploadQueue:new Element(),mediaAsks:new Element()};
const $=id=>nodes[id];
const el=()=>new Element();
function updateUploadControls(){updates++}
function showError(id,message){errors.push([id,message])}
function act(){requests++}
"""
    checks = r"""
const buttons=[action({source:"shared",state:"gone",mine:true,title:"film"}),
  (renderAsks([{id:"ask",by:"Guest",title:"film"}]),nodes.mediaAsks.children[0].children[1].children[0])];
for(const button of buttons){
  clicks=updates=ended=0;quickCastIntent=true;nodes.uploadQueue.checked=false;location.hash="#mediaPanel";
  button.click();
  assert.equal(clicks,1);assert.equal(updates,1);assert.equal(ended,1);assert.equal(location.hash,"#uploadCard");
  assert.equal(quickCastIntent,false);assert.equal(nodes.uploadQueue.checked,true);
  for(const busy of ["active","pending","batch"]){
    uploading=busy==="active";pendingUpload=busy==="pending"?{id:"held"}:null;batchFiles=busy==="batch"?["held"]:null;
    quickCastIntent=true;nodes.uploadQueue.checked=false;location.hash="#mediaPanel";
    const before=errors.length;
    button.click();
    assert.equal(clicks,1);assert.equal(updates,1);assert.equal(ended,1);assert.equal(errors.length,before+1);
    assert.equal(location.hash,"#uploadCard");assert.equal(quickCastIntent,true);
    assert.equal(nodes.uploadQueue.checked,false);
    uploading=false;pendingUpload=null;batchFiles=null;
  }
}
assert.equal(requests,0);
"""
    subprocess.run(["node", "-"], input=harness + helper + actions + asks + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_a_quick_return_to_the_pane_reuses_the_page_just_loaded(html):
    """#6122: revisiting Media or Mesh within seconds must not request /api/pool again."""
    start = "  async function load(append,cursor,refresh=false){"
    loader = start + html.split(start, 1)[1].split("  function choose(", 1)[0]
    head = html.split("const pages=new Map()", 1)[1].split(";", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
const pages=new Map()""" + head + r""";
let kind="video",query="",request=null,generation=0,csrf="token",loadedMore=false,loadedKey="",loaded=[];
const more={hidden:true,dataset:{}};
let fetches=0,rendered=0,now=1000;
Date.now=()=>now;
globalThis.AbortController=class{constructor(){this.signal={aborted:false}}abort(){this.signal.aborted=true}};
globalThis.fetch=async()=>{fetches++;return{ok:true,json:async()=>({items:[],next:null})}};
const say=()=>{};
function render(){rendered++}
"""
    checks = r"""
(async()=>{
  await load(false);assert.equal(fetches,1);
  now+=1000;await load(false);
  assert.equal(fetches,1,"a return within the window must reuse the page");assert.ok(rendered>=2);
  await load(false,0,true);assert.equal(fetches,2,"the periodic refresh always asks the host");
  now+=10000;await load(false);assert.equal(fetches,3,"a stale page is fetched again");
  kind="music";await load(false);assert.equal(fetches,4,"another tab is its own page");
  pages.clear();now+=1;await load(false);assert.equal(fetches,5,"an upload clears the cache");
})().catch(error=>{console.error(error);process.exit(1)});
"""
    subprocess.run(["node", "-"], input=harness + loader + checks,
                   text=True, check=True, timeout=30)

@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_media_action_roles_follow_actual_renderer_and_tab_selection(html):
    action = "  function action(" + html.split("  function action(", 1)[1].split("  function cell(", 1)[0]
    choose = "  function choose(" + html.split("  function choose(", 1)[1].split("  tabs.forEach(", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
class Element{
  constructor(){this.attrs={};this.dataset={};this.className="";
    this.classList={toggle:(name,on)=>{
      const names=new Set(this.className.split(/\s+/).filter(Boolean));
      if(on)names.add(name);else names.delete(name);
      this.className=[...names].join(" ");
    }};
  }
  setAttribute(k,v){this.attrs[k]=v}
  removeAttribute(k){delete this.attrs[k]}
  addEventListener(){}
  focus(){}
}
const el=(tag,cls)=>Object.assign(new Element(),{className:cls});
const chooseResendFile=()=>{};
const tabs=["video","music","pictures","other"].map(kind=>Object.assign(new Element(),{dataset:{kind},id:kind}));
const list=new Element();let kind="video",picked=false;
const load=()=>{};
"""
    checks = r"""
const cases=[
 [{source:"shared",storage_only:true,state:"not_local",mine:true},true],
 [{source:"shared",storage_only:true,state:"ready",kind:"video"},true],
 [{source:"shared",state:"ready"},true],
 [{source:"shared",state:"gone",mine:true},true],
 [{source:"shared",state:"gone",mine:false,from:"Sam"},true],
 [{source:"library",state:"ready",local:true},true],
 [{source:"library",state:"ready",wanted_by:"Sam",local:false},true],
 [{source:"library",state:"away",from:"Sam"},true],
 [{source:"library",state:"away",wanted_by:"Sam"},false],
 [{source:"shared",state:"receiving"},null],
 [{source:"shared",storage_only:true,state:"ready",kind:"pictures"},null]
];
for(const [item,expected] of cases){
 const b=action({...item,title:"Film",id:"id"});
 if(expected===null){assert.equal(b,null);continue}
 assert.equal(b.attrs["data-entry-action"]==="true",expected);
 assert.equal(b.className.includes("secondary"),!expected);
 assert.ok(b.title);assert.equal(b.type,"button");
}
for(const selected of ["music","other","video"]){
 choose(selected,false);
 for(const tab of tabs){
  const active=tab.dataset.kind===selected;
  assert.equal(tab.attrs["data-entry-action"]==="true",active);
  assert.equal(tab.className.split(/\s+/).includes("secondary"),!active);
  assert.equal(tab.attrs["aria-selected"],String(active));
  assert.equal(tab.tabIndex,active?0:-1);
 }
 assert.equal(list.attrs["aria-labelledby"],selected);
}
"""
    subprocess.run(["node", "-"], input=harness + action + choose + checks,
                   text=True, check=True, timeout=30)


def test_destructive_media_action_retains_semantic_palette_in_both_schemes():
    import design_tokens
    from portal_pool_style import STYLE

    assert 'el("button","tiny secondary media-delete","Delete")' in html_source()
    assert '#mediaPanel .media-action>button.media-delete:not(:disabled){background:var(--card);color:var(--danger);border:1px solid var(--danger)}' in STYLE
    for palette in design_tokens.SCHEMES.values():
        assert design_tokens.contrast_ratio(palette["danger"], palette["card"]) >= 4.5


def html_source():
    from portal_pool_panel import panel_html
    return panel_html()
