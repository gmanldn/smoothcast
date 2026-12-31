"""Page-wide styles read plain attributes on <html>, never ``:has()`` (#10333).

A ``:has()`` rule on ``html``, ``body``, ``:root`` or ``main`` made Chromium restyle nearly
the whole page whenever a room update changed one label, most noticeably during a drag.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

import portal
import portal_page_facts_js as facts
import portal_page_js

PAGE_WIDE_HAS = re.compile(
    r"(?<![\w#.\-])(?::root|html|body|main)(?![\w\-])"          # the page-wide element
    r"(?:\[[^\]]*\]|[.#][\w\-]+|::?(?!has\()[\w\-]+(?:\([^{}()]*\))?)*"  # its other conditions
    r"(?::has\(|:(?:not|is|where)\([^{}()]*:has\()")


def test_no_page_wide_rule_uses_has():
    assert PAGE_WIDE_HAS.findall(portal._page_template()) == []


@pytest.mark.parametrize("rule", [
    ":root:has(#appBar){--bar-h:92px}",
    "body:has(#dashboard[hidden]) #barTransfers{display:none}",
    "@media(min-width:1100px){main:has(#dashboard){width:100%}}",
    "a,html.sc-boot:has(#x) .y{color:red}",
    ":root[data-sc-room]:has(#x){color:red}",
    ":root:not(:has(#x)){color:red}",
])
def test_the_check_finds_a_page_wide_rule(rule):
    assert PAGE_WIDE_HAS.search(rule)


@pytest.mark.parametrize("rule", [
    "#appBar:has(#updateBtn:not([hidden])){row-gap:4px}",
    ":root[data-sc-room] main{width:100%}",
    ".main:has(b){color:red}",
    "main .card:has(b){color:red}",
    ":root:not([data-sc-room]) .card:has(b){color:red}",
])
def test_the_check_leaves_small_rules_alone(rule):
    assert not PAGE_WIDE_HAS.search(rule)


def test_every_state_a_style_reads_is_one_the_page_sets():
    page = portal._page_template()
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", page, re.S))
    read = set(re.findall(r":root(?:\[data-sc-[^\]]+\]|:not\(\[data-sc-[^\]]+\]\)|:not\(#_\))+", css))
    names = {name for rule in read for name in re.findall(r"data-sc-[a-z-]+", rule)} - {"data-sc-reduce-motion"}
    assert names == {"data-sc-room", "data-sc-pane", "data-sc-rail", "data-sc-chips", "data-sc-now", "data-sc-float"}
    for name in names:
        assert f'"{name}"' in facts.SCRIPT, name


def test_the_script_is_in_the_page_once_and_before_the_code_that_opens_a_pane():
    page = portal_page_js.JS
    assert page.count(facts.SCRIPT) == 1 and "@@PAGE_FACTS_JS@@" not in page
    assert page.index(facts.SCRIPT) < page.index("routeWatch=new MutationObserver")


HARNESS = r"""
const node=(attrs={})=>({attrs:{...attrs},
  get hidden(){return "hidden" in this.attrs},set hidden(v){this.toggleAttribute("hidden",v)},
  hasAttribute(n){return n in this.attrs},getAttribute(n){return this.attrs[n]??null},
  setAttribute(n,v){this.attrs[n]=String(v);writes.push(n)},
  removeAttribute(n){if(n in this.attrs){delete this.attrs[n];writes.push(n)}},
  toggleAttribute(n,on){if(on===(n in this.attrs))return;if(on)this.attrs[n]="";else delete this.attrs[n];writes.push(n)}});
let writes=[],watchers=[];
const root=node(),nodes={dashboard:node({hidden:""})};
for(const id of ["updateBtn","barTransfers","barNow","floatBar"])nodes[id]=node({hidden:""});
const document={documentElement:root,getElementById:id=>nodes[id]||null},window={};
class MutationObserver{constructor(f){this.f=f}observe(n){watchers.push([n,this.f])}}
const seen=()=>({...root.attrs}),out=[];
SCRIPT
const step=f=>{f();writes=[];for(const [n,g] of watchers)g();out.push({attrs:seen(),writes:[...writes]})};
step(()=>{});
step(()=>{nodes.dashboard.hidden=false;nodes.dashboard.setAttribute("data-room-blade","queuePanel")});
step(()=>{nodes.updateBtn.hidden=false;nodes.barNow.hidden=false;nodes.floatBar.hidden=false});
step(()=>{nodes.updateBtn.hidden=true;nodes.barTransfers.hidden=false});
step(()=>{});
step(()=>{nodes.dashboard.setAttribute("data-room-rail-collapsed","true")});
step(()=>{nodes.dashboard.removeAttribute("data-room-blade");nodes.dashboard.hidden=true;
  for(const id of ["barTransfers","barNow","floatBar"])nodes[id].hidden=true;
  nodes.dashboard.removeAttribute("data-room-rail-collapsed")});
console.log(JSON.stringify({out,watched:new Set(watchers.map(w=>w[0])).size}));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_attributes_follow_the_page_and_are_written_only_when_they_change():
    done = subprocess.run(["node", "-"], input=HARNESS.replace("SCRIPT", facts.SCRIPT, 1),
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    states = [step["attrs"] for step in result["out"]]
    opened = {"data-sc-pane": "queuePanel", "data-sc-room": ""}
    assert states[0] == {}, "the sign-in page"
    assert states[1] == opened
    assert states[2] == {**opened, "data-sc-chips": "", "data-sc-now": "", "data-sc-float": ""}
    assert states[3] == states[2], "a transfer replaces the update button: still two header rows"
    assert result["out"][4]["writes"] == [], "nothing changed, so nothing may be restyled"
    assert states[5] == {**states[2], "data-sc-rail": ""}
    assert states[6] == {}, "signed out again"
    assert result["watched"] == 5
