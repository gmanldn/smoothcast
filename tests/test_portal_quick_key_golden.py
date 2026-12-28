"""Golden test: the browser's pure-JS content key equals fingerprint.quick_hash (#1244, #366)."""
from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys

import pytest

import fingerprint
import portal_page_js

SOURCE = portal_page_js.JS
MIB = 1024 * 1024
BLOCK = random.Random(1244).randbytes(65521)


def _js() -> str:
    start = SOURCE.index("function scSha256(){")
    return SOURCE[start:SOURCE.index("const SC_PROBE_BUDGET_MS=", start)]


def _mark_sparse(handle) -> bool:
    """Best-effort native sparse allocation, before extending an empty file."""
    if sys.platform != "win32":
        return False  # POSIX truncate already leaves holes on supporting filesystems.
    import ctypes
    from ctypes import wintypes
    import msvcrt

    control = ctypes.WinDLL("kernel32", use_last_error=True).DeviceIoControl
    control.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                        wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    control.restype = wintypes.BOOL
    returned = wintypes.DWORD()
    # FSCTL_SET_SPARSE with no input sets the attribute on the open file.
    # Unsupported volumes keep the original ordinary-file fixture semantics.
    return bool(control(msvcrt.get_osfhandle(handle.fileno()), 0x000900C4,
                        None, 0, None, 0, ctypes.byref(returned), None))


def _case(tmp_path, name, size, sparse):
    path = tmp_path / name
    windows = [(0, min(size, 4 * MIB))] if size <= 12 * MIB else [
        (0, 4 * MIB), ((size - 4 * MIB) // 2, (size - 4 * MIB) // 2 + 4 * MIB), (size - 4 * MIB, size)]
    with open(path, "wb") as handle:
        if sparse:
            _mark_sparse(handle)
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
  return{size:c.size,slice(a,b){return{arrayBuffer:async()=>{
    const out=new Uint8Array(Math.max(0,b-a));
    // Unwritten holes remain zero. Copy each intersecting repeated-block span.
    for(const [lo,hi] of (c.sparse?c.windows:[[a,b]])){
      let i=Math.max(a,lo),end=Math.min(b,hi);
      while(i<end){
        const offset=i%%BLOCK.length,n=Math.min(end-i,BLOCK.length-offset);
        out.set(BLOCK.subarray(offset,offset+n),i-a);i+=n;
      }
    }
    return out.buffer}}}};
}
async function checkSlices(c){
  // Independent original byte oracle, including the block and hole edges.
  const edges=[0,BLOCK.length,c.size,...c.windows.flat()];
  for(const edge of edges){
    const a=Math.max(0,edge-5),b=Math.min(c.size,edge+5);
    if(a>b)continue;
    const actual=new Uint8Array(await makeFile(c).slice(a,b).arrayBuffer());
    for(let j=0;j<actual.length;j++){
      const i=a+j,written=!c.sparse||c.windows.some(w=>i>=w[0]&&i<w[1]);
      if(actual[j]!== (written?BLOCK[i%%BLOCK.length]:0))throw Error("fixture byte "+i);
    }
  }
}
(async()=>{
  for(const c of CASES){
    await checkSlices(c);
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


def test_hash_worker_success_and_error_fallback_release_resources(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("Node.js unavailable")
    path = tmp_path / "worker.bin"
    path.write_bytes(b"abc")
    expected = fingerprint.quick_hash(path)
    harness = r"""
const assert=require("node:assert/strict");
const expected=%s, events=[];
let workerCode="",fail=false,yields=0;
const nativeTimeout=setTimeout;
global.setTimeout=(fn,ms,...args)=>{
  if(ms===0)yields++;
  return nativeTimeout(fn,ms,...args);
};
global.Blob=class {
  constructor(parts,options){assert.equal(options.type,"text/javascript");workerCode=parts.join("");}
};
global.URL={createObjectURL(){events.push("create");return "blob:test"},
  revokeObjectURL(url){assert.equal(url,"blob:test");events.push("revoke")}};
global.Worker=class {
  constructor(url){assert.equal(url,"blob:test");events.push("worker")}
  terminate(){events.push("terminate")}
  postMessage(data){
    if(fail){this.onerror();return}
    const self={postMessage:m=>this.onmessage({data:m})};
    new Function("self",workerCode)(self);
    void self.onmessage({data});
  }
};
const bytes=new Uint8Array([97,98,99]);
const file={size:bytes.length,slice:(a,b)=>({arrayBuffer:async()=>bytes.slice(a,b).buffer})};
(async()=>{
  assert.equal(await scQuickKey(file),expected);
  assert.deepEqual(events,["create","worker","terminate","revoke"]);
  events.length=0;fail=true;
  assert.equal(await scQuickKey(file),expected);
  assert.deepEqual(events,["create","worker","terminate","revoke"]);
  assert.ok(yields>0,"inline fallback must yield");
  console.log("ok");
})().catch(e=>{console.error(e);process.exitCode=1});
""" % json.dumps(expected)
    result = subprocess.run(["node", "-e", _js() + harness], capture_output=True,
                            text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_served_csp_allows_blob_worker_without_external_origins():
    from test_portal import PortalRig

    room = PortalRig()
    try:
        status, _, headers = room.request("GET", "/")
        assert status == 200
        directives = {part.strip().split()[0]: part.strip().split()[1:]
                      for part in headers["Content-Security-Policy"].split(";") if part.strip()}
        assert directives["worker-src"] == ["'self'", "blob:"]
        assert directives["connect-src"] == ["'self'"]
    finally:
        room.close()
