"""#7784 slice 1b: the page's top-level MP4 box walk, run under node, reports the exact box map."""
import json
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, "src")
import portal_page_upload_js as page  # noqa: E402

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
