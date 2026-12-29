"""Page script for the owner's single tracker box in Magnet settings.

Cleaning, the reasons a line is refused, the measured order of use.
Spliced into the settings script by ``magnet_settings_view``.
"""

SCRIPT = r"""function trackerDraft(){return $("magnetSettingTrackers").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean)}
function trackerCandidate(value){
  // Advisory syntax check. The host canonicalises and validates all URLs on save.
  if(typeof value!=="string"||!value||value.length>256||/[^\x21-\x7e]|[,\\%@?#\[\]]/.test(value))return null;
  const m=/^(https?|udp):\/\/([a-z0-9.-]+)(?::(\d{1,5}))?(\/[a-z0-9._/-]{0,64})?$/i.exec(value);
  if(!m)return null;
  const scheme=m[1].toLowerCase(),host=m[2].toLowerCase(),port=m[3]?Number(m[3]):null;
  if(!host.includes(".")||/\.(?:local|localhost|internal|lan|home|onion|i2p)$/.test(host)||
     (port!==null&&(port<1||port>65535))||(!port&&scheme==="udp")||(!m[4]&&scheme!=="udp"))return null;
  const show=port===null||(scheme==="https"&&port===443)||(scheme==="http"&&port===80)?"":":"+port;
  return scheme+"://"+host+show+(m[4]||"/announce");
}
function trackerProblem(value){
  // Why a line cannot be used, in plain words. Only called when trackerCandidate refused it.
  if(value.length>256)return "is longer than 256 characters";
  if(/^wss?:\/\//i.test(value))return "is a WebTorrent (ws) tracker; only http, https and udp are used";
  if(!/^[a-z][a-z0-9+.-]*:\/\//i.test(value))return "is not an address; it should start with https, http or udp, then a colon and two slashes";
  if(!/^(https?|udp):\/\//i.test(value))return "uses a scheme that is not http, https or udp";
  if(/@/.test(value))return "contains sign-in details, which are never sent to a tracker";
  if(/[?#]/.test(value))return "has parameters after the address; remove everything from the ? or #";
  if(/[^\x21-\x7e]|[,\\%\[\]]/.test(value))return "contains characters that are not allowed in a tracker address";
  const m=/^(https?|udp):\/\/([^\/:]+)(?::([^\/]*))?(\/.*)?$/i.exec(value);
  if(!m)return "is not a complete address";
  const host=m[2].toLowerCase();
  if(!host.includes(".")||/\.(?:local|localhost|internal|lan|home|onion|i2p)$/.test(host))return "is a private or local name; only public trackers are used";
  if(m[3]!==undefined&&(!/^\d{1,5}$/.test(m[3])||Number(m[3])<1||Number(m[3])>65535))return "has a port that is not a number from 1 to 65535";
  if(m[1].toLowerCase()==="udp"&&m[3]===undefined)return "is a UDP tracker without a port; add one, for example :6969";
  if(m[1].toLowerCase()!=="udp"&&!m[4])return "has no path; most trackers end in /announce";
  if(m[4]&&!/^\/[a-z0-9._\/-]{0,64}$/i.test(m[4]))return "has a path with characters that are not allowed, or longer than 64";
  return "is not a public tracker address";
}
function trackerTokens(text){
  // Everything pasted becomes candidate addresses: lines, commas, spaces, and the tr= entries of magnet links.
  const out=[];
  for(const [index,raw] of String(text).split(/\r?\n/).entries()){
    const line=raw.trim();
    if(!line||line.startsWith("#"))continue;
    for(const part of line.split(/[\s,;]+/).filter(Boolean)){
      if(/^magnet:\?/i.test(part)){
        let found=0;
        for(const pair of part.slice(part.indexOf("?")+1).split("&")){
          if(!/^tr(\.\d+)?=/i.test(pair))continue;
          let value=pair.slice(pair.indexOf("=")+1);
          try{value=decodeURIComponent(value.replace(/\+/g," "))}catch(_error){/* kept as typed; reported below */}
          out.push({line:index+1,text:value.trim()});found++;
        }
        if(!found)out.push({line:index+1,text:part.length>60?part.slice(0,57)+"…":part,reason:"is a magnet link with no trackers in it"});
      }else out.push({line:index+1,text:part});
    }
  }
  return out;
}
function tidyTrackers(text,limit){
  // entries: usable, canonical, first-seen order. lines: the same with unusable text kept in place.
  const entries=[],lines=[],problems=[],seen=new Set();let duplicates=0;
  for(const token of trackerTokens(text)){
    const url=token.reason?null:trackerCandidate(token.text);
    if(!url){problems.push({line:token.line,text:token.text,reason:token.reason||trackerProblem(token.text)});lines.push(token.text);continue}
    if(seen.has(url)){duplicates++;continue}
    seen.add(url);entries.push(url);lines.push(url);
  }
  return {entries,lines,problems,duplicates,over:Math.max(0,entries.length-limit)};
}
function mergeTrackerDraft(current, additions, limit){
  const entries=[],seen=new Set();
  for(const value of [...current,...additions]){
    const key=trackerCandidate(value);
    if(!key)return {error:"Invalid tracker format. Check the URL, scheme, path and port.",entries:current};
    if(!seen.has(key)){seen.add(key);entries.push(key)}
  }
  if(entries.length>limit)return {error:"Maximum "+limit+" distinct trackers. Remove an entry first.",entries:current};
  return {entries,error:null};
}
function mergeUpstreamTrackerDraft(text,additions,limit){
  const draft=tidyTrackers(text,limit);
  if(draft.problems.length||draft.over)return {error:"Fix invalid or excess draft entries before importing upstream trackers."};
  const upstream=mergeTrackerDraft([],additions,100);
  if(upstream.error)return {error:"Cached upstream tracker list is invalid. Refresh status and try again."};
  const existing=new Set(draft.entries),missing=upstream.entries.filter(url=>!existing.has(url));
  const selected=missing.slice(0,Math.max(0,limit-draft.entries.length));
  return {entries:[...draft.entries,...selected],added:selected.length,skipped:missing.length-selected.length,error:null};
}
function importUpstreamTrackers(values){
  const box=$("magnetSettingTrackers"),feedback=$("magnetTrackerFeedback");
  const merged=mergeUpstreamTrackerDraft(box.value,values,magnetTrackerLimit);
  if(merged.error){feedback.textContent=merged.error;return}
  if(merged.added)setTrackerDraft(merged.entries);
  let text=merged.added?merged.added+" upstream trackers added to draft.":"No new trackers added.";
  if(merged.skipped)text+=" "+merged.skipped+" not added: the "+magnetTrackerLimit+"-tracker limit is reached.";
  feedback.textContent=text+(merged.added?" Save magnet settings to apply.":"");
}
function trackerTestSummary(rows,since,running){
  const can=rows.filter(row=>row.measurable!==false),done=can.filter(row=>row.probed>0&&row.probed>=since).length;
  if(!can.length)return "None of these trackers can be measured from this computer. All are still used.";
  if(running)return "Still measuring: "+done+" of "+can.length+" so far. Press Refresh status in a moment.";
  if(done<can.length)return "Measured "+done+" of "+can.length+"; the rest were not reached. Press Save and test again to continue.";
  return "Measured "+done+" of "+can.length+" that can be measured. The order of use below follows the result.";
}
function setTrackerDraft(entries){
  $("magnetSettingTrackers").value=entries.join("\n");paintMagnetTrackers();
}
function trackerMeasureText(row){
  const when=row.probed?" · checked "+new Date(row.probed*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"}):"";
  if(row.health==="returning")return "Returning "+Number(row.peers).toLocaleString()+" peers · "+row.probe_ms+" ms"+when;
  if(row.health==="responding")return "Answering, no peers for the test torrent · "+row.probe_ms+" ms"+when;
  if(row.health==="silent")return "Not answering"+when;
  if(row.measurable===false)return row.url.startsWith("udp:")?"Used · UDP cannot be measured from this computer":row.url.startsWith("http:")?"Used · plain HTTP cannot be measured; only HTTPS can":"Used · this address has no page to measure";
  return "Not measured yet";
}
function paintMagnetTrackers(){
  const list=$("magnetTrackerRows"),count=$("magnetTrackerCount"),box=$("magnetSettingTrackers");if(!list||!count||!box)return;
  const tidy=tidyTrackers(box.value,magnetTrackerLimit);
  count.textContent=tidy.entries.length+" of "+magnetTrackerLimit;
  const problems=$("magnetTrackerProblems");problems.replaceChildren();
  for(const item of tidy.problems.slice(0,12)){
    const row=document.createElement("li");row.textContent="Line "+item.line+": "+item.text+" "+item.reason+".";problems.append(row);
  }
  if(tidy.problems.length>12){const row=document.createElement("li");row.textContent="…and "+(tidy.problems.length-12)+" more.";problems.append(row)}
  const saved=new Map(magnetOwnerReport.map(row=>[row.url,row]));
  const known=magnetOwnerReport.filter(row=>tidy.entries.includes(row.url)),fresh=tidy.entries.filter(url=>!saved.has(url));
  list.replaceChildren();
  for(const [i,row] of [...known,...fresh.map(url=>({url,pending:true}))].entries()){
    const item=document.createElement("li");item.className="tracker-row";
    const name=document.createElement("span");name.className="tracker-url";name.textContent=(i+1)+". "+row.url;
    const state=document.createElement("span");state.className="field-hint tracker-measure";
    state.textContent=row.pending?"Not saved yet":trackerMeasureText(row);
    if(!row.pending)state.dataset.health=row.health;
    item.append(name,state);list.append(item);
  }
  if(!tidy.entries.length){const row=document.createElement("li");row.textContent="No trackers of your own. DHT and the trackers an addon lists can still find peers.";list.append(row)}
  const measured=known.filter(row=>row.health==="returning"||row.health==="responding").length;
  $("magnetTrackerMeasured").textContent=known.length?measured+" of "+known.length+" answering":"";
}
function trackerDraftNote(){
  const tidy=tidyTrackers($("magnetSettingTrackers").value,magnetTrackerLimit),parts=[];
  if(tidy.problems.length)parts.push(tidy.problems.length+(tidy.problems.length===1?" line cannot be used; fix or delete it before saving":" lines cannot be used; fix or delete them before saving"));
  if(tidy.over)parts.push(tidy.over+" over the limit of "+magnetTrackerLimit);
  if(tidy.duplicates)parts.push(tidy.duplicates+(tidy.duplicates===1?" repeat will be merged":" repeats will be merged"));
  return parts.length?parts.join(" · ")+".":"Unsaved changes.";
}
function tidyTrackerBox(){
  const box=$("magnetSettingTrackers"),tidy=tidyTrackers(box.value,magnetTrackerLimit);
  box.value=tidy.lines.join("\n");paintMagnetTrackers();
  $("magnetTrackerFeedback").textContent=tidy.problems.length||tidy.over?trackerDraftNote():tidy.entries.length+" trackers, one per line"+(tidy.duplicates?" ("+tidy.duplicates+" repeats merged)":"")+". Save magnet settings to apply.";
}
function addMagnetTrackers(values,clearInput=false){
  const draft=trackerDraft(),merged=mergeTrackerDraft(draft,values,magnetTrackerLimit),feedback=$("magnetTrackerFeedback");
  if(merged.error){feedback.textContent=merged.error;return}
  setTrackerDraft(merged.entries);
  feedback.textContent=(merged.entries.length-draft.length>0?"Trackers added.":"No new trackers (duplicates removed).")+" Save magnet settings to apply.";
}
"""
