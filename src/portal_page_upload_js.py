"""Browser upload transport, hashing, durable resume and transfer controller."""
from __future__ import annotations

# Inserted at its original position in the room page script; shared globals stay intact.
JS = r"""// A bounded, in-page diagnostic trail. Never log cookies, CSRF, upload IDs
// or paths. Host ACKs and browser send progress are deliberately separate.
let transferEvents=[];
function monitorText(id,value){const node=$(id),text=String(value);if(node&&node.textContent!==text)node.textContent=text;}
function transferEvent(message){
  const stamp=new Date().toLocaleTimeString();
  transferEvents.push(stamp+"  "+message);
  if(transferEvents.length>24)transferEvents.shift();
  monitorText("transferEvents",transferEvents.slice().reverse().join("\n"));
}
function resetTransferMonitor(){
  transferEvents=[];
  monitorText("transferFileName","No active file");
  monitorText("transferOperation","Idle");
  monitorText("transferElapsed","—");
  monitorText("transferInFlight","—");
  monitorText("transferResponse","—");
  monitorText("transferDelivery","Not submitted");
  monitorText("transferAck","—");
  monitorText("transferRoomState","Awaiting room status");
  monitorText("transferEvents","Choose a file to begin. Events appear here as they happen.");
}
function transferOperationName(method,path){
  if(method==="PUT")return "Sending chunk / waiting for disk";
  if(method==="GET")return "Checking saved host offset";
  if(method==="DELETE")return "Cancelling upload";
  return path.endsWith("/complete")?"Finalising media and submitting action":"Reserving host storage";
}
function uploadTransport(path,options){
  // XHR exposes sender-side progress. Keep Fetch for headless/older clients.
  if(options.method!=="PUT"||typeof XMLHttpRequest==="undefined")return fetch(path,options);
  return new Promise((resolve,reject)=>{
    const xhr=new XMLHttpRequest();
    xhr.open(options.method,path,true);
    for(const [name,value] of Object.entries(options.headers))xhr.setRequestHeader(name,value);
    const abort=()=>xhr.abort();
    const finish=(callback,value)=>{
      options.signal.removeEventListener("abort",abort);
      callback(value);
    };
    let lastProgressPaint=-Infinity;
    xhr.upload.onprogress=event=>{
      const total=event.lengthComputable?event.total:options.body.size;
      const done=event.lengthComputable&&event.loaded===event.total;
      const now=performance.now();
      // Sender progress is diagnostic only; bound DOM writes to 10 Hz
      // without slowing network transfer or suppressing the last event.
      if(!done&&now-lastProgressPaint<100)return;
      lastProgressPaint=now;
      monitorText("transferInFlight",fileUnits(event.loaded)+" of "+fileUnits(total)+" (not yet confirmed)");
      if(done)monitorText("transferOperation","Chunk sent — waiting for host storage");
    };
    xhr.onload=()=>finish(resolve,{
      status:xhr.status,ok:xhr.status>=200&&xhr.status<300,
      headers:{get:name=>xhr.getResponseHeader(name)},
      json:async()=>JSON.parse(xhr.responseText),
    });
    xhr.onerror=()=>finish(reject,Error("Connection to SmoothCast interrupted"));
    xhr.onabort=()=>finish(reject,Error("Upload request interrupted"));
    if(options.signal.aborted){reject(Error("Upload request interrupted"));return;}
    options.signal.addEventListener("abort",abort,{once:true});
    xhr.send(options.body);
  });
}
// The route planner supplies an owner-bound source ID only after consent.
// Retain the selected File object for the entire generation; never read from
// the live picker again, and never treat a different file as a reconnect.
async function runBrowserRangeSource(file,sourceId,signal,onBytes=()=>{}){
  const token=/^[A-Za-z0-9_-]{32}$/;
  if(!file||!Number.isSafeInteger(file.size)||file.size<=0||
     typeof file.slice!=="function"||!token.test(sourceId)||!signal)
    throw Error("Invalid browser media source");
  const session=csrf,base="/api/browser-source/"+sourceId;
  if(!session||stalePage)throw Error("Room access expired");
  const current=()=>!signal.aborted&&!stalePage&&csrf===session;
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function request(path,method,body){
    if(!current())throw Error("Browser source cancelled");
    const controller=new AbortController();
    const abort=()=>controller.abort();
    signal.addEventListener("abort",abort,{once:true});
    const timer=setTimeout(abort,5000);
    try{
      return await fetch(path,{method,body,credentials:"same-origin",cache:"no-store",
        headers:{"X-CSRF-Token":session,...clientHeaders,
          ...(method==="PUT"?{"Content-Type":"application/octet-stream"}:{})},
        signal:controller.signal});
    }finally{
      clearTimeout(timer);
      signal.removeEventListener("abort",abort);
    }
  }
  let failures=0;
  while(current()){
    try{
      const response=await request(base+"/poll","GET");
      if([401,403,404].includes(response.status))return "source-ended";
      if(response.status===429){const s=retryAfterSeconds(response);showError("uploadStatus","The SmoothCast computer is busy. Retrying in "+s+" s…");await sleep(s*1000);continue}
      if(!response.ok)throw Error("Range poll failed");
      const receipt=await response.json();
      if(!current())break;
      if(!receipt||receipt.ok!==true)throw Error("Invalid range poll receipt");
      const range=receipt.request;
      if(range===null){failures=0;await sleep(125);continue}
      const {id,offset,length}=range||{};
      if(typeof id!=="string"||!token.test(id)||
         !Number.isSafeInteger(offset)||offset<0||
         !Number.isSafeInteger(length)||length<1||length>262144||
         offset>file.size-length)
        throw new TypeError("Invalid decoder byte range");
      const bytes=file.slice(offset,offset+length);
      if(bytes.size!==length)throw new TypeError("Selected file changed");
      const reply=await request(base+"/"+id,"PUT",bytes);
      if(!current())break;
      if([401,403,404].includes(reply.status))return "source-ended";
      if(reply.status===429){const s=retryAfterSeconds(reply);showError("uploadStatus","The SmoothCast computer is busy. Retrying in "+s+" s…");await sleep(s*1000);continue}
      if(reply.status===409){failures=0;continue} // Expired or already answered.
      if(!reply.ok)throw Error("Range reply failed");
      const acknowledged=await reply.json();
      if(!current())break;
      if(!acknowledged||acknowledged.ok!==true)throw Error("Invalid range reply receipt");
      failures=0;
      onBytes(length);
    }catch(error){
      if(!current())break;
      if(error instanceof TypeError||++failures>=5)throw error;
      await sleep(Math.min(1000,125*2**failures));
    }
  }
  return "cancelled";
}
async function uploadRequest(method,path,body,headers={}){
  if(stalePage)throw Error(STALE_PAGE_COPY);
  if(!csrf)throw Object.assign(Error("Room access expired"),{status:401});
  const controller=new AbortController();activeUploadController=controller;
  let timedOut=false;
  const deadline=setTimeout(()=>{timedOut=true;controller.abort();},60000);
  const operation=transferOperationName(method,path),started=Date.now();
  monitorText("transferOperation",operation);
  monitorText("transferInFlight",method==="PUT"?"Sending…":"—");
  monitorText("transferElapsed","0 sec");
  if(method!=="PUT")transferEvent(operation);
  const tick=setInterval(()=>monitorText("transferElapsed",Math.floor((Date.now()-started)/1000)+" sec"),500);
  try{
    const response=await uploadTransport(path,{method,credentials:"same-origin",cache:"no-store",headers:{"X-CSRF-Token":csrf,...clientHeaders,...headers},body,signal:controller.signal});
    monitorText("transferResponse","HTTP "+response.status);
    let data;
    try{data=await response.json()}catch(_){
      throw Object.assign(Error("The SmoothCast computer sent an unreadable reply."),{status:response.status, retryAfter:1});
    }
    if(data?.code==="client_reload_required")showUpdateNotice(data);
    if(!response.ok||!data||data.ok===false)throw Object.assign(Error(response.status===429?"Upload requests are busy. Retrying in "+retryAfterSeconds(response)+" s…":data?.error||"Upload request failed"),{status:response.status,code:data?.code,retryAfter:retryAfterSeconds(response)});
    const validReceipt=validUploadProgress(data.received,data.size);
    if(method==="PUT"&&!validReceipt)
      throw Error("The SmoothCast computer sent an unexpected reply. Resume to check where the upload got to.");
    if(validReceipt)monitorText("transferAck",fileUnits(data.received));
    if(method==="PUT")monitorText("transferInFlight","Chunk acknowledged by host");
    else transferEvent(operation+" · HTTP "+response.status);
    monitorText("transferOperation","Host response received");
    return data;
  }catch(error){
    if(timedOut)error=Object.assign(Error("The SmoothCast computer did not respond within 60 seconds"),{status:408});
    const message=error?.message||"Unknown upload failure";
    monitorText("transferOperation","Request interrupted");
    monitorText("transferResponse",(error?.status?"HTTP "+error.status+": ":"")+message);
    transferEvent(operation+" · "+(error?.status?"HTTP "+error.status+" · ":"")+message);
    throw error;
  }finally{
    clearTimeout(deadline);clearInterval(tick);
    monitorText("transferElapsed",Math.floor((Date.now()-started)/1000)+" sec");
    if(activeUploadController===controller)activeUploadController=null;
  }
}
async function sendChunk(path,file,offset,end){
  const body=file.slice(offset,end),headers={"Content-Type":"application/octet-stream","Content-Range":`bytes ${offset}-${end-1}/${file.size}`};
  for(let attempt=0;;attempt++){
    if(cancelUpload)throw Error("Upload cancelled");
    if(pauseRequested)throw Error("Transfer paused");
    try{return await uploadRequest("PUT",path,body,headers)}catch(error){
      if(pauseRequested)throw Error("Transfer paused");
      if(error.code==="upload.disk_full"||(error.status&&error.status<500&&![408,409,429].includes(error.status)))throw error;
      if(attempt===4||cancelUpload||!csrf)throw error;
      if(typeof transferEvent==="function")transferEvent("Retry "+(attempt+1)+" of 4 — checking the saved host offset");
      // A 429 is the host pacing a fast sender, not a lost connection (#5510).
      showError("uploadStatus",error.status===429?"Sending as fast as the host allows…":"Connection interrupted. Retrying…");
      await new Promise(resolve=>setTimeout(resolve,Math.max(250*2**attempt,(error.status===429?error.retryAfter:0)*1000)));
      if(cancelUpload)throw Error("Upload cancelled");
      if(pauseRequested)throw Error("Transfer paused");
      try{
        const state=await uploadRequest("GET",path);
        if(state.received===end)return state;
        if(state.received!==offset){
          throw Object.assign(Error("Upload position changed. Choose the file again to resume safely."),{status:409,offsetMismatch:true});
        }
      }catch(statusError){
        if(statusError.offsetMismatch||statusError.status===404||statusError.status===401||statusError.status===403)throw statusError;
      }
    }
  }
}
// The final room action (queue or play) is idempotent server-side, so a
// transient busy or network error must be retried instead of stalling a
// multi-file batch after every byte has already arrived.
async function completeUpload(path,queueOnly,headers,session=csrf){
  for(let attempt=0;;attempt++){
    if(!session||csrf!==session)throw Object.assign(Error("Room access changed"),{status:401});
    if(cancelUpload)throw Error("Upload cancelled");
    if(pauseRequested)throw Error("Transfer paused");
    try{return await uploadRequest("POST",path+"/complete",JSON.stringify({queue:queueOnly}),headers)}catch(error){
      if(pauseRequested)throw Error("Transfer paused");
      if(error.code==="client_reload_required")throw error;
      const transient=!error.status||error.status>=500||[408,409,429].includes(error.status);
      if(!transient||attempt===4||cancelUpload||!csrf)throw error;
      transferEvent("Retry "+(attempt+1)+" of 4 — confirming room acceptance");
      showError("uploadStatus","The room is busy. Retrying the queue request…");
      await new Promise(resolve=>setTimeout(resolve,Math.max(500*2**attempt,(error.status===429?error.retryAfter:0)*1000)));
      if(cancelUpload)throw Error("Upload cancelled");
      if(pauseRequested)throw Error("Transfer paused");
    }
  }
}
// Keep only upload metadata. The server still owns the offset and checks the cookie.
async function uploadStorage(mode, operation){
  try{
    const db=await new Promise((resolve,reject)=>{
      const request=indexedDB.open("smoothcast-uploads",1);
      request.onupgradeneeded=()=>request.result.createObjectStore("pending",{keyPath:"id"});
      request.onsuccess=()=>resolve(request.result);
      request.onerror=()=>reject(request.error);
    });
    try{
      return await new Promise((resolve,reject)=>{
        const transaction=db.transaction("pending",mode);
        const request=operation(transaction.objectStore("pending"));
        transaction.oncomplete=()=>resolve(request.result);
        transaction.onabort=()=>reject(transaction.error);
      });
    }finally{db.close()}
  }catch(_){return undefined}
}
// Content key (#1244, #366): bit-for-bit the host's fingerprint.quick_hash. LAN pages are plain
// http (no crypto.subtle), so SHA-256 is pure JS and runs in a Blob Web Worker; if no worker can
// start, the same code runs on the main thread in 1 MiB steps with a yield between them.
function scSha256(){
  const K=new Uint32Array([0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2]);
  const H=new Uint32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]);
  const W=new Uint32Array(64),buf=new Uint8Array(64);
  let fill=0,total=0;
  const rotr=(x,n)=>(x>>>n)|(x<<(32-n));
  function block(b,o){
    for(let i=0;i<16;i++,o+=4)W[i]=(b[o]<<24)|(b[o+1]<<16)|(b[o+2]<<8)|b[o+3];
    for(let i=16;i<64;i++){
      const a=W[i-15],c=W[i-2];
      W[i]=(W[i-16]+(rotr(a,7)^rotr(a,18)^(a>>>3))+W[i-7]+(rotr(c,17)^rotr(c,19)^(c>>>10)))|0;
    }
    let a=H[0],b1=H[1],c=H[2],d=H[3],e=H[4],f=H[5],g=H[6],h=H[7];
    for(let i=0;i<64;i++){
      const t1=(h+(rotr(e,6)^rotr(e,11)^rotr(e,25))+((e&f)^(~e&g))+K[i]+W[i])|0;
      const t2=((rotr(a,2)^rotr(a,13)^rotr(a,22))+((a&b1)^(a&c)^(b1&c)))|0;
      h=g;g=f;f=e;e=(d+t1)|0;d=c;c=b1;b1=a;a=(t1+t2)|0;
    }
    H[0]+=a;H[1]+=b1;H[2]+=c;H[3]+=d;H[4]+=e;H[5]+=f;H[6]+=g;H[7]+=h;
  }
  return{
    update(data){
      let i=0;const n=data.length;total+=n;
      if(fill){
        while(i<n&&fill<64)buf[fill++]=data[i++];
        if(fill<64)return;
        block(buf,0);fill=0;
      }
      for(;i+64<=n;i+=64)block(data,i);
      while(i<n)buf[fill++]=data[i++];
    },
    hex(){
      const bits=total*8,pad=new Uint8Array(((fill<56?56:120)-fill)+8);
      pad[0]=0x80;
      const hi=Math.floor(bits/4294967296),lo=bits>>>0,end=pad.length;
      pad[end-8]=hi>>>24;pad[end-7]=hi>>>16;pad[end-6]=hi>>>8;pad[end-5]=hi;
      pad[end-4]=lo>>>24;pad[end-3]=lo>>>16;pad[end-2]=lo>>>8;pad[end-1]=lo;
      const keep=total;this.update(pad);total=keep;
      return Array.from(H,v=>(v>>>0).toString(16).padStart(8,"0")).join("");
    }
  };
}
// size as ASCII, then the whole file (<= 12 MiB) or first, middle and last 4 MiB; 32 hex chars.
async function scQuickKeyCompute(file,step,pause){
  const size=file.size,C=4*1024*1024,STEP=1024*1024,sha=scSha256(),text=String(size),pre=new Uint8Array(text.length);
  for(let i=0;i<text.length;i++)pre[i]=text.charCodeAt(i);
  sha.update(pre);
  const mid=Math.floor((size-C)/2);
  const ranges=size<=3*C?[[0,size]]:[[0,C],[mid,mid+C],[size-C,size]];
  const want=ranges.reduce((n,r)=>n+r[1]-r[0],0);
  let done=0;
  for(const [from,to] of ranges){
    for(let at=from;at<to;at+=STEP){
      const stop=Math.min(to,at+STEP),bytes=new Uint8Array(await file.slice(at,stop).arrayBuffer());
      if(bytes.length!==stop-at)throw Error("File changed while reading");
      sha.update(bytes);done+=bytes.length;
      step(done,want);
      await pause();
    }
  }
  return "qh:"+sha.hex().slice(0,32);
}
const SC_QH_WORKER_SOURCE="const scSha256="+scSha256.toString()+";const scQuickKeyCompute="+scQuickKeyCompute.toString()
  +";self.onmessage=async e=>{try{const key=await scQuickKeyCompute(e.data.file,(d,t)=>self.postMessage({progress:[d,t]}),()=>0);self.postMessage({key})}catch(err){self.postMessage({error:String(err&&err.message||err)})}};";
// Resolves to "qh:<32 hex>" or null (never rejects). Off-thread when a worker starts; the page
// stays live either way. onProgress(done,total) is throttled to whole-percent changes.
function scQuickKey(file,{onProgress,timeoutMs=20000}={}){
  return new Promise(resolve=>{
    let worker=null,url=null,timer=null,settled=false,last=-1;
    const finish=value=>{
      if(settled)return;settled=true;clearTimeout(timer);
      if(worker){try{worker.terminate()}catch(_){}}
      if(url){try{URL.revokeObjectURL(url)}catch(_){}}
      resolve(value);
    };
    const step=(done,total)=>{
      if(settled)return;
      const pct=total>0?Math.floor(done*100/total):100;
      if(pct!==last){last=pct;try{onProgress&&onProgress(done,total)}catch(_){}}
    };
    timer=setTimeout(()=>finish(null),timeoutMs);
    const inline=()=>{
      if(settled)return;
      scQuickKeyCompute(file,step,()=>new Promise(r=>setTimeout(r,0))).then(finish,()=>finish(null));
    };
    try{
      if(typeof Worker!=="function"||typeof Blob!=="function"||typeof URL?.createObjectURL!=="function")return inline();
      url=URL.createObjectURL(new Blob([SC_QH_WORKER_SOURCE],{type:"text/javascript"}));
      worker=new Worker(url);
      worker.onmessage=e=>{
        const m=e.data||{};
        if(m.progress)step(m.progress[0],m.progress[1]);
        else if(typeof m.key==="string")finish(m.key);
        else finish(null);
      };
      worker.onerror=()=>{
        if(settled)return;
        try{worker.terminate()}catch(_){}
        worker=null;inline();
      };
      worker.postMessage({file});
    }catch(_){worker=null;inline()}
  });
}
const SC_PROBE_BUDGET_MS=1500,SC_PROBE_TIERS=new Set(["library","cache","mesh"]);
// "Already on the house library" (#1244): before any bytes move, ask the host whether it holds this
// exact content. Only a "have" in a redeemable tier whose key echoes ours skips the upload; "seen",
// "upload" (the normal reuse path handles it), errors, timeouts and forgeries all return null so the
// ordinary upload runs unchanged.
async function probeAlreadyHave(file,session,quick=false,preparedKey=null){
  if(!(file.size>0)||!csrf||csrf!==session||cancelUpload)return null;
  const started=performance.now();
  const key=await (preparedKey??scQuickKey(file,{timeoutMs:quick?SC_PROBE_BUDGET_MS:20000,
    onProgress:(done,total)=>{if(csrf===session&&!cancelUpload)monitorText("transferOperation","Checking the house library · "+Math.floor(done*100/total)+"%")}}));
  if(!key||cancelUpload||csrf!==session)return null;
  // A quick cast must not spend the normal hash timeout waiting for an
  // optional cache hit. One deadline covers both hash and network probe.
  const remaining=quick?SC_PROBE_BUDGET_MS-(performance.now()-started):SC_PROBE_BUDGET_MS;
  if(remaining<=0)return null;
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),remaining);
  try{
    const response=await fetch("/api/uploads/probe",{method:"POST",credentials:"same-origin",cache:"no-store",
      headers:{"Content-Type":"application/json","X-CSRF-Token":csrf,...clientHeaders},body:JSON.stringify({key,size:file.size}),signal:controller.signal});
    const data=await response.json();
    if(cancelUpload||csrf!==session||controller.signal.aborted||!response.ok||!data||data.ok===false||data.status!=="have"||!SC_PROBE_TIERS.has(data.tier)||data.key!==key)return null;
    return{tier:data.tier,key};
  }catch(_){return null}finally{clearTimeout(timer)}
}
// Redeem through the authorised queue/play actions (the host verifies bytes before promotion).
async function redeemAlreadyHave(hit,queueOnly,session){
  try{
    if(!session||csrf!==session||(!queueOnly&&!/^[0-9a-f]{64}$/.test(batchCastTarget||"")))return false;
    const reply=await post("/api/action",{action:queueOnly?"queue_add_key":"play_key",...(!queueOnly?{cast_target:batchCastTarget}:{}),key:hit.key,queue_revision:queueRevision,
      queue_command_id:"uh"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)});
    return csrf===session&&!!reply&&reply.ok!==false;
  }catch(_){return false}
}
// #4000 ruling 3: read the length from the file's media header, locally, as a provisional
// length for Now Playing; the host's ffprobe confirms and wins. Resolves once, to seconds or
// null (unreadable, endless, error or timeout), and always revokes the object URL.
function probeMediaDuration(file,timeoutMs=4000){
  return new Promise(resolve=>{
    let url="",el=null,timer=0,done=false;
    const finish=value=>{if(done)return;done=true;clearTimeout(timer);
      if(el){el.onloadedmetadata=el.onerror=null;try{el.removeAttribute("src");el.load()}catch(_){}}
      if(url)try{URL.revokeObjectURL(url)}catch(_){}
      resolve(typeof value==="number"&&Number.isFinite(value)&&value>0?value:null)};
    try{
      const type=String(file&&file.type||""),audio=type.startsWith("audio/")||/\.(mp3|m4a|aac|flac|ogg|opus|wav)$/i.test(String(file&&file.name||""));
      el=document.createElement(audio?"audio":"video");el.setAttribute("disableremoteplayback","");el.preload="metadata";el.muted=true;
      el.onloadedmetadata=()=>finish(el.duration);el.onerror=()=>finish(null);
      timer=setTimeout(()=>finish(null),timeoutMs);
      url=URL.createObjectURL(file);el.src=url;
    }catch(_){finish(null)}
  });
}
// One probe per picked file, started at pick time (first few files) and reused by the upload.
const mediaLengths=new WeakMap();
function lengthFor(file){let probe=mediaLengths.get(file);if(!probe){probe=probeMediaDuration(file);mediaLengths.set(file,probe)}return probe}
const UPLOAD_FINGERPRINT_BYTES=64*1024;
async function firstChunkHash(file,chunkSize,version=3){
  // Recognition only, NOT a content digest. v3 samples first, middle and last
  // blocks to reject most accidental file substitutions without an 8 MiB hash
  // on the browser main thread; bytes read are bounded to 192 KiB.
  if(version===3){
    const width=Math.min(file.size,UPLOAD_FINGERPRINT_BYTES);
    const offsets=[0,Math.floor((file.size-width)/2),file.size-width];
    let a=0x811c9dc5,b=0x9e3779b9;
    for(const offset of [...new Set(offsets)]){
      // Include sample position so moving blocks cannot alias each other.
      for(let n=offset;n>0;n=Math.floor(n/256)){
        const byte=n%256;
        a=Math.imul(a^byte,0x01000193);
        b=Math.imul(b^byte,0x85ebca6b);
      }
      const bytes=new Uint8Array(await file.slice(offset,offset+width).arrayBuffer());
      for(const byte of bytes){
        a=Math.imul(a^byte,0x01000193);
        b=Math.imul(b^byte,0x85ebca6b);
      }
      await new Promise(resolve=>setTimeout(resolve,0));
    }
    return [a,b].map(value=>(value>>>0).toString(16).padStart(8,"0")).join("");
  }
  if(version===2){
    // Existing v2 IndexedDB records used only the first 64 KiB.
    const bytes=new Uint8Array(await file.slice(0,Math.min(file.size,UPLOAD_FINGERPRINT_BYTES)).arrayBuffer());
    let a=0x811c9dc5,b=0x9e3779b9;
    for(const byte of bytes){
      a=Math.imul(a^byte,0x01000193);
      b=Math.imul(b^byte,0x85ebca6b);
    }
    return [a,b].map(value=>(value>>>0).toString(16).padStart(8,"0")).join("");
  }
  // Legacy v1 FNV-1a 64 over the full negotiated chunk. Yield for UI health.
  // Corrupt/stale IndexedDB records must never trigger an unbounded legacy hash.
  const count=Math.min(file.size,chunkSize,8*1024*1024);
  let hash=0xcbf29ce484222325n;
  for(let offset=0;offset<count;offset+=16*1024){
    const bytes=new Uint8Array(await file.slice(offset,Math.min(count,offset+16*1024)).arrayBuffer());
    for(const byte of bytes)hash=BigInt.asUintN(64,(hash^BigInt(byte))*0x100000001b3n);
    await new Promise(resolve=>setTimeout(resolve,0));
  }
  return hash.toString(16).padStart(16,"0");
}
function warmQuickCastIdentity(file,session){
  // Purely local, bounded work while the target is being checked/confirmed.
  // No cache probe or upload request is sent until the user agrees.
  const fingerprint=firstChunkHash(file,MAX_UPLOAD_CHUNK_BYTES);
  // A declined target must not leave an unhandled rejection; admission
  // still awaits the original promise and reports any actual read error.
  void fingerprint.catch(()=>{});
  const key=scQuickKey(file,{timeoutMs:SC_PROBE_BUDGET_MS});
  return {file,session,fingerprint,key};
}
// Top-level MP4 box headers only (#7784): at most 64 small reads, never the media payload.
async function walkMp4Boxes(file){
  if(!/\.(mp4|m4v|mov)$/i.test(file.name)||!Number.isSafeInteger(file.size)||file.size<=8)return null;
  const boxes=[];let offset=0;
  while(offset<file.size&&boxes.length<64){
    const head=new DataView(await file.slice(offset,offset+16).arrayBuffer());
    if(head.byteLength<8)return null;
    let size=head.getUint32(0),headerSize=8;
    const kind=String.fromCharCode(head.getUint8(4),head.getUint8(5),head.getUint8(6),head.getUint8(7));
    if(size===0)size=file.size-offset;
    else if(size===1){
      if(head.byteLength<16||head.getUint32(8)>0x1fffff)return null;
      size=head.getUint32(8)*0x100000000+head.getUint32(12);headerSize=16;
    }
    if(kind==="uuid")headerSize+=16;
    if(size<headerSize||size>file.size-offset)return null;
    boxes.push([kind,offset,size]);offset+=size;
  }
  return offset===file.size?boxes:null;
}
// Bounded: a slow read must never delay admission; the page then just omits the map.
// The walk starts alongside the fingerprint and cache probe; only the wait is capped after them.
function startMp4Boxes(file){return walkMp4Boxes(file).catch(()=>null)}
function mp4BoxesWithin(walk,ms){
  return Promise.race([walk,new Promise(resolve=>setTimeout(resolve,ms,null))]);
}
async function prepareUploadAdmission(file,session,quick,warm=null){
  // Optional metadata must never be on the transfer critical path.
  // Keep the existing pick-time probe and send its value if ready.
  const lengthProbe=lengthFor(file);
  let duration=null;
  void lengthProbe.then(value=>{duration=value},()=>{});
  const prepared=quick&&warm?.file===file&&warm.session===session?warm:null;
  const [fingerprint,hit]=await Promise.all([
    prepared?.fingerprint??firstChunkHash(file,MAX_UPLOAD_CHUNK_BYTES),
    probeAlreadyHave(file,session,quick,prepared?.key)
  ]);
  return {fingerprint,hit,duration};
}
async function matchesPendingFile(file,upload){
  return file.name===upload.name&&file.size===upload.size&&file.lastModified===upload.lastModified
    &&await firstChunkHash(file,upload.chunkSize,upload.hashVersion||1)===upload.hash;
}
// Real host-ingest stages. Mesh forwarding is not claimed until #569 supplies a route.
const TRANSFER_STAGES=["choose","prepare","transfer","verify","deliver"];
let pauseRequested=false;
let transferSample=null;
const TRANSFER_STALL_SECONDS=4;
// Live transfer line (#570): elapsed, smoothed MB/s, bytes, ETA only when the rate and total are known.
// Unknown stays "—" (never 0 MB/s) and an unknown total is said so rather than faked.
function transferLine(received,total,rate,elapsed){
  const known=Number.isFinite(received)&&received>=0,sized=Number.isFinite(total)&&total>0&&known&&received<=total;
  const rated=Number.isFinite(rate)&&rate>0;
  const parts=[Number.isFinite(elapsed)&&elapsed>=0?clock(elapsed)+" elapsed":"",
    (rated?(rate/1048576).toFixed(1):"—")+" MiB/s",
    !known?"Waiting for progress":sized?fileUnits(received)+" / "+fileUnits(total):fileUnits(received)+" so far (total unknown)"];
  if(rated&&sized&&received<total)parts.push("about "+clock((total-received)/rate)+" left");
  return parts.filter(Boolean).join(" · ");
}
// Client-side meter for rows the host does not time: a 1 s window, smoothed, reset if bytes go backwards.
function meterTransfer(id,received,now){
  let m=transferMeters.get(id);
  if(!m||received<m.base){m={first:now,at:now,base:received,rate:null};transferMeters.set(id,m)}
  else if(now-m.at>=1000){const inst=(received-m.base)*1000/(now-m.at);m.rate=m.rate===null?inst:0.5*inst+0.5*m.rate;m.at=now;m.base=received}
  return{rate:m.rate,elapsed:(now-m.first)/1000};
}
function fileUnits(bytes){
  if(!Number.isFinite(bytes)||bytes<0)return "—";
  if(bytes<1024)return Math.floor(bytes)+" B";
  const units=["KiB","MiB","GiB","TiB"];
  let size=bytes,index=-1;
  do{size/=1024;index++}while(size>=1023.5&&index<units.length-1);
  return size.toFixed(size<10?1:0)+" "+units[index];
}
function transferView(phase,received=0,total=0,note="",queueOnly=$("uploadQueue").checked){
  localUploadProgress(phase,received,total,note,pendingUpload?.roomTransferId);
  const stage=TRANSFER_STAGES.includes(phase)?phase:"choose";
  const index=TRANSFER_STAGES.indexOf(stage);
  for(const item of ($("transferSteps")?.children||[])){
    const offset=TRANSFER_STAGES.indexOf(item.dataset.stage);
    item.classList.toggle("done",offset<index);
    item.classList.toggle("active",offset===index);
    if(offset===index)item.setAttribute("aria-current","step");
    else item.removeAttribute("aria-current");
  }
  const valid=Number.isSafeInteger(total)&&total>0&&Number.isSafeInteger(received)&&received>=0&&received<=total;
  const pct=valid?Math.floor(received*100/total):0;
  $("uploadProgress").max=valid?total:1;
  $("uploadProgress").value=valid?received:0;
  $("transferPercent").textContent=valid?pct+"%":"—";
  $("transferBytes").textContent=valid?fileUnits(received)+" of "+fileUnits(total):"No file selected";
  $("transferDestination").textContent=queueOnly?"Up Next":
    batchCastTargetName?batchCastTargetName+" (requested; playback unconfirmed)":"TV or speaker (pending)";
  const names={choose:"Choose media",prepare:"Preparing private transfer",transfer:"Sending to the SmoothCast computer",verify:"Checking received media",deliver:"Submitting to shared room"};
  $("transferStage").textContent=names[stage]+(note?" · "+note:"");
  if(stage==="transfer"&&valid){
    const now=performance.now();
    if(!transferSample||received<transferSample.received||transferSample.total!==total)
      transferSample={at:now,received,total,rate:0};
    const elapsed=(now-transferSample.at)/1000,delta=received-transferSample.received;
    if(elapsed>=0.5&&delta>0){
      const instant=delta/elapsed;
      transferSample.rate=transferSample.rate?transferSample.rate*0.65+instant*0.35:instant;
      transferSample.at=now;transferSample.received=received;transferSample.stalled=false;
    }else if(elapsed>=TRANSFER_STALL_SECONDS&&delta===0){
      // No bytes for several seconds (paused, offline, slow retry): drop the old rate rather than
      // advertise it, and restart the window so resumed progress is not averaged over the silence.
      transferSample.rate=0;transferSample.at=now;transferSample.stalled=true;
    }
    const rate=transferSample.rate;
    $("transferRate").textContent=rate>0?fileUnits(rate)+"/s":transferSample.stalled?"Waiting for data…":"Measuring speed…";
    const seconds=rate>0?(total-received)/rate:Infinity;
    $("transferEta").textContent=received===total?"Bytes received":Number.isFinite(seconds)&&seconds<86400
      ?"About "+(seconds<60?Math.max(1,Math.ceil(seconds))+" sec":Math.ceil(seconds/60)+" min")+" remaining":"ETA calculating…";
  }else{
    if(stage==="choose"||stage==="prepare")transferSample=null;
    $("transferRate").textContent="—";
    $("transferEta").textContent=stage==="verify"?"Checking…":stage==="deliver"?"Awaiting result":"—";
  }
}
const MAX_UPLOAD_CHUNK_BYTES=8*1024*1024;
const MIN_UPLOAD_CHUNK_BYTES=256*1024;
const DEFAULT_UPLOAD_CHUNK_BYTES=1024*1024;
const UPLOAD_CHUNK_TARGET_MS=750;
function uploadDeviceChunkLimit(serverLimit=MAX_UPLOAD_CHUNK_BYTES,deviceMemory){
  if(!validUploadChunkSize(serverLimit))serverLimit=MAX_UPLOAD_CHUNK_BYTES;
  const memory=arguments.length>1?deviceMemory:
    (typeof navigator!=="undefined"?navigator.deviceMemory:undefined);
  const memoryLimit=Number.isFinite(memory)&&memory>0
    ?Math.floor(memory*1024*1024):DEFAULT_UPLOAD_CHUNK_BYTES;
  const limit=Math.min(MAX_UPLOAD_CHUNK_BYTES,serverLimit);
  return Math.max(Math.min(MIN_UPLOAD_CHUNK_BYTES,limit),Math.min(limit,memoryLimit));
}
function initialUploadChunkSize(serverLimit=MAX_UPLOAD_CHUNK_BYTES,preferred=DEFAULT_UPLOAD_CHUNK_BYTES){
  const limit=uploadDeviceChunkLimit(serverLimit);
  const minimum=Math.min(MIN_UPLOAD_CHUNK_BYTES,limit);
  const start=validUploadChunkSize(preferred)?preferred:DEFAULT_UPLOAD_CHUNK_BYTES;
  return Math.max(minimum,Math.min(limit,start));
}
function nextUploadChunkSize(current,bytes,elapsedMs,serverLimit=MAX_UPLOAD_CHUNK_BYTES,deviceMemory){
  const limit=uploadDeviceChunkLimit(serverLimit,deviceMemory);
  const minimum=Math.min(MIN_UPLOAD_CHUNK_BYTES,limit);
  if(!validUploadChunkSize(current)||!Number.isFinite(bytes)||bytes<=0||
    !Number.isFinite(elapsedMs)||elapsedMs<=0)return Math.max(minimum,
      Math.min(limit,validUploadChunkSize(current)?current:DEFAULT_UPLOAD_CHUNK_BYTES));
  const target=Math.round((bytes/elapsedMs*UPLOAD_CHUNK_TARGET_MS)/(64*1024))*64*1024;
  const lower=Math.max(minimum,Math.floor(current/2));
  const upper=Math.min(limit,Math.ceil(current*1.5));
  return Math.max(lower,Math.min(upper,Math.max(minimum,Math.min(limit,target))));
}
function validUploadChunkSize(size){
  return Number.isSafeInteger(size)&&size>0&&size<=MAX_UPLOAD_CHUNK_BYTES;
}
function validUploadProgress(value,size){
  return Number.isSafeInteger(size)&&size>0&&size<=Number.MAX_SAFE_INTEGER
    &&Number.isSafeInteger(value)&&value>=0&&value<=size;
}
function validSavedUpload(record){
  return record&&typeof record.id==="string"&&/^[A-Za-z0-9_-]{32}$/.test(record.id)
    &&typeof record.name==="string"&&record.name.length>0
    &&validUploadChunkSize(record.chunkSize)
    &&validUploadProgress(record.received,record.size);
}
async function clearPendingUpload(){
  const id=pendingUpload?.id;
  pendingUpload=null;
  if(id)await uploadStorage("readwrite",store=>store.delete(id));
}
function savedUploadMatchesStatus(record,state){
  const name=record.name.trim().normalize("NFC").replace(/\\/g,"/").split("/").pop();
  return !!state&&state.id===record.id&&state.name===name&&state.size===record.size
    &&validUploadProgress(state.received,record.size);
}
function savedUploadReceipt(record,state){
  return savedUploadMatchesStatus(record,state)&&state.received===record.size
    &&state.committed===record.size&&state.complete===true&&state.receipt_saved===true
    &&state.dispatch_state==="accepted";
}
async function recoverFullQueueUpload(record,state,session){
  // Do not replay a cast or trust a browser-supplied intent. Old servers
  // without durable receipts cannot qualify this automatic recovery.
  if(!savedUploadMatchesStatus(record,state)||state.received!==record.size
    ||state.queue_only!==true||state.ready_to_cast!==false
    ||typeof state.receipt_saved!=="boolean")return null;
  if(!session||csrf!==session)throw Error("Room access changed");
  const path="/api/uploads/"+record.id;
  await completeUpload(path,true,{"Content-Type":"application/json"},session);
  if(csrf!==session)throw Error("Room access changed");
  const confirmed=await uploadRequest("GET",path);
  if(csrf!==session||!savedUploadReceipt(record,confirmed)||confirmed.queue_only!==true)
    throw Error("Durable queue receipt not confirmed");
  return confirmed;
}
async function restoreUpload(){
  if(uploading||!csrf)return;
  const session=csrf;
  uploading=true;
  updateUploadControls();
  try{
    const records=await uploadStorage("readonly",store=>store.getAll());
    // IndexedDB is client-controlled and may contain stale/malformed entries.
    // Validate *before* sorting; a null entry must never crash room restoration.
    const candidates=Array.isArray(records)?records.filter(validSavedUpload):[];
    const started=record=>Number.isSafeInteger(record.started)&&record.started>=0?record.started:0;
    candidates.sort((a,b)=>started(b)-started(a));
    for(const record of candidates){
      if(csrf!==session)return;
      try{
        let state=await uploadRequest("GET","/api/uploads/"+record.id);
        if(csrf!==session)return;
        if(!savedUploadMatchesStatus(record,state)){
          showError("uploadStatus","Saved upload progress is invalid. Reload to check it again.");
          return;
        }
        if(!savedUploadReceipt(record,state)&&state.received===record.size
          &&state.queue_only===true&&state.ready_to_cast===false&&typeof state.receipt_saved==="boolean"){
          transferView("verify",record.size,record.size,"Finishing saved transfer",true);
          try{
            state=await recoverFullQueueUpload(record,state,session);
          }catch(error){
            if(csrf===session&&!stalePage){
              monitorText("transferOperation","Delivery confirmation pending");
              transferEvent("Saved bytes retained; queue receipt still unconfirmed");
              showError("uploadStatus","All bytes received. Queue delivery is not confirmed yet. Reconnect to retry; keep the original file.");
            }
            return; // Preserve the IndexedDB handle even if the reply was lost.
          }
          if(csrf!==session)return;
        }
        if(savedUploadReceipt(record,state)){
          monitorText("transferFileName",record.name);
          monitorText("transferDelivery",state.queue_only?"Queue addition previously accepted":"Playback request previously accepted");
          transferView("deliver",record.size,record.size,"Recovered saved delivery receipt",state.queue_only);
          monitorText("transferOperation","Verified media saved");
          $("transferEta").textContent="Receipt recovered";
          showError("uploadStatus",state.queue_only?"Upload safely saved; queue addition previously accepted.":"Upload safely saved; playback request previously accepted. Check Now Playing.");
          transferEvent("Recovered saved delivery receipt after reconnect");
          await uploadStorage("readwrite",store=>store.delete(record.id));
          void refresh();
          continue;
        }
        const serverLimit=validUploadChunkSize(state.chunk_size)?state.chunk_size:MAX_UPLOAD_CHUNK_BYTES;
        pendingUpload={...record,chunkSize:initialUploadChunkSize(serverLimit,record.chunkSize),
          received:state.received,queueOnly:state.queue_only??record.queueOnly,roomTransferId:state.room_transfer_id};
        setLocalUploads([{name:record.name,size:record.size}]);
        monitorText("transferFileName",record.name);
        monitorText("transferDelivery",pendingUpload.queueOnly?"Up Next requested":"Play now requested");
        transferEvent("Interrupted upload found; choose the original file to resume");
        $("uploadQueue").checked=pendingUpload.queueOnly;
        transferView("transfer",state.received,record.size,"Resumable");
        showError("uploadStatus",`Choose ${record.name} again to resume from ${state.received} bytes.`);
        return;
      }catch(error){
        if(error.status===404){
          // A different node may still own the durable bytes or receipt.
          if(csrf===session&&!stalePage)showError("uploadStatus","A saved upload is unavailable on this node. Reconnect to check it again.");
          continue;
        }
        // Avoid exposing stored filenames until the current cookie has been checked.
        if(csrf===session&&!stalePage)showError("uploadStatus","Could not check for interrupted uploads. Reload to try again.");
        return;
      }
    }
  }finally{
    // Recovery did not start this tab's upload batch. In particular, an
    // empty scan must not clear another tab's announced files on the host.
    finishUpload(false);
  }
}
function updateUploadControls(){
  const files=batchFiles?batchFiles.slice(batchIndex):Array.from($("videoFile").files);
  const file=files[0],audio=files.length>0&&files.every(item=>/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif|wma|oga|mka)$/i.test(item.name));
  const invalid=files.find(item=>!Number.isSafeInteger(item.size)||item.size<=0||!/\.(mp4|m4v|mkv|mov|avi|webm|ts|mpeg|mpg|wmv|m2ts|mts|vob|flv|ogv|3gp|3g2|mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif|wma|oga|mka)$/i.test(item.name));
  const target=typeof shortcutState!=="undefined"?shortcutState?.receiver:null;
  // Audio is always queued per file, but a mixed selection may still request
  // playback of video. Never overwrite a locked batch's requested intent.
  if(audio&&!batchFiles&&!pendingUpload)$("uploadQueue").checked=true;
  const resumeLabel=pendingUpload&&(pendingUpload.received===pendingUpload.size
    ?"Retry queue / playback request":`Resume ${pendingUpload.name} (${Math.floor(pendingUpload.received*100/pendingUpload.size)}%)`);
  const card=$("uploadCard");if(card?.dataset)card.dataset.review=files.length||pendingUpload||batchFiles||uploading?"active":"idle";
  const summary=$("uploadSelectionSummary");
  if(summary){
    summary.textContent=invalid?("Cannot add "+invalid.name+": "+(invalid.size<=0?"the file is empty.":"choose a supported video or audio file.")+" Select files again; nothing has been sent."):files.length?files.length+" file"+(files.length===1?"":"s")+" selected · "+
      (typeof fileUnits==="function"?fileUnits(files.reduce((sum,item)=>sum+item.size,0)):"")+
      (audio||$("uploadQueue").checked?" · Add to Up Next":" · Play video on "+(target||"the selected TV or speaker (not yet confirmed)")+"; audio joins Up Next")+(files.length===1?" · "+file.name:""):
      pendingUpload?"Choose the original file to resume.":"No files selected. Choose a video or audio file to begin.";
  }
  $("uploadButton").disabled=uploading||!file||!!invalid;
  $("uploadButton").textContent=resumeLabel||(batchFiles?"Continue upload batch":($("uploadQueue").checked?"Upload and add":"Upload and cast"));
  $("videoFile").disabled=uploading||!!batchFiles;
  $("videoFile").multiple=!pendingUpload||!!batchFiles;
  $("uploadQueue").disabled=uploading||!!batchFiles||!!pendingUpload||!!audio;
  const clear=$("clearUploadSelection");
  if(clear)clear.hidden=clear.disabled=!!(uploading||pendingUpload||batchFiles||!files.length);
  const destination=$("transferDestination");
  if(destination&&file&&!uploading&&!pendingUpload&&!batchFiles)destination.textContent=$("uploadQueue").checked||audio?"Up Next":target?target+" (requested)":"TV or speaker (pending)";
  const pause=$("pauseUpload");if(pause){pause.hidden=!uploading||!pendingUpload;pause.disabled=cancelUpload;}
  $("cancelUpload").hidden=!pendingUpload&&!batchFiles;
  $("cancelUpload").disabled=cancelUpload;
}
let batchCastTarget=null,batchCastTargetName=null,quickCastIntent=false;
// A native confirm() can be suppressed by the browser (after a file picker, inside an
// installed web app, or once its "don't ask again" box is ticked). It then answers "no"
// without appearing, and Cast Now silently became a plain upload (#5510). Ask in the page.
function castConfirmDialog(){
  if(typeof document==="undefined"||typeof HTMLDialogElement==="undefined"||!document.body)return null;
  let dialog=document.getElementById("castConfirm");
  if(dialog)return dialog;
  const make=(tag,id,text)=>{const node=document.createElement(tag);node.id=id;if(text)node.textContent=text;return node};
  dialog=make("dialog","castConfirm");
  dialog.setAttribute("aria-labelledby","castConfirmHeading");
  dialog.setAttribute("aria-describedby","castConfirmDetail");
  const form=document.createElement("form"),actions=document.createElement("div");
  form.method="dialog";actions.className="actions";
  const yes=make("button","castConfirmYes","Cast now"),no=make("button","castConfirmNo","Not now");
  yes.value="cast";yes.className="primary-action";no.value="";no.className="secondary";
  actions.append(yes,no);
  form.append(make("h2","castConfirmHeading"),make("p","castConfirmDetail"),actions);
  dialog.append(form);
  document.body.append(dialog);
  return dialog;
}
// Resolves true only when the guest pressed "Cast now" for this exact question.
function askCast(receiver,detail){
  const question="Cast to "+receiver+"?",dialog=castConfirmDialog();
  if(!dialog||typeof dialog.showModal!=="function")
    return Promise.resolve(!!window.confirm(question+(detail?" "+detail:"")));
  if(dialog.open)return Promise.resolve(false);
  $("castConfirmHeading").textContent=question;
  $("castConfirmDetail").textContent=detail||"";
  return new Promise(resolve=>{
    dialog.returnValue="";
    dialog.addEventListener("close",()=>resolve(dialog.returnValue==="cast"),{once:true});
    dialog.showModal();
    $("castConfirmYes").focus();
  });
}
// The guest stays on Live after Cast Now, so every transfer status line is repeated
// there, next to Now Playing, until the TV or speaker takes over (#5510).
let quickCastFlow=false,quickCastLiveTimer=0,quickCastTarget="";
function quickCastLive(text){
  if(typeof document==="undefined"||!document.body)return;
  let node=document.getElementById("quickCastLive");
  if(!node){
    const anchor=document.getElementById("quickCastStatus");
    if(!anchor||typeof anchor.insertAdjacentElement!=="function")return;
    node=document.createElement("p");
    node.id="quickCastLive";
    node.setAttribute("role","status");
    node.setAttribute("aria-live","polite");
    anchor.insertAdjacentElement("afterend",node);
  }
  if(node.textContent!==(text||""))node.textContent=text||"";
  node.hidden=!text;
}
function quickCastLiveCopy(){
  const text=($("uploadStatus")?.textContent||"").trim();
  return text?(quickCastTarget?"Casting to "+quickCastTarget+" · ":"")+text:"";
}
function beginQuickCastFlow(){
  clearTimeout(quickCastLiveTimer);
  quickCastFlow=true;quickCastTarget="";
  quickCastLive("Choose one video to cast.");
}
function endQuickCastFlow(keepFor){
  if(!quickCastFlow)return;
  quickCastFlow=false;
  clearTimeout(quickCastLiveTimer);
  // The observer runs after this task, so copy the closing line (the outcome) now.
  quickCastLive(keepFor>0?quickCastLiveCopy():"");
  quickCastTarget="";
  if(keepFor>0)quickCastLiveTimer=setTimeout(()=>quickCastLive(""),keepFor);
}
if(typeof MutationObserver!=="undefined"&&typeof document!=="undefined"&&document.getElementById?.("uploadStatus"))
  new MutationObserver(()=>{if(quickCastFlow)quickCastLive(quickCastLiveCopy())})
    .observe(document.getElementById("uploadStatus"),{childList:true,characterData:true,subtree:true});
function chooseQueueUpload(){
  if(uploading||pendingUpload||batchFiles){
    showError("uploadStatus","Finish or cancel your existing transfer first.");
    return false;
  }
  // Only an accepted queue choice may clear the unstarted cast intent.
  endQuickCastFlow(0);
  quickCastIntent=false;
  $("uploadQueue").checked=true;
  updateUploadControls();
  $("videoFile").focus({preventScroll:true});
  return true;
}
$("homeUpload").addEventListener("click",event=>{if(!chooseQueueUpload())event.preventDefault();else if(!$("videoFile").files?.length)$("videoFile").click?.()});
$("queueAddNext")?.addEventListener("click",event=>{closeQueueAddDialog();if(!chooseQueueUpload())event.preventDefault();else if(!$("videoFile").files?.length)$("videoFile").click()});
function recoverUnstartedCast(error){
  // A target fence can fail after confirmation but before the first upload
  // is created. Retain the file input, discard only the obsolete cast intent.
  if(error.status!==409||error.code==="client_reload_required"||pendingUpload||
      !batchFiles||batchIndex!==0||batchQueueOnly||!batchCastTarget)return false;
  batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;batchCastTarget=null;batchCastTargetName=null;
  return true;
}
$("uploadCastNow").addEventListener("click",()=>{
  if(uploading||pendingUpload||batchFiles){location.hash="#uploadCard";showError("uploadStatus","Finish or cancel your existing transfer first.");return}
  quickCastIntent=true;
  beginQuickCastFlow();  // stay on Live: the question and all progress appear here
  $("videoFile").click();
});
$("videoFile").addEventListener("cancel",()=>{quickCastIntent=false;endQuickCastFlow(0);});
function resetUploadBatch(){
  batchCastTarget=null;batchCastTargetName=null;quickCastIntent=false;
  resetTransferMonitor();
  pendingUpload=null;
  batchFiles=null;
  batchIndex=0;
  $("videoFile").value="";
  transferView("choose");
  showError("uploadStatus","");
  updateUploadControls();
}
function clearUploadSelection(){
  const picker=$("videoFile");
  if(uploading||pendingUpload||batchFiles||!picker.files.length)return;
  // A draft is local only: no upload cancellation, queue edit or link reset.
  quickCastIntent=false;
  endQuickCastFlow(0);
  picker.value="";
  $("uploadQueue").checked=true;
  setLocalUploads([]);
  transferView("choose");
  showError("uploadStatus","");
  updateUploadControls();
  const feedback=$("queueFeedback");
  if(feedback)feedback.textContent="File selection cleared. Nothing was sent.";
  const opener=$("openUploadEntry");
  if(opener&&!opener.disabled)opener.focus({preventScroll:true});
  else $("updateBtn")?.focus({preventScroll:true});
}
$("clearUploadSelection")?.addEventListener("click",clearUploadSelection);
function announceBatch(files,from){
  // Best effort: lets everyone in the room see the whole batch before each file starts.
  if(!csrf)return;
  const rest=(files||[]).slice(from).map((f,i)=>({name:f.name,size:f.size,queue:batchQueueOnly||from+i>0}));
  // Announcements must never replace the live chunk's cancellation handle
  // or overwrite its diagnostic monitor.
  const controller=new AbortController();
  const deadline=setTimeout(()=>controller.abort(),5000);
  fetch("/api/uploads/announce",{
    method:"POST",credentials:"same-origin",cache:"no-store",
    headers:{"X-CSRF-Token":csrf,...clientHeaders,"Content-Type":"application/json"},
    body:JSON.stringify({files:rest}),signal:controller.signal
  }).catch(()=>{}).finally(()=>clearTimeout(deadline));
}
function finishUpload(clearAnnouncement=true){
  uploading=false;
  endQuickCastFlow(pendingUpload||batchFiles?0:30000);
  if(clearAnnouncement&&!batchFiles&&csrf)announceBatch([],0);
  cancelUpload=false;
  if(csrf)updateUploadControls();
  else{
    resetUploadBatch();
    loginButton.disabled=false;
  }
}
async function discardUpload(){
  if(pendingUpload){
    try{await uploadRequest("DELETE","/api/uploads/"+pendingUpload.id)}
    catch(error){if(error.status!==404)throw error}
    await clearPendingUpload();
  }
  batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;
  batchCastTarget=null;batchCastTargetName=null;
  $("videoFile").value="";
  transferView("choose");
  monitorText("transferOperation","Cancelled");
  monitorText("transferDelivery","Not submitted");
  transferEvent("Upload cancelled");
  showError("uploadStatus","Upload cancelled");
}
$("uploadButton").addEventListener("click",async()=>{
  if(uploading)return;
  updateUploadControls();if($("uploadButton").disabled)return;
  const selected=Array.from($("videoFile").files);
  if(!batchFiles&&!selected.length)return;
  const session=csrf,json={"Content-Type":"application/json"};
  let warmIdentity=null;
  if(!pendingUpload&&!batchFiles)resetTransferMonitor();
  uploading=true;
  cancelUpload=false;
  pauseRequested=false;
  updateUploadControls();
  try{
    if(!batchFiles){
      if(pendingUpload&&(selected.length!==1||!await matchesPendingFile(selected[0],pendingUpload))){
        $("videoFile").value="";
        showError("uploadStatus",`This file does not match the original. Choose ${pendingUpload.name} to resume.`);
        return;
      }
      if(cancelUpload){await discardUpload();return}
      if(!session||csrf!==session)return;
      const queueIntent=pendingUpload?.queueOnly??$("uploadQueue").checked;
      if(!pendingUpload&&!queueIntent){
        if(quickCastFlow&&selected.length===1)warmIdentity=warmQuickCastIdentity(selected[0],session);
        showError("uploadStatus","Checking the TV or speaker…");
        const target=await uploadRequest("POST","/api/uploads/target",JSON.stringify({}),json);
        if(!session||csrf!==session||cancelUpload)return;
        if(typeof target.receiver!=="string"||!target.receiver||!(/^[0-9a-f]{64}$/.test(target.target_id||"")))
          throw Error("No reachable casting target. Choose Add to Up Next instead.");
        const agreed=await askCast(target.receiver,(selected.length===1?selected[0].name+". ":"")+
          (target.active?"This replaces what is playing now.":"The upload starts straight away."));
        if(!session||csrf!==session||cancelUpload)return;
        if(!agreed){
          $("uploadQueue").checked=true;
          showError("uploadStatus","Not sent. Choose Upload and add to keep it in Up Next.");
          return;
        }
        batchCastTarget=target.target_id;
        batchCastTargetName=target.receiver;
        if(quickCastFlow)quickCastTarget=target.receiver;
      }
      batchFiles=selected;
      batchIndex=0;
      batchAdded=0;
      batchTotal=selected.length;
      batchQueueOnly=queueIntent;
      updateUploadControls();
      if(selected.length>1)announceBatch(selected,1);
    }
    while(batchIndex<batchFiles.length&&!cancelUpload){
      const file=batchFiles[batchIndex],audio=/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif|wma|oga|mka)$/i.test(file.name);
      let queueOnly=pendingUpload?.queueOnly??(audio||batchQueueOnly||batchIndex>0);
      monitorText("transferFileName",(batchIndex+1)+"/"+batchFiles.length+" · "+file.name);
      monitorText("transferDelivery",queueOnly?"Up Next requested":"Play now requested");
      monitorText("transferAck",pendingUpload?fileUnits(pendingUpload.received):"0 B");
      transferEvent((pendingUpload?"Resuming file ":"Preparing file ")+(batchIndex+1)+" of "+batchFiles.length+" · "+fileUnits(file.size));
      let state;
      if(pendingUpload){
        transferView("prepare",pendingUpload.received,file.size,"Resuming",queueOnly);
        showError("uploadStatus",`Checking ${file.name}…`);
        state=await uploadRequest("GET","/api/uploads/"+pendingUpload.id);
      }else{
        transferView("prepare",0,file.size,"File "+(batchIndex+1)+" of "+batchFiles.length,queueOnly);
        showError("uploadStatus",`Preparing ${batchIndex+1}/${batchFiles.length}: ${file.name}…`);
        // Ask first whether the host already holds this exact file (#4014).
        monitorText("transferOperation","Reading local file fingerprint");
        const mp4Walk=queueOnly?null:startMp4Boxes(file);
        const {fingerprint,hit,duration}=await prepareUploadAdmission(file,session,quickCastFlow&&!queueOnly,warmIdentity);
        warmIdentity=null;
        if(cancelUpload){await discardUpload();break}
        if(!session||csrf!==session)return;
        if(hit&&await redeemAlreadyHave(hit,queueOnly,session)){
          // Nothing sent: the house already holds these bytes (library, cache or mesh).
          const note="Already on the house library — "+(queueOnly?"added instantly":"playing instantly");
          monitorText("transferOperation","Already on the house library — nothing to send");
          monitorText("transferDelivery",queueOnly?"Added to Up Next":"Play requested — waiting for the TV or speaker");
          monitorText("transferAck",fileUnits(file.size));
          transferEvent(note+" ("+hit.tier+")");
          transferView("deliver",file.size,file.size,note,queueOnly);
          monitorText("transferStage",note);
          retireLocalUpload(batchIndex);
          batchIndex++;
          batchAdded++;
          showError("uploadStatus",note+".");
          void refresh();
          continue;
        }
        if(cancelUpload){await discardUpload();break}
        if(!session||csrf!==session)return;
        const mp4Boxes=queueOnly?null:await mp4BoxesWithin(mp4Walk,300);
        state=await uploadRequest("POST","/api/uploads",JSON.stringify({name:file.name,size:file.size,queue:queueOnly,cast_target:queueOnly?null:batchCastTarget,batch_index:batchIndex+1,batch_total:batchFiles.length,fingerprint,...(duration?{duration}:{}),...(mp4Boxes?{mp4_boxes:mp4Boxes}:{})}),json);
        if(typeof state.existing==="string"){
          // No bytes sent: the host cast or queued its stored copy.
          queueOnly=state.queue_only===true;
          const note=queueOnly?"Already on this computer, added to Up Next":"Already on this computer, casting now";
          monitorText("transferOperation","Already on this computer — nothing to send");
          monitorText("transferDelivery",queueOnly?"Added to Up Next":"Play requested — waiting for the TV or speaker");
          monitorText("transferAck",fileUnits(file.size));
          transferEvent(note);
          transferView("deliver",file.size,file.size,note,queueOnly);
          $("transferStage").textContent=note;
          retireLocalUpload(batchIndex);
          batchIndex++;
          batchAdded++;
          showError("uploadStatus",note+".");
          void refresh();
          continue;
        }
        const {id,chunk_size:serverLimit}=state;
        if(typeof id!=="string"||!/^[A-Za-z0-9_-]{32}$/.test(id)||!validUploadChunkSize(serverLimit))
          throw Error("Upload setup returned invalid transfer parameters. Reload and retry.");
        if(state.queue_only===true&&!queueOnly){
          queueOnly=true;
          transferEvent("Another upload has the Play now lane; this file will join Up Next");
          monitorText("transferDelivery","Up Next — another upload has priority");
        }
        const chunkSize=initialUploadChunkSize(serverLimit);
        pendingUpload={id,chunkSize,name:file.name,size:file.size,lastModified:file.lastModified,queueOnly,started:Date.now(),received:0,roomTransferId:state.room_transfer_id};
        updateUploadControls();
        const record={...pendingUpload,hashVersion:3,hash:fingerprint};
        await uploadStorage("readwrite",store=>store.put(record));
        transferEvent("Host reserved storage; chunk size "+fileUnits(chunkSize));
      }
      if(state.queue_only===true){queueOnly=true;pendingUpload.queueOnly=true;}
      if(state.room_transfer_id)pendingUpload.roomTransferId=state.room_transfer_id;
      const {id}=pendingUpload,path="/api/uploads/"+id;
      const serverLimit=validUploadChunkSize(state.chunk_size)?state.chunk_size:MAX_UPLOAD_CHUNK_BYTES;
      let chunkSize=initialUploadChunkSize(serverLimit,pendingUpload.chunkSize);
      pendingUpload.chunkSize=chunkSize;
      if(!validUploadChunkSize(chunkSize)||!validUploadProgress(state.received,file.size))
        throw Error("Upload progress is invalid. Reload and choose the file again.");
      casting=!queueOnly&&state.ready_to_cast===true&&state.early_cast_pending!==false;
      let earlyDeclined=!queueOnly&&state.early_cast_state==="declined";
      if(casting)monitorText("transferDelivery","Starting on the TV or speaker while the rest uploads");
      else if(earlyDeclined)monitorText("transferDelivery","Early playback unavailable — continuing the upload");
      transferView("transfer",state.received,file.size,"",queueOnly);
      pendingUpload.received=state.received;
      let milestone=Math.floor(state.received*4/file.size);
      // Early cast: serve the decoder's far-ahead reads (container index near EOF)
      // straight from this File while the sequential upload continues (#2303).
      let indexSource=null;
      let indexRetries=0;
      const serveIndex=receipt=>{
        if(indexSource||cancelUpload||!session||csrf!==session||receipt.queue_only===true||
           receipt.received>=file.size||typeof receipt.index_source!=="string"||
           !/^[A-Za-z0-9_-]{32}$/.test(receipt.index_source))return;
        const controller=indexSource=new AbortController();
        runBrowserRangeSource(file,receipt.index_source,controller.signal).catch(()=>{
          // Only an acknowledged receipt may restart a failed range worker.
          // A normal terminal reply (including revoked access) is not retried.
          if(indexSource===controller&&!controller.signal.aborted&&!cancelUpload&&csrf===session&&indexRetries<2){
            indexRetries++;indexSource=null;
            transferEvent("Decoder range interrupted; retrying on the next upload acknowledgement");
          }
        });
        transferEvent("Serving the file index to the decoder while uploading");
      };
      try{
      // Resume and lost-acknowledgement status receipts carry the same source.
      // Reconnect the decoder before waiting for another upload chunk.
      serveIndex(state);
      while(state.received<file.size&&!cancelUpload){
        const offset=state.received,end=Math.min(offset+chunkSize,file.size),started=performance.now();
        state=await sendChunk(path,file,offset,end);
        const elapsed=Math.max(1,performance.now()-started);
        if(!validUploadProgress(state.received,file.size)||state.received!==end)
          throw Error("The SmoothCast computer reported an unexpected position. Resume to check where the upload got to.");
        serveIndex(state);
        if(state.queue_only===true&&!queueOnly){
          queueOnly=true;pendingUpload.queueOnly=true;casting=false;
          const reason=state.queue_reason==="superseded_cast"?"A newer Cast Now request took priority":"Playback lane unavailable";
          transferEvent(reason+"; continuing this file into Up Next");
          monitorText("transferDelivery","Up Next — "+reason);
        }
        chunkSize=nextUploadChunkSize(chunkSize,end-offset,elapsed,serverLimit);
        pendingUpload.chunkSize=chunkSize;
        pendingUpload.received=state.received;
        transferView("transfer",state.received,file.size,"",queueOnly);
        // Append receipts signal a new scheduling edge; status receipts can
        // instead report the lasting requested/active/declined state.
        if(queueOnly){
          casting=false;earlyDeclined=false;
        }else if(state.early_cast_state==="active"||state.early_cast_pending===true||
                 (state.early_cast_state==="requested"&&state.early_cast_pending!==false)){
          if(!casting){
            monitorText("transferDelivery","Starting on the TV or speaker while the rest uploads");
            transferEvent("Early playback scheduled; continuing transfer");
          }
          casting=true;earlyDeclined=false;
        }else if(state.early_cast_state==="declined"){
          if(!earlyDeclined){
            monitorText("transferDelivery","Early playback unavailable — continuing the upload");
            transferEvent("Early playback declined; playback will be requested after upload");
          }
          casting=false;earlyDeclined=true;
        }else if(state.early_cast_pending===false||(casting&&state.early_cast_state==="idle")){
          casting=false;earlyDeclined=false;
          monitorText("transferDelivery","Waiting for a playback slot — continuing transfer");
          transferEvent("Early playback not started yet; continuing the upload");
        }
        const reached=Math.floor(state.received*4/file.size);
        if(reached>milestone){
          milestone=reached;
          transferEvent("Host acknowledged "+Math.floor(state.received*100/file.size)+"% · "+fileUnits(state.received));
        }
        const percent=Math.floor(state.received*100/file.size);
        // Say when the TV starts, not only how much has arrived (#5510).
        showError("uploadStatus",(casting?"Starting on the TV or speaker now; the rest is still uploading. ":"")+
          `${batchIndex+1}/${batchFiles.length} · ${file.name}: ${percent}% received by host`+
          (queueOnly||casting?"":earlyDeclined?". Playback will be requested when the upload finishes."
            :". It starts as soon as enough has arrived; some phone videos need the whole upload first."));
      }
      }finally{indexSource?.abort()}
      if(cancelUpload){await discardUpload();break}
      $("cancelUpload").disabled=true;
      transferView("verify",file.size,file.size,"",queueOnly);
      $("pauseUpload").hidden=true;
      const receipt=await completeUpload(path,queueOnly,json);
      if(receipt.queue_only===true)queueOnly=true;
      monitorText("transferOperation","Transfer complete");
      monitorText("transferDelivery",queueOnly?"Added to Up Next":"Play requested — waiting for the TV or speaker");
      monitorText("transferAck",fileUnits(file.size));
      transferEvent(queueOnly?"Host accepted queue addition":"Host accepted playback request; receiver confirmation is separate");
      transferView("deliver",file.size,file.size,queueOnly?"Queue request accepted":"Playback request submitted",queueOnly);
      for(const step of $("transferSteps").children){step.classList.add("done");step.classList.remove("active");step.removeAttribute("aria-current");}
      $("transferStage").textContent=queueOnly?"Added to shared Up Next":"Play requested — waiting for the TV or speaker";
      $("transferEta").textContent="Complete";
      retireLocalUpload(batchIndex);
      await clearPendingUpload();
      batchIndex++;
      batchAdded++;
      showError("uploadStatus",queueOnly?"Added to shared Up Next.":"Play requested; waiting for the TV or speaker to start.");
      // Do not wait for the entire batch to finish before observing its queue receipt.
      void refresh();
    }
    if(batchFiles&&batchIndex>=batchFiles.length){
      const count=batchAdded,total=batchTotal;
      batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;
      $("videoFile").value="";
      if(total>1)showError("uploadStatus",`${count} of ${total} file requests accepted by the host. See transfer activity for details.`);
      refresh();
    }
  }catch(error){
    if(!pauseRequested&&!cancelUpload){
      monitorText("transferOperation","Upload needs attention");
      transferEvent("Transfer paused by error: "+(error?.message||"Unknown upload failure"));
    }
    if(error.status===404){
      await clearPendingUpload();
      showError("uploadStatus",error.message+" Select the upload button to start this file again.");
    }else if(error.status===422||(error.status===413&&!pendingUpload)){
      retireLocalUpload(batchIndex);
      await clearPendingUpload();
      batchIndex++;
      if(batchFiles&&batchIndex>=batchFiles.length){
        batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;
        $("videoFile").value="";
        showError("uploadStatus",`${error.message} Choose another file to continue.`);
      }else showError("uploadStatus",`${error.message} Skipped this file; select Continue upload batch to add the rest.`);
    }else if(pauseRequested){
      monitorText("transferOperation","Paused");
      transferEvent("Paused; Resume carries on from the last saved point");
      if(pendingUpload)transferView("transfer",pendingUpload.received,pendingUpload.size,"Paused — Resume available",pendingUpload.queueOnly);
      showError("uploadStatus","Paused safely. Select Resume to carry on from where it stopped.");
    }else if(cancelUpload){
      try{await discardUpload()}catch(cancelError){showError("uploadStatus",cancelError.message)}
    }else if(recoverUnstartedCast(error)){
      monitorText("transferDelivery","Destination needs confirmation");
      transferView("choose");
      showError("uploadStatus",error.message+" Your files are still selected. Select Upload and cast to confirm again, or Add to Up Next.");
    }else if(error.status===409&&error.code!=="client_reload_required"&&!pendingUpload&&!batchFiles){
      showError("uploadStatus",error.message+" Retry when a TV or speaker is available, or select Add to Up Next.");
    }else {
      if(pendingUpload){
        const received=pendingUpload.received,total=pendingUpload.size,complete=received===total;
        transferView(complete?"verify":"transfer",received,total,complete?"Action not confirmed — retry available":"Paused — resume available",pendingUpload.queueOnly);
        showError("uploadStatus",error.message+(complete?" Select Retry queue / playback request.":" Select Resume to retry."));
      }else showError("uploadStatus",error.message+" Select Continue upload batch to retry.");
    }
  }
  finally{finishUpload()}
});
$("pauseUpload").addEventListener("click",()=>{
  if(!uploading||!pendingUpload||cancelUpload)return;
  // Abort only the current HTTP chunk; the durable server offset remains
  // authoritative, and Resume performs a fresh status GET before sending.
  pauseRequested=true;
  activeUploadController?.abort();
  $("pauseUpload").disabled=true;
  showError("uploadStatus","Transfer paused. Select Resume to continue from the saved position.");
});
"""
