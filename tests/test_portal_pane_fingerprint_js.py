"""Pane-fingerprint admission script is its own module and still served unchanged (#8237)."""
import shutil
import subprocess

import pytest

import portal_page_js
import portal_pane_fingerprint_js as module

HARNESS = r"""
const assert = require("node:assert/strict");
const CLIENT_SCHEMA=1,PAGE_PANES={"*":"c1",audioPanel:"a1"};
let blade="";
const document={getElementById:()=>({getAttribute:()=>blade||null})};
%s
const same={client_schema:1,pane_builds:{"*":"c1",audioPanel:"a1"}};
assert.equal(paneUnchanged(same),true);
blade="audioPanel";
assert.equal(paneUnchanged(same),true);
assert.equal(paneUnchanged({...same,pane_builds:{"*":"c1",audioPanel:"a2"}}),false);
assert.equal(paneUnchanged({...same,pane_builds:{"*":"c2",audioPanel:"a1"}}),false);
assert.equal(paneUnchanged({...same,client_schema:2}),false);
assert.equal(paneUnchanged({client_schema:1}),false);
assert.equal(paneUnchanged(null),false);
assert.equal(aheadUnchanged({candidate_panes:{schema:1,panes:same.pane_builds}}),true);
assert.equal(aheadUnchanged({candidate_panes:{schema:1,panes:{"*":"x"}}}),false);
assert.equal(aheadUnchanged({}),false);
"""


def test_module_text_is_embedded_once_in_served_script():
    assert portal_page_js.JS.count(module.SCRIPT) == 1
    assert "@@PANE_FINGERPRINT_JS@@" not in portal_page_js.JS


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_fingerprint_decisions_fail_closed():
    harness = HARNESS % module.SCRIPT
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_negative_control_broken_fingerprint_fails():
    broken = module.SCRIPT.replace('next["*"]!==now["*"]', "false")
    result = subprocess.run(["node", "-e", HARNESS % broken], capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
