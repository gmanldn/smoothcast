"""Build-identity script is its own module and still served unchanged (#8237)."""
import shutil
import subprocess

import pytest

import portal_page_js
import portal_page_build_js as module

HARNESS = r"""
const assert = require("node:assert/strict");
const CLIENT_SCHEMA=1,PAGE_BUILD="2.1.3-aaaaaaaaaaaa";
let calls=[],unchanged=false;
const paneUnchanged=()=>unchanged,rollSilently=()=>calls.push("roll"),showUpdateNotice=()=>calls.push("notice");
%s
const b=(build,s=1)=>({build,client_schema:s});
assert.equal(samePageBuild(b(PAGE_BUILD)),true);
assert.equal(samePageBuild(b("2.1.4-aaaaaaaaaaaa")),true);
assert.equal(samePageBuild(b("2.1.3-bbbbbbbbbbbb")),false);
assert.equal(samePageBuild(b(PAGE_BUILD,2)),false);
assert.equal(samePageBuild(b("")),false);
assert.equal(samePageBuild(null),false);
assert.equal(reloadForChangedBuild({}),false);
assert.equal(reloadForChangedBuild(b(PAGE_BUILD)),false);
assert.equal(reloadForChangedBuild(b("2.1.4-aaaaaaaaaaaa")),false);
assert.equal(lastCompatiblePageBuild,"2.1.4-aaaaaaaaaaaa");
assert.equal(PAGE_BUILD,"2.1.3-aaaaaaaaaaaa");
assert.deepEqual(calls,[]);
assert.equal(reloadForChangedBuild(b("2.1.3-bbbbbbbbbbbb")),true);
unchanged=true;
assert.equal(reloadForChangedBuild(b("2.1.3-bbbbbbbbbbbb")),true);
assert.deepEqual(calls,["notice","roll"]);
"""


def test_module_text_is_embedded_once_in_served_script():
    assert portal_page_js.JS.count(module.SCRIPT) == 1
    assert "@@PAGE_BUILD_JS@@" not in portal_page_js.JS


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_build_decisions():
    result = subprocess.run(["node", "-e", HARNESS % module.SCRIPT], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_negative_control_broken_build_check_fails():
    broken = module.SCRIPT.replace("current[1]===next[1]", "true")
    result = subprocess.run(["node", "-e", HARNESS % broken], capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
