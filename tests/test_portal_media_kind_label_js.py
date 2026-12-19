"""Media kind label script is its own module and still served unchanged (#8237)."""
import shutil
import subprocess

import pytest

import portal_media_kind_label_js as module
import portal_page_js

HARNESS = r"""
const assert = require("node:assert/strict");
%s
assert.equal(mediaKindLabel("audio"),"Audio");
assert.equal(mediaKindLabel("video"),"Video");
assert.equal(mediaKindLabel("image"),"");
assert.equal(mediaKindLabel(undefined),"");
assert.equal(mediaKindLabel(null),"");
"""


def test_module_text_is_embedded_once_in_served_script():
    assert portal_page_js.JS.count(module.SCRIPT) == 1
    assert "@@MEDIA_KIND_LABEL_JS@@" not in portal_page_js.JS


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_media_kind_labels():
    result = subprocess.run(["node", "-e", HARNESS % module.SCRIPT], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")
def test_negative_control_wrong_label_fails():
    broken = module.SCRIPT.replace('"Audio"', '"Sound"')
    result = subprocess.run(["node", "-e", HARNESS % broken], capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
