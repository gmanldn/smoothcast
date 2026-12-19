"""Storage-only Media workflow: real JS controller, deterministic HTTP doubles."""
import shutil
import subprocess

import pytest

import portal_page_js
import portal_pool_panel


def test_smart_upload_is_a_visible_media_owned_entry():
    from html.parser import HTMLParser

    class Markup(HTMLParser):
        def __init__(self):
            super().__init__()
            self.ids = {}

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if "id" in attrs:
                assert attrs["id"] not in self.ids
                self.ids[attrs["id"]] = (tag, attrs)

    html = portal_pool_panel.panel_html()
    parser = Markup()
    parser.feed(html)
    tag, attrs = parser.ids["smartUploadBox"]
    assert tag == "details" and "open" not in attrs and "hidden" not in attrs
    assert parser.ids["smartUploadHeading"][0] == "summary"
    for ident in ("smartShareOpen", "smartShareImportUrl", "smartShareImport", "smartUploadPause"):
        assert ident in parser.ids
    tag, attrs = parser.ids["smartUploadFiles"]
    assert tag == "input" and attrs["type"] == "file" and "multiple" in attrs
    assert "hidden" not in attrs
    assert html.index('id="smartUploadBox"') < html.index('id="mediaSearch"')
    assert parser.ids["smartUploadStart"][1]["type"] == "button"


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_smart_upload_controller_storage_intent_and_recovery():
    source = portal_page_js.JS
    sha = "function scSha256(){" + source.split("function scSha256(){", 1)[1].split(
        "// size as ASCII", 1)[0]
    marker = "// Smart Upload is storage-only; never fall through to the room uploader."
    controller = marker + source.split(marker, 1)[1].split('const uploadPanel=$("uploadCard");', 1)[0]
    harness = r"""
const assert=require("node:assert/strict"),crypto=require("node:crypto"),vm=require("node:vm");
const script=SOURCE;
function rig(mode){
  const nodes={};
  for(const id of ["smartUploadFiles","smartUploadStart","smartUploadStatus","smartUploadProgress","smartUploadPause","smartUploadForget","smartUploadBox","smartShareOpen","smartShareImport","smartShareImportPause","smartShareImportUrl","smartShareImportStatus"])
    nodes[id]={files:[],dataset:{},setAttribute(){},value:0,hidden:false,textContent:"",addEventListener(){}};
  const bytes=Buffer.alloc(1024*1024+17,0x42),file=new Blob([bytes]);
  file.name="film.mkv";nodes.smartUploadFiles.files=[file];
  const calls=[];let offset=mode==="reuse"?file.size:mode==="resume"?1024*1024:0;
  let stored=mode==="reuse",fail=true;
  const c={Uint8Array,Uint32Array,performance,Event,setTimeout,window:{dispatchEvent(){}},
    $:id=>nodes[id],showError:(id,text)=>nodes[id].textContent=text,csrf:"auth",
    stalePage:false,uploading:false,pendingUpload:null,batchFiles:null,activeUploadController:null,
    loginButton:{},updateUploadControls(){},validUploadProgress:(v,s)=>Number.isSafeInteger(v)&&v>=0&&v<=s&&s>0,
    validUploadChunkSize:s=>s===1024*1024,initialUploadChunkSize:s=>s,nextUploadChunkSize:s=>s,fileUnits:String,
    uploadRequest:async(method,path,body,headers)=>{
      calls.push([method,path,body,headers]);
      if(path==="/api/openapi.json")return mode==="old"?{}:{components:{schemas:{UploadStart:{properties:{storage_only:{type:"boolean"},expected_sha256:{type:"string"}}}}}};
      if(path==="/api/uploads"){
        assert.deepEqual(JSON.parse(body),{name:"film.mkv",size:file.size,storage_only:true,
          expected_sha256:crypto.createHash("sha256").update(bytes).digest("hex")});
        return {id:"a".repeat(32),storage_only:mode!=="legacy"};
      }
      assert.match(path,/^\/api\/uploads\/a{32}(\/complete)?$/);
      if(method==="PUT"){
        offset+=body.size;if(mode==="lost"&&fail){fail=false;throw Error("lost ack")}
        return {size:file.size,received:offset,committed:offset,ready_to_cast:false};
      }
      if(method==="POST"){
        assert.deepEqual(JSON.parse(body),{storage_only:true});stored=true;
        return {storage_only:true,receipt_saved:mode!=="receipt",dispatch_state:"stored"};
      }
      if(method==="GET"){
        if(mode==="session")c.csrf="changed";
        return {storage_only:true,id:"a".repeat(32),size:file.size,received:offset,
          committed:offset,ready_to_cast:false,chunk_size:1024*1024,complete:stored,
          receipt_saved:stored,dispatch_state:stored?"stored":"not_submitted"};
      }
      throw Error("unexpected "+path);
    }};
  vm.createContext(c);vm.runInContext(script,c);
  return {c,nodes,calls,run:()=>vm.runInContext("smartUploadRun()",c)};
}
(async()=>{
  for(const mode of ["success","old","legacy","lost","receipt","session","busy","resume","reuse"]){
    const r=rig(mode);if(mode==="busy")r.c.uploading=true;
    await r.run();
    if(mode==="lost"){
      assert.equal(r.calls.filter(x=>x[0]==="PUT").length,1);
      await r.run();
    }
    const writes=r.calls.filter(x=>x[0]==="PUT");
    if(["success","lost"].includes(mode)){
      assert.equal(writes.length,2);
      assert.equal(writes[0][3]["Content-Range"],"bytes 0-1048575/1048593");
      assert.equal(writes[1][3]["Content-Range"],"bytes 1048576-1048592/1048593");
      assert.match(r.nodes.smartUploadStatus.textContent,/verified and stored/);
      assert.equal(r.calls.filter(x=>x[1]==="/api/uploads").length,1);
    }else if(mode==="resume"||mode==="reuse"){
      assert.equal(writes.length,mode==="reuse"?0:1);
      if(mode==="resume")assert.equal(writes[0][3]["Content-Range"],"bytes 1048576-1048592/1048593");
      assert.match(r.nodes.smartUploadStatus.textContent,/verified and stored/);
      if(mode==="reuse")assert.equal(r.calls.filter(x=>x[1].endsWith("/complete")).length,0);
    }else{
      assert.doesNotMatch(r.nodes.smartUploadStatus.textContent,/verified and stored/);
      if(mode!=="receipt")assert.equal(writes.length,0);
      if(mode==="old")assert.equal(r.calls.length,1);
      if(mode==="busy")assert.equal(r.calls.length,0);
    }
  }
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    import json
    subprocess.run(["node", "-"], input=harness.replace("SOURCE", json.dumps(sha + controller), 1),
                   text=True, check=True, timeout=30)
