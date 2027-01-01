"""#9125: a .torrent file or dropped magnet becomes the same job a pasted magnet does."""
import base64
import http.client
import random
import shutil
import subprocess

import pytest

import link_acquisition as acquisition
import js_slice
import portal
import torrent_intake
from test_link_acquisition import _info, _torrent
from test_link_cast_now import Provider, finish


def test_a_torrent_file_is_exactly_its_bare_magnet():
    raw, digest, _ = _torrent(_info())  # carries a tracker and a webseed
    found = torrent_intake.inspect_file(raw)
    assert found == {"url": "magnet:?xt=urn:btih:" + digest, "name": "demo.mp4", "size": 8}
    assert acquisition.parse_link(found["url"]) == acquisition.Source("magnet", digest)


def test_refusals_match_the_magnet_inspector():
    private = _info()
    private[b"private"] = 1
    large = _info()
    large[b"length"] = acquisition.MAX_BYTES + 1
    text = _info()
    text[b"name"] = b"notes.txt"
    for data, status in ((b"", 422), (b"not bencode", 422), (b"d8:announce1:xe", 422),
                         (_torrent(private)[0], 422), (_torrent(text)[0], 422),
                         (_torrent(large)[0], 413),
                         (b"x" * (torrent_intake.MAX_TORRENT_BYTES + 1), 413)):
        with pytest.raises(acquisition.LinkError) as exc:
            torrent_intake.inspect_file(data)
        assert exc.value.status == status


def test_room_http_recognises_without_creating_a_job(tmp_path):
    from test_portal import PortalRig, login

    rig, provider = PortalRig(), Provider()
    jobs = acquisition.LinkJobs(tmp_path, provider, lambda *_a, **_k: None, rig.server.session_key_active)
    rig.server.link_jobs = jobs
    raw, digest, _ = _torrent(_info())
    body = {"torrent": base64.b64encode(raw).decode()}
    try:
        _status, joined, cookie = login(rig, name="Guest")
        origin = "http://" + rig.host
        auth = {"cookie": cookie, "csrf": joined["csrf"], "origin": origin}
        status, _reply, _ = rig.request("POST", "/api/link-jobs/inspect", body, cookie=cookie, origin=origin)
        assert status == 403  # CSRF, as for a pasted magnet
        status, reply, _ = rig.request("POST", "/api/link-jobs/inspect", body, **auth)
        assert status == 200 and digest.encode() in reply
        assert not jobs._jobs
        status, _reply, _ = rig.request("POST", "/api/link-jobs/inspect", {"torrent": "!"}, **auth)
        assert status == 400
        # Only this route accepts a torrent-sized body.
        big = {"url": "magnet:?xt=urn:btih:" + digest, "request_id": "r", "pad": "x" * 4096}
        status, _reply, _ = rig.request("POST", "/api/link-jobs", big, **auth)
        assert status == 413
        real = _info()
        real[b"length"] = 16 * 5000
        real[b"pieces"] = b"x" * (20 * 5000)  # ~100 KB, like a real film torrent
        large, large_digest, _ = _torrent(real)
        status, reply, _ = rig.request("POST", "/api/link-jobs/inspect",
                                       {"torrent": base64.b64encode(large).decode()}, **auth)
        assert status == 200 and large_digest.encode() in reply
        # Refused from the declared length alone, before any body is read.
        conn = http.client.HTTPConnection(rig.host, timeout=10)
        conn.putrequest("POST", "/api/link-jobs/inspect", skip_host=True)
        for name, value in (("Host", rig.host), ("Origin", origin), ("Cookie", cookie),
                            ("X-CSRF-Token", joined["csrf"]), ("Content-Type", "application/json"),
                            ("Content-Length", str(torrent_intake.MAX_BODY + 1))):
            conn.putheader(name, value)
        conn.endheaders()
        assert conn.getresponse().status == 413
        conn.close()
        jobs._start_worker = lambda _job: None
        status, _reply, _ = rig.request("POST", "/api/link-jobs",
                                        {"url": "magnet:?xt=urn:btih:" + digest,
                                         "request_id": "torrent-file"}, **auth)
        assert status == 202
        queued = next(iter(jobs._jobs.values()))
        assert queued.source.identity == digest and queued.stage == "pending"
        provider.capabilities = lambda: {"youtube": True, "magnet": False}
        status, _reply, _ = rig.request("POST", "/api/link-jobs/inspect", body, **auth)
        assert status == 200  # recognising the local file does not need an active worker
        rig.server.link_jobs = None
        status, reply, _ = rig.request("POST", "/api/link-jobs/inspect", body, **auth)
        assert status == 200 and digest.encode() in reply
        rig.server.link_jobs = jobs
        status, _reply, _ = rig.request("POST", "/api/link-jobs",
                                        {"url": "magnet:?xt=urn:btih:" + large_digest,
                                         "request_id": "worker-off"}, **auth)
        assert status == 503 and len(jobs._jobs) == 1
    finally:
        finish(jobs, provider)
        jobs.close()
        rig.close()


