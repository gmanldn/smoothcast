"""Clock formatter script is its own module and still served unchanged (#8237)."""
import shutil
import subprocess

import pytest

import portal_clock_js as module
import portal_page_js

HARNESS = r"""
const assert = require("node:assert/strict");
%s
assert.equal(clock(null),"--:--");
assert.equal(clock(undefined),"--:--");
assert.equal(clock(NaN),"--:--");
assert.equal(clock(Infinity),"--:--");
assert.equal(clock(-5),"0:00");
assert.equal(clock(0),"0:00");
assert.equal(clock(59.9),"0:59");
assert.equal(clock(61),"1:01");
assert.equal(clock(3599),"59:59");
assert.equal(clock(3600),"1:00:00");
assert.equal(clock(3725),"1:02:05");
"""


def test_module_text_is_embedded_once_in_served_script():
    assert portal_page_js.JS.count(module.SCRIPT) == 1
    assert "@@CLOCK_JS@@" not in portal_page_js.JS


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_clock_formats():
    result = subprocess.run(["node", "-e", HARNESS % module.SCRIPT], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_negative_control_broken_padding_fails():
    broken = module.SCRIPT.replace('padStart(2,"0")', 'padStart(1,"0")')
    result = subprocess.run(["node", "-e", HARNESS % broken], capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
