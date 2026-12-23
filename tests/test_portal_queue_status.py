"""Executable DOM contract for shared queue and incoming upload rows (#699)."""
from html.parser import HTMLParser
import shutil
import subprocess

import pytest

import portal


def test_incoming_uploads_render_and_reconcile_in_the_shared_queue():
    class Ids(HTMLParser):
        def __init__(self):
            super().__init__()
            self.values = set()

        def handle_starttag(self, _tag, attrs):
            value = dict(attrs).get("id")
            if value:
                self.values.add(value)

    page = Ids()
    page.feed(portal._page().decode("utf-8"))
    assert "queue" in page.values
    assert "queueIncomingRows" in page.values  # legacy panel remains hidden; executable rendering does not feed it
    if not shutil.which("node"):
        pytest.skip("Node.js is required for the executable portal DOM contract")

    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("let queueLinkJobs=[]")
    end = script.index("function playbackFeedback(state){", start)
    renderer = script[start:end]
    harness = r"""
const assert=require("node:assert/strict");
class Element {
  constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.className="";this.hidden=false;
    this.textContent="";this.value=0;this.max=1;this.parent=null;this.attrs={};}
  append(...nodes){for(const node of nodes){if(node.parent)node.remove();node.parent=this;this.children.push(node)}}
  insertBefore(node,current){if(node.parent)node.remove();const i=current?this.children.indexOf(current):-1;
    if(i<0)this.children.push(node);else this.children.splice(i,0,node);node.parent=this}
  querySelectorAll(selector){return selector===":scope > li.pinned"?this.children.filter(x=>x.tag==="li"&&x.className.split(" ").includes("pinned")):[]}
  querySelector(selector){
    if(selector===':scope > li[data-queue-id][aria-current="true"]')
      return this.children.find(x=>x.dataset.queueId&&x.attrs["aria-current"]==="true")||null;
    return selector===":scope > li.empty"?this.children.find(x=>x.tag==="li"&&x.className.split(" ").includes("empty"))||null:null
  }
  setAttribute(name,value){this.attrs[name]=value}
  addEventListener(){}
  replaceChildren(...nodes){this.children=[];this.append(...nodes)}
  getAttribute(name){return name in this.attrs?this.attrs[name]:null}
  hasAttribute(name){return name==="value"?this.value!==undefined:name in this.attrs}
  removeAttribute(name){if(name==="value")this.value=undefined;else delete this.attrs[name]}
  remove(){if(this.parent){const i=this.parent.children.indexOf(this);if(i>=0)this.parent.children.splice(i,1);this.parent=null}}
  get firstChild(){return this.children[0]||null}
}
const queue=new Element("ul"),empty=new Element("li");empty.className="empty";queue.append(empty);
const queueElement=queue,frames=[];
const document={createElement:tag=>new Element(tag)};
const requestAnimationFrame=fn=>(frames.push(fn),frames.length);
const fileUnits=n=>`${n} B`,mediaKindLabel=x=>x||"",clock=String,performance={now:()=>0};
const $=()=>null;  // paintIncoming reads optional header badges; absent in this DOM stub
let cancelUpload=false,batchTotal=0;  // page state read by the per-row Cancel button
const meterTransfer=()=>({rate:0,elapsed:0}),transferLine=()=>"",monitorText=()=>{};  // later page helpers, not under test here
function flush(){while(frames.length)frames.shift()()}
"""
    checks = r"""
setLocalUploads([{name:"Local.mp4",size:50}]);
assert.equal(frames.length,1,"upload update schedules one paint");
flush();
let local=queue.children.find(row=>row.dataset.incomingId==="l0|Local.mp4");
assert.ok(local);assert.match(local.className,/pinned incoming/);
assert.equal(local.children[1].firstChild.textContent,"Waiting");
localUploadProgress("transfer",25,50,"File 1 of 1: Local.mp4");
localUploadProgress("transfer",30,50,"File 1 of 1: Local.mp4");
assert.equal(frames.length,1,"rapid progress updates coalesce into one paint");
flush();
assert.equal(queue.children.find(row=>row.dataset.incomingId==="l0|Local.mp4"),local);
assert.equal(local.children[1].firstChild.textContent,"Uploading 60%");
assert.equal(local.children[2].value,30);assert.equal(local.children[2].max,50);

renderRoomTransfers({room_transfers:[{id:"remote",title:"Remote.mp4",stage:"receiving",
  received:10,size:20,intent:"queue"}]});flush();
assert.equal(queue.children[0].dataset.incomingId,"sremote");
assert.equal(queue.children[0].children[1].firstChild.textContent,"Uploading 50%");
assert.match(queue.children[0].children[0].children[1].textContent,/Up Next/);
assert.equal(queue.children[1],local,"local upload remains pinned after the server row");

const ownId="a".repeat(24);
renderRoomTransfers({room_transfers:[{id:"other",title:"Local.mp4",stage:"receiving",size:50,received:20}]});flush();
assert.equal(queue.children.filter(row=>row.dataset.incomingId).length,2,"another guest's identical filename cannot hide local upload");
localUploadProgress("transfer",30,50,"Paused — Resume available",ownId);
renderRoomTransfers({room_transfers:[{id:ownId,title:"Local.mp4",stage:"receiving",size:50,received:30}]});flush();
assert.equal(queue.children.filter(row=>row.dataset.incomingId).length,1);
assert.match(queue.children[0].children[1].firstChild.textContent,/Paused.*60%/);
assert.equal(queue.children[0].children[2].value,30);
localUploadProgress("verify",50,50,"",ownId);
renderRoomTransfers({room_transfers:[{id:ownId,title:"Local.mp4",stage:"verifying",size:50}]});flush();
assert.equal(queue.children.filter(row=>row.dataset.incomingId).length,1,"accepted server transfer replaces its optimistic duplicate");
assert.equal(queue.children[0].dataset.incomingId,"s"+ownId);
assert.equal(queue.children[0].children[1].firstChild.textContent,"Checking");
assert.equal(queue.children.filter(row=>row.dataset.incomingId).length,1,"only one incoming row remains after acceptance");
setLocalUploads([]);flush();

renderRoomTransfers({room_transfers:[],active:true,title:"Film.mkv",state:"BUFFERING",receiver:"TV"});flush();
assert.equal(queue.children[0].dataset.incomingId,"now");
assert.equal(queue.children[0].children[1].firstChild.textContent,"Buffering");
const current=new Element("li");current.dataset.queueId="current";current.setAttribute("aria-current","true");
const repeat=new Element("li");repeat.dataset.queueId="repeat";repeat.setAttribute("aria-current","false");
queue.append(current,repeat);paintIncoming();
assert.equal(queue.children.filter(row=>row.dataset.incomingId==="now").length,0,"identified current queue row replaces the pinned copy");
assert.ok(queue.children.includes(current)&&queue.children.includes(repeat),"intentional repeat remains");
current.remove();paintIncoming();
assert.equal(queue.children.filter(row=>row.dataset.incomingId==="now").length,1,"external or not-yet-visible playback retains its pinned row");
repeat.remove();
renderRoomTransfers({room_transfers:[]});flush();
assert.equal(queue.children.length,1);assert.equal(queue.children[0],empty);
assert.equal(empty.hidden,false);

// The external current row is read-only and shares the Live identity.
// An identical waiting title is not an identity match.
renderRoomTransfers({active:true,external_view:true,external_app:"Spotify",title:"Current episode",state:"PAUSED",receiver:"TV",room_transfers:[]});flush();
const external=queue.children[0];
assert.equal(external.dataset.incomingId,"now");
assert.equal(external.getAttribute("aria-current"),"true");
assert.equal(external.children[0].children[0].textContent,"Current episode");
assert.match(external.children[0].children[1].textContent,/External · Spotify/);
assert.equal(external.children[1].firstChild.textContent,"Paused");
// #8655: a paused external card offers exactly one control, the view-only Remove.
const shown=()=>external.children[1].children.slice(1).filter(control=>!control.hidden);
assert.deepEqual(shown().map(control=>control.textContent),["Remove"]);
assert.match(shown()[0].getAttribute("aria-label"),/^Remove paused external playback from Queue: Current episode$/);
renderRoomTransfers({active:true,external_view:true,external_app:"Spotify",title:"Next episode",state:"PLAYING",receiver:"TV",room_transfers:[]});flush();
assert.equal(queue.children[0],external);
assert.equal(external.children[0].children[0].textContent,"Next episode");
assert.deepEqual(shown(),[]);
renderRoomTransfers({active:false,state:"IDLE",title:"Next episode",room_transfers:[]});flush();
assert.equal(queue.children.filter(row=>row.dataset.incomingId==="now").length,0);
queue.append(current,repeat);queue.insertBefore(current,empty);
renderRoomTransfers({active:true,title:"Current file",state:"PLAYING",room_transfers:[{id:"remote",title:"Waiting upload",stage:"receiving",size:20,received:10}]});flush();
assert.equal(queue.children[0],current,"transfers cannot displace the accepted current item");
assert.equal(queue.children[1].dataset.incomingId,"sremote");
current.remove();repeat.remove();
renderRoomTransfers({active:false,room_transfers:[]});flush();

queueLinkJobs=[{id:"torrent",kind:"magnet",title:"Public fixture",stage:"downloading",received:50,total:100,
  catalogue_size:100,search_seeds:0,search_seeds_at:123,playable:20,tail_ready:true}];paintIncoming();
let torrent=queue.children.find(row=>row.dataset.incomingId==="jtorrent");
const facts=()=>Object.fromEntries(torrent.children[3].children[0].children.map(cell=>cell.children.map(n=>n.textContent)));
assert.equal(facts()["Verified prefix"],"20 B");
assert.equal(facts()["Verified tail window"],"Present");
assert.equal(facts()["Seeds at search"],"0 (tracker observation; not live)");
assert.equal(facts()["Early playback"],"Not available yet");
queueLinkJobs[0]={...queueLinkJobs[0],playable:0,tail_ready:false,search_seeds:null,stage:"failed"};paintIncoming();
assert.equal(facts()["Verified prefix"],"Not reported");
assert.equal(facts()["Verified tail window"],"Not established");
assert.equal(facts()["Seeds at search"],"Unknown");
"""
    subprocess.run(["node", "-"], input=harness + renderer + checks,
                   check=True, text=True, timeout=30)
