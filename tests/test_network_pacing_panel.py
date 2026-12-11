"""Exercise the actual network panel's background counter renderer."""
import json
import shutil
import subprocess

import pytest
import portal_network_panel


def test_background_renderer_current_stale_unavailable():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node unavailable; browser renderer not executed")
    html = portal_network_panel.panel_html()
    ids = ("netBackgroundActive", "netBackgroundBytes", "netBackgroundRate",
           "netBackgroundWait", "netBackgroundState")
    for name in ids:
        assert f'id="{name}"' in html
    start = html.index("  function drawBackground(")
    end = html.index("  function drawLink(", start)
    renderer = html[start:end]
    script = """
const assert=require('node:assert/strict');
let net=null,netAt=null,failures=0;
const values={};
const put=(id,value)=>values[id]=String(value);
const rate=bps=>String(bps)+' b/s';
Date.now=()=>20000;
""" + renderer + """
drawBackground();
assert.equal(values.netBackgroundActive,'—');
assert.equal(values.netBackgroundState,'Unavailable');
net={background_transfer:{active_transfers:2,bytes_sent:1048576,
 rate_bytes_s:4194304,pacing_wait_s:1.25}};
netAt=19000;
drawBackground();
assert.equal(values.netBackgroundActive,'2');
assert.equal(values.netBackgroundBytes,'1.00 MiB');
assert.equal(values.netBackgroundRate,'33554432 b/s');
assert.equal(values.netBackgroundWait,'1.25 s');
assert.equal(values.netBackgroundState,'Current sample');
failures=1;
drawBackground();
assert.equal(values.netBackgroundState,'Last known');
net=null;
drawBackground();
assert.equal(values.netBackgroundRate,'—');
assert.equal(values.netBackgroundState,'Unavailable');
"""
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
