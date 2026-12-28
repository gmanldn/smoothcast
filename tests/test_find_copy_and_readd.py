"""#8950: Copy magnet works over plain http, and a finished add is offered again."""
import json
import re
import shutil
import subprocess

import pytest

import portal_page_js

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is required")


def _block(start, end):
    found = re.search(re.escape(start) + r".*?" + re.escape(end), portal_page_js.JS, re.S)
    assert found, start
    return found.group(0)


def _node(script):
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.parametrize("clipboard,exec_ok,copied,fallback", [
    ("works", False, True, False),
    ("missing", True, True, True),
    ("rejects", True, True, True),
    ("missing", False, False, True),
])
def test_copy_field_falls_back_when_clipboard_is_unavailable(clipboard, exec_ok, copied, fallback):
    api = {"works": "{writeText:async()=>{}}", "missing": "undefined",
           "rejects": "{writeText:async()=>{throw Error('no')}}"}[clipboard]
    out = _node(f"""
Object.defineProperty(globalThis,"navigator",{{value:{{clipboard:{api}}}}});
let selected=false;
globalThis.document={{execCommand:()=>{str(exec_ok).lower()}}};
{_block("async function copyField", "return false}" + chr(10) + "}")}
const field={{value:"magnet:x",hidden:true,focus(){{}},select(){{selected=true}}}};
copyField(field).then(ok=>console.log(JSON.stringify({{ok,selected}})));
""")
    assert out == {"ok": copied, "selected": fallback}


@pytest.mark.parametrize("target,reset", [("#findPanel", True), ("#queuePanel", False)])
def test_returning_to_find_offers_a_finished_add_again(target, reset):
    out = _node(f"""
const button={{textContent:"Added",disabled:true,dataset:{{added:"Add to Up Next"}}}};
let handler;
globalThis.addEventListener=(_,fn)=>{{handler=fn}};
globalThis.location={{hash:"{target}"}};
globalThis.document={{querySelectorAll:()=>button.dataset.added?[button]:[]}};
{_block('addEventListener("hashchange",()=>{' + chr(10) + '  if(location.hash!=="#findPanel")', "});")}
handler();
console.log(JSON.stringify(button));
""")
    assert out["disabled"] is not reset
    assert out["textContent"] == ("Add to Up Next" if reset else "Added")
