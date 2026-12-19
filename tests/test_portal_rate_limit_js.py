"""429 helper script is its own module and still served unchanged (#8237)."""
import shutil
import subprocess

import pytest

import portal_page_js
import portal_rate_limit_js as module

HARNESS = r"""
const assert = require("node:assert/strict");
%s
const r=(v)=>({headers:{get:()=>v}});
assert.equal(retryAfterSeconds(r("5")),5);
assert.equal(retryAfterSeconds(r("2.2")),3);
assert.equal(retryAfterSeconds(r("0")),1);
assert.equal(retryAfterSeconds(r(null)),1);
assert.equal(retryAfterSeconds(r("junk")),1);
assert.equal(retryAfterSeconds(r("9999")),60);
assert.equal(waitCopy(7),"Try again in 7 s.");
"""


def test_module_text_is_embedded_once_in_served_script():
    assert portal_page_js.JS.count(module.SCRIPT) == 1
    assert "@@RATE_LIMIT_JS@@" not in portal_page_js.JS


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_retry_after_clamping():
    result = subprocess.run(["node", "-e", HARNESS % module.SCRIPT], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_negative_control_broken_cap_fails():
    broken = module.SCRIPT.replace("Math.min(60,", "Math.min(600000,")
    result = subprocess.run(["node", "-e", HARNESS % broken], capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
