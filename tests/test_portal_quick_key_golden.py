"""Golden test: the browser's pure-JS content key equals fingerprint.quick_hash (#1244, #366)."""
from __future__ import annotations

import json
from pathlib import Path
import random
import shutil
import subprocess

import pytest

import fingerprint

SRC = Path(__file__).resolve().parents[1] / "src"
SOURCE = (SRC / "portal_page_js.py").read_text("utf-8")
MIB = 1024 * 1024
BLOCK = random.Random(1244).randbytes(65521)


def _js() -> str:
    start = SOURCE.index("function scSha256(){")
    return SOURCE[start:SOURCE.index("const UPLOAD_FINGERPRINT_BYTES=", start)]


def _case(tmp_path, name, size, sparse):
    path = tmp_path / name
    windows = [(0, min(size, 4 * MIB))] if size <= 12 * MIB else [
        (0, 4 * MIB), ((size - 4 * MIB) // 2, (size - 4 * MIB) // 2 + 4 * MIB), (size - 4 * MIB, size)]
    with open(path, "wb") as handle:
        handle.truncate(size)
        for start, end in ([(0, size)] if not sparse else windows):
            handle.seek(start)
            remaining, at = end - start, start
            while remaining:
                n = min(remaining, 1 << 20)
                offset = at % len(BLOCK)
                chunk = b"".join([BLOCK[offset:] + BLOCK * (n // len(BLOCK) + 1)])[:n]
                handle.write(chunk)
                at += n
                remaining -= n
    return {"name": name, "size": size, "sparse": sparse, "windows": windows,
            "key": fingerprint.quick_hash(path)}


def test_page_hash_is_bit_for_bit_the_host_content_key(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("Node.js unavailable")
    cases = [_case(tmp_path, "empty", 0, False), _case(tmp_path, "one", 1, False),
             _case(tmp_path, "small", 1000, False), _case(tmp_path, "block", 65 * 1000 + 55, False),
             _case(tmp_path, "twelve", 12 * MIB, False), _case(tmp_path, "twelve_plus", 12 * MIB + 1, False),
             _case(tmp_path, "odd", 12 * MIB + 4097, False), _case(tmp_path, "sparse", 3 * 1024 * MIB + 123, True)]
    harness = r"""
const BLOCK=Buffer.from(%s,"base64"),CASES=%s;
function makeFile(c){
  const inWindow=i=>!c.sparse||c.windows.some(w=>i>=w[0]&&i<w[1]);
  return{size:c.size,slice(a,b){return{arrayBuffer:async()=>{
    const out=new Uint8Array(Math.max(0,b-a));
    for(let j=0;j<out.length;j++){const i=a+j;out[j]=inWindow(i)?BLOCK[i%%BLOCK.length]:0}
    return out.buffer}}}};
}
(async()=>{
  for(const c of CASES){
    const f=makeFile(c);
    let calls=0,key=await scQuickKey(f,{onProgress:()=>calls++});
    if(key!==c.key)throw Error(c.name+": "+key+" != "+c.key);
    // The worker body is the same code: run it against a fake self.
    const msgs=[],self={postMessage:m=>msgs.push(m)};
    new Function("self",SC_QH_WORKER_SOURCE)(self);
    await self.onmessage({data:{file:f}});
    if(!msgs.length||msgs[msgs.length-1].key!==c.key)throw Error(c.name+": worker "+JSON.stringify(msgs.slice(-1)));
  }
  // A short read (file changed underneath) is a null key, never a wrong one.
  const bad={size:100,slice(){return{arrayBuffer:async()=>new ArrayBuffer(10)}}};
  if(await scQuickKey(bad)!==null)throw Error("short read must give null");
  console.log("ok "+CASES.length);
})().catch(e=>{console.error(e);process.exitCode=1});
""" % (json.dumps(__import__("base64").b64encode(BLOCK).decode()), json.dumps(cases))
    result = subprocess.run(["node", "-e", _js() + harness], capture_output=True, text=True,
                            timeout=80, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"ok {len(cases)}"


def test_hash_runs_in_a_blob_worker_with_safe_fallback_and_csp_allows_it():
    js = _js()
    assert "new Worker(url)" in js and "type:\"text/javascript\"" in js
    assert "worker.onerror" in js and "inline()" in js
    assert "setTimeout(r,0)" in js                       # fallback yields between 1 MiB steps
    assert "worker-src 'self' blob:" in (SRC / "portal.py").read_text("utf-8")
