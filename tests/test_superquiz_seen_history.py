"""Seen-question history is a bounded recency list, not a completed-round log."""
import shutil
import subprocess

import pytest

from superquiz_page_script_a import PART


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_recent_seen_survives_reopening_and_bounds_unicode_payload():
    script = PART[PART.index("const SEEN_CAP ="):PART.index("// ---- sound:")]
    harness = r"""
const assert = require("node:assert/strict");
let stored = {};
const store = {get:(key,fallback) => stored[key] ?? fallback,
               set:(key,value) => {stored[key]=JSON.parse(JSON.stringify(value));}};
const q = n => ({question:"Q"+n,answer:"A",category:"Science"});
rememberSeen([q(1)]); // shown, not answered
rememberSeen([q(2)]);
assert.deepEqual(recentSeen(store.get("seen",[])), [sigOf(q(1)),sigOf(q(2))]);
rememberSeen([q(1)]);
assert.deepEqual(stored.seen,[sigOf(q(2)),sigOf(q(1))]);
assert.deepEqual(recentSeen([[" Q1 ","A","Science"],null,{},sigOf(q(1))]),[sigOf(q(1))]);
const capped = recentSeen([],Array.from({length:5000},(_,i)=>q(i)));
assert.equal(capped.length,4000);
assert.equal(capped[0],sigOf(q(1000)));
assert.equal(capped.at(-1),sigOf(q(4999)));
const large = recentSeen([],Array.from({length:4000},(_,i)=>({...q(i),question:"😀".repeat(100)+i})));
assert.ok(large.length < 4000 && large.length > 1000);
assert.ok(Buffer.byteLength(JSON.stringify(large),"utf8") <= 640*1024);
assert.deepEqual(recentSeen("corrupt"),[]);
"""
    result = subprocess.run(["node", "-e", script + harness], capture_output=True,
                            text=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