def test_mutated_torrent_files_only_raise_linkerror():
    rnd = random.Random(9125)
    raw = _torrent(_info())[0]
    for _ in range(3000):
        data = bytearray(raw)
        for _ in range(rnd.randint(1, 6)):
            data[rnd.randrange(len(data))] = rnd.randrange(256)
        try:
            found = torrent_intake.inspect_file(bytes(data[:rnd.randint(0, len(data))]))
        except acquisition.LinkError:
            continue
        assert acquisition.parse_link(found["url"]).kind == "magnet"


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_only_dropped_links_and_pasted_magnets_outside_fields_are_staged():
    """Since #10581 (owner decision) they are also sent, in one step; any other field keeps its own paste."""
    html = portal._HTML
    script = js_slice.functions(html, "classifyLink") + html[html.index("function magnetFromText("):html.index("async function checkUnjoinedBuild(")]
    harness = """
const assert=require("node:assert/strict");
globalThis.Event??=class{constructor(type){this.type=type}};
let submitted=0,live=0;const feedback={};
const elements={linkInput:{value:"",dispatchEvent(){},scrollIntoView(){}},linkSubmit:{disabled:true,focus(){}},
  linkForm:{requestSubmit(button){assert.equal(button,elements.linkSubmit);submitted++}},
  linkAvailability:{textContent:"Worker setup required."},
  dashboard:{getAttribute:()=>"queuePanel"},
  liveLinkInput:{value:"",dispatchEvent(){}},liveLinkForm:{requestSubmit(){live++}},findInput:{value:"open film"}};
const $=id=>elements[id];
let csrf="s",stalePage=false,linkPosting=false;const on={};
const showError=(id,text)=>{feedback[id]=text},linkRefusal=()=>"",updateLinkControls=()=>{};
const location={hash:"#linkAcquisition"},addEventListener=()=>{};
const post=()=>assert.fail("no torrent file here"),sendLink=()=>assert.fail("no torrent file here"),fileUnits=()=>"",endQuickCastFlow=()=>{};
const document={addEventListener:(n,f)=>{on[n]=f}},window={addEventListener:(n,f)=>{on[n]=f}};
"""
    checks = """
delete on.hashchange;const magnet="magnet:?xt=urn:btih:"+"a".repeat(40);
const run=(name,data,target)=>{
  let stopped=false;
  const transfer={types:Object.keys(data),getData:t=>data[t]||""};
  $("linkInput").value="";
  on[name]({dataTransfer:transfer,clipboardData:transfer,target,defaultPrevented:false,preventDefault(){stopped=true}});
  return [$("linkInput").value,stopped];
};
const field={closest:()=>field},body={closest:()=>null};
assert.deepEqual(run("drop",{"text/uri-list":"# c\\r\\n"+magnet+"&tr=x"},body),[magnet,true]);
assert.deepEqual(run("drop",{"text/plain":magnet},body),["",false]);
assert.deepEqual(run("dragover",{"text/uri-list":magnet,Files:""},body),["",false]);
assert.deepEqual(run("drop",{"text/uri-list":magnet},field),["",false]);
assert.deepEqual(run("drop",{"text/uri-list":"https://example.org/"},body),["",false]);
assert.deepEqual(run("paste",{"text/plain":magnet},body),[magnet,true]);
assert.deepEqual(run("paste",{"text/plain":magnet},field),["",false]);
const box=$("linkInput");box.closest=()=>box;
assert.deepEqual(run("paste",{"text/plain":magnet+"&tr="+"x".repeat(1600)},box),[magnet,true]);
assert.equal(submitted,0);
assert(feedback.linkFeedback.includes("Worker setup required."));
$("linkSubmit").disabled=false;
assert.deepEqual(run("paste",{"text/plain":magnet},box),[magnet,true]);
assert.equal(submitted,1);
assert.deepEqual(run("paste",{"text/plain":magnet+"&tr="+"x".repeat(1600)},box),[magnet,true]);
assert.equal(submitted,2);
assert.deepEqual(run("paste",{"text/plain":magnet},body),[magnet,true]);
assert.equal(submitted,3); // owner, 1 January 2027: one step everywhere
assert.deepEqual(run("drop",{"text/uri-list":magnet},body),[magnet,true]);
assert.equal(submitted,4);
const video="https://youtu.be/dQw4w9WgXcQ",find=$("findInput"),liveBox=$("liveLinkInput");
find.closest=()=>find;liveBox.closest=()=>liveBox;
assert.deepEqual(run("paste",{"text/plain":" "+video+"\\n"},body),[video,true]);
assert.deepEqual(run("paste",{"text/plain":video},find),[video,true]);
assert.equal(submitted,6);assert.equal(find.value,"open film"); // the search is left alone
assert.deepEqual(run("paste",{"text/plain":magnet+"&tr="+"x".repeat(1600)},liveBox),["",true]);
assert.equal(liveBox.value,magnet);assert.equal(live,1);assert.equal(submitted,6);
// Ordinary text, a link inside a sentence, and any other field are ordinary pastes.
for(const text of ["Open film 2021","see "+magnet,"see "+video,"https://example.org/"])
  assert.deepEqual(run("paste",{"text/plain":text},body),["",false]);
assert.deepEqual(run("paste",{"text/plain":video},field),["",false]);
linkPosting=true; // the link being sent must not be replaced: its reply clears the box
assert.deepEqual(run("paste",{"text/plain":magnet},body),["",true]);
assert.match(feedback.linkFeedback,/Still sending the last link/);
linkPosting=false;$("linkSubmit").disabled=true; // downloads switched off: kept, with the reason
assert.deepEqual(run("paste",{"text/plain":video},body),[video,true]);
assert.match(feedback.linkFeedback,/Link kept here. Worker setup required/);
assert.equal(submitted,6);$("linkSubmit").disabled=false;submitted=2;
csrf="";
assert.deepEqual(run("paste",{"text/plain":magnet},box),["",false]);
assert.equal(submitted,2);
csrf="s";stalePage=true;
assert.deepEqual(run("paste",{"text/plain":magnet},box),["",false]);
assert.equal(submitted,2);
stalePage=false;box.disabled=true;
assert.deepEqual(run("paste",{"text/plain":magnet},box),["",false]);
assert.equal(submitted,2);
"""
    result = subprocess.run(["node", "-e", harness + script + checks], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_picker_torrents_are_staged_and_media_stays_selected():
    html = portal._HTML
    script = js_slice.functions(html, "magnetFromText", "revealLinkBox", "stageMagnet", "sendLink",
                                "stageTorrentFiles", "takeTorrentFiles")
    harness = """
const assert=require("node:assert/strict");
const picker={files:[],value:"x"};
const elements={videoFile:picker,linkInput:{value:"",dispatchEvent(){},scrollIntoView(){}},linkSubmit:{disabled:false,focus(){}}};
const $=id=>elements[id];
let csrf="s",quickCastIntent=true,ended=0,failSubmission=false;const posts=[],shown={};
const endQuickCastFlow=()=>{ended++};
const showError=(id,text)=>{shown[id]=text},openLinkAcquisition=()=>{},fileUnits=n=>n+" B";
let stalePage=false,linkPosting=false,linkAttempt=null,linkCapabilities={magnet:true};
const updateLinkControls=()=>{},refresh=()=>{};
const location={hash:"#linkAcquisition"},addEventListener=()=>{};
const post=async(path,body)=>{
  posts.push([path,body]);
  if(path==="/api/link-jobs"&&failSubmission)throw Error("The download worker is not ready.");
  return path==="/api/link-jobs/inspect"
    ?{url:"magnet:?xt=urn:btih:"+"a".repeat(40),name:"film.mkv",size:8}
    :{message:"Download accepted; follow Queue."};
};
globalThis.DataTransfer=class{constructor(){this.files=[];this.items={add:f=>this.files.push(f)}}};
"""
    checks = """
const hash="b".repeat(40);
assert.equal(magnetFromText(" magnet:?dn=x&xt=urn:btih:"+hash+"&tr=udp%3A%2F%2Fx "),"magnet:?xt=urn:btih:"+hash);
assert.equal(magnetFromText("magnet:?xt=urn:btih:"+hash+"&xt=urn:btih:"+hash),null);
assert.equal(magnetFromText("https://example.org/a.torrent"),null);
const file=(name)=>({name,size:3,arrayBuffer:async()=>new Uint8Array([1,2,3]).buffer});
picker.files=[file("a.mp4")];assert.equal(takeTorrentFiles(),false);assert.equal(picker.files.length,1);
assert.equal(quickCastIntent,true);
picker.files=[file("a.mp4"),file("b.TORRENT")];assert.equal(takeTorrentFiles(),false);
assert.deepEqual(picker.files.map(f=>f.name),["a.mp4"]);assert.equal(quickCastIntent,false);assert.equal(ended,1);
setTimeout(async()=>{
  const magnet="magnet:?xt=urn:btih:"+"a".repeat(40);
  assert.deepEqual(posts.map(([path])=>path),["/api/link-jobs/inspect","/api/link-jobs"]);
  assert.equal(posts[1][1].url,magnet);
  assert.equal($("linkInput").value,"");
  assert(shown.uploadStatus.includes("film.mkv")&&shown.uploadStatus.includes("Download accepted"));
  picker.files=[file("b.torrent")];assert.equal(takeTorrentFiles(),true);assert.equal(picker.value,"");
  await new Promise(resolve=>setTimeout(resolve,20));
  assert.deepEqual(posts.map(([path])=>path),["/api/link-jobs/inspect","/api/link-jobs","/api/link-jobs/inspect","/api/link-jobs"]);
  failSubmission=true;
  picker.files=[file("c.torrent")];assert.equal(takeTorrentFiles(),true);assert.equal(picker.value,"");
  await new Promise(resolve=>setTimeout(resolve,20));
  assert.equal($("linkInput").value,magnet);
  assert(shown.linkFeedback.includes("worker is not ready"));
  assert.deepEqual(posts.slice(-2).map(([path])=>path),["/api/link-jobs/inspect","/api/link-jobs"]);
},20);
"""
    result = subprocess.run(["node", "-e", harness + script + checks], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_an_inspect_timeout_does_not_claim_a_download_may_have_started():
    html = portal._HTML
    script = js_slice.functions(html, "post")
    harness = """
const assert=require("node:assert/strict");
const stalePage=false,csrf="s",clientHeaders={};
const retryAfterSeconds=()=>1,waitCopy=()=>"",showUpdateNotice=()=>{},refresh=()=>{};
globalThis.setTimeout=fire=>{queueMicrotask(fire);return 1};globalThis.clearTimeout=()=>{};
globalThis.fetch=(path,options)=>new Promise((_,reject)=>options.signal.addEventListener("abort",()=>reject(Error("aborted"))));
"""
    checks = """
(async()=>{
  await assert.rejects(post("/api/link-jobs/inspect",{}),/torrent file timed out[.] Nothing was added/);
  await assert.rejects(post("/api/link-jobs",{}),/may have succeeded/);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    result = subprocess.run(["node", "-e", harness + script + checks], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
