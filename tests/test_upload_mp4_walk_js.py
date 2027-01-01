"""#7784 slice 1b: the page's top-level MP4 box walk, run under node, reports the exact box map."""
import json
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, "src")
import portal_page_upload_js as page

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")


def _walk(name, data: bytes):
    start = page.JS.index("async function walkMp4Boxes(")
    end = page.JS.index("// Bounded: a slow read")
    script = (page.JS[start:end] + "\nconst b=Buffer.from(process.argv[2],'hex');"
              "const file={name:process.argv[1],size:b.length,"
              "slice:(s,e)=>({arrayBuffer:async()=>b.buffer.slice(b.byteOffset+s,b.byteOffset+Math.min(e,b.length))})};"
              "walkMp4Boxes(file).then(v=>console.log(JSON.stringify(v)));")
    out = subprocess.run(["node", "-e", script, name, data.hex()], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def _box(kind, payload=b""):
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def test_tail_index_file_reports_every_top_level_box():
    data = _box(b"ftyp", b"isom") + _box(b"mdat", b"\0" * 16) + _box(b"moov")
    assert _walk("a.mp4", data) == [["ftyp", 0, 12], ["mdat", 12, 24], ["moov", 36, 8]]


def test_untiled_or_non_mp4_returns_null():
    assert _walk("a.mp4", _box(b"ftyp", b"isom") + b"\0\0\0\0") is None
    assert _walk("a.mkv", _box(b"ftyp")) is None


@pytest.mark.parametrize("size", [2**32, 2**32 + 12345, 2**40 + 17])
def test_large_extended_mdat_reads_only_headers(size):
    start = page.JS.index("async function walkMp4Boxes(")
    end = page.JS.index("// Bounded: a slow read")
    script = page.JS[start:end] + r"""
const assert=require("node:assert/strict"),size=Number(process.argv[1]);
const header=Buffer.alloc(16);header.writeUInt32BE(1);header.write("mdat",4);header.writeBigUInt64BE(BigInt(size),8);
const moov=Buffer.alloc(8);moov.writeUInt32BE(8);moov.write("moov",4);
let reads=[];
const file={name:"film.mp4",size:size+8,slice(s,e){reads.push([s,e]);assert(e-s<=16);
    const data=s===0?header:s===size?moov:Buffer.alloc(0);
    return {arrayBuffer:async()=>data.buffer.slice(data.byteOffset,data.byteOffset+data.length)};
}};
(async()=>{assert.deepEqual(await walkMp4Boxes(file),[["mdat",0,size],["moov",size,8]]);
assert.deepEqual(reads,[[0,16],[size,size+16]]);})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", script, str(size)], capture_output=True, text=True,
                            check=False, timeout=10)
    assert result.returncode == 0, result.stderr


def test_invalid_extended_sizes_are_rejected():
    for size in (0, 8, 15, 2**53, 2**64 - 1):
        data = (1).to_bytes(4, "big") + b"mdat" + size.to_bytes(8, "big")
        assert _walk("a.mp4", data + _box(b"moov")) is None
    assert _walk("a.mp4", _box(b"uuid") + _box(b"moov")) is None
