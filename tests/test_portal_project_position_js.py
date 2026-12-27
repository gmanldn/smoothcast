"""Playhead projection script is its own module and still served unchanged (#8237)."""
import shutil
import subprocess

import pytest

import portal_page_js
import portal_project_position_js as module

HARNESS = r"""
const assert = require("node:assert/strict");
%s
const P=(o)=>Object.assign({position:10,duration:100,state:"PLAYING"},o);
assert.equal(projectPosition(P({}),2000,1000),13);
assert.equal(projectPosition(P({state:"PAUSED"}),2000,1000),10);
assert.equal(projectPosition(P({rate:2}),1000,0),12);
assert.equal(projectPosition(P({rate:0.5}),1000,0),10.5);
assert.equal(projectPosition(P({rate:99}),1000,0),11);
assert.equal(projectPosition(P({}),1e9,0),100);
assert.equal(projectPosition(P({duration:0}),1e9,0),10+21600);
assert.equal(projectPosition(P({position:-1}),0,0),0);
assert.equal(projectPosition(P({position:"x"}),0,0),0);
assert.equal(projectPosition(P({state:"PAUSED",position:500}),0,0),100);
"""


def test_module_text_is_embedded_once_in_served_script():
    assert portal_page_js.JS.count(module.SCRIPT) == 1
    assert "@@PROJECT_POSITION_JS@@" not in portal_page_js.JS


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_projection_clamps():
    result = subprocess.run(["node", "-e", HARNESS % module.SCRIPT], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_negative_control_broken_lead_cap_fails():
    broken = module.SCRIPT.replace("21600000", "21600000000")
    result = subprocess.run(["node", "-e", HARNESS % broken], capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
