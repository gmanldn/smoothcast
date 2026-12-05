"""Bounded health history for reviewed magnet search sources; never a URL trust store."""
from __future__ import annotations

import math
from pathlib import Path
import time

import paths
import tracker_book
from store import Store

# Adapter identities survive a reviewed origin change. Never use a URL read
# from this file for a fetch. No search terms, guest identities or media names.
ORIGINS = {"archive": "https://archive.org", "webtorrent": "https://webtorrent.io"}
MAX_FAILURES = 8
MAX_HISTORY = 8
MAX_BACKOFF = 900


def _timestamp(value) -> float:
    if type(value) not in (int, float):
        return 0.0
    try:
        value = float(value)
    except OverflowError:
        return 0.0
    return value if math.isfinite(value) and value >= 0 else 0.0


def _row(value: object, origin: str) -> dict:
    old = value if isinstance(value, dict) else {}
    history = old.get("previous_origins")
    history = [v for v in history[-MAX_HISTORY:] if isinstance(v, str) and len(v) <= 256] if isinstance(history, list) else []
    previous = old.get("origin")
    if previous != origin:
        if isinstance(previous, str) and len(previous) <= 256:
            history = [v for v in history if v != previous] + [previous]
        old = {}  # old endpoint health never suppresses a newly reviewed origin
    failures = old.get("failures", 0)
    failures = min(MAX_FAILURES, max(0, failures)) if type(failures) is int else 0
    return {"origin": origin, "previous_origins": history[-MAX_HISTORY:],
            "last_attempt": _timestamp(old.get("last_attempt")),
            "last_success": _timestamp(old.get("last_success")),
            "last_failure": _timestamp(old.get("last_failure")),
            "failures": failures}


class Registry:
    """Advisory provider health; persistent history must never establish trust."""

    def __init__(self, path: Path | None = None, *, clock=time.time):
        self.store = Store(path if path is not None else paths.state_dir() / "magnet-sources.json")
        self.clock = clock

    def ready(self, provider: str) -> bool:
        origin = ORIGINS[provider]
        row = _row(self.store.read().get(provider), origin)
        failures = row["failures"]
        if not failures:
            return True
        delay = min(MAX_BACKOFF, 30 * 2**(failures - 1))
        elapsed = self.clock() - row["last_failure"]
        # A wall-clock reset must not disable a source indefinitely.
        return elapsed < 0 or elapsed >= delay

    def record(self, provider: str, *, success: bool) -> bool:
        origin = ORIGINS[provider]
        now = _timestamp(self.clock())

        def update(data):
            row = _row(data.get(provider), origin)
            row["last_attempt"] = now
            if success:
                row["last_success"] = now
                row["failures"] = 0
            else:
                row["last_failure"] = now
                row["failures"] = min(MAX_FAILURES, row["failures"] + 1)
            data[provider] = row

        return self.store.update(update)


# Owner configuration is distinct from advisory provider health. Only reviewed
# catalogue IDs are enabled here; user tracker URLs never become search URLs.
MAX_TRACKERS = 32
SETTINGS_MAX_BODY = 12 * 1024  # 32 canonical ASCII URLs of at most 256 bytes, plus JSON
MAX_RESULTS = 8
# Operator publishes this public endpoint; also present in ngosang's HTTPS list
# on 2026-12-02. Availability is not a qualification or an observed seed count.
# https://open.ftorrent.com/ and https://ngosang.github.io/trackerslist/
# Bundled HTTPS bootstrap subset from the published trackers_all_https.txt
# (ngosang/trackerslist, 2026-12-05). These are announce endpoints, not
# searchable catalogues or a promise of reachability. Owner choices survive.
RECOMMENDED_TRACKERS = (
    "https://open.ftorrent.com/announce",
    "https://tracker.aburaya.live/announce",
    "https://track3r.site/announce",
    "https://tracker.pmman.tech/announce",
    "https://tracker.nekomi.cn/announce",
    "https://004430.xyz/announce",
    "https://tracker.7471.top/announce",
    "https://tracker.zhuqiy.com/announce",
)
DEFAULT_POLICY = {"archive": True, "webtorrent": True, "dht": True,
                  "result_limit": MAX_RESULTS, "trackers": list(RECOMMENDED_TRACKERS)}


def validate_policy(value: object) -> dict:
    """Validate owner settings without network or DNS lookups."""
    if not isinstance(value, dict) or set(value) != set(DEFAULT_POLICY):
        raise ValueError("Supply all magnet discovery settings.")
    for key in ("archive", "webtorrent", "dht"):
        if type(value[key]) is not bool:
            raise ValueError("Catalogue and DHT settings must be on or off.")
    limit = value["result_limit"]
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError("Result limit must be between 1 and 8.")
    raw = value["trackers"]
    if not isinstance(raw, list) or len(raw) > MAX_TRACKERS:
        raise ValueError("Supply no more than 32 owner-entered announce trackers.")
    trackers = []
    for item in raw:
        canon = tracker_book.canonical(item)
        if canon is None:
            raise ValueError("Use public http, https or udp tracker announce URLs without credentials or parameters.")
        if canon not in trackers:
            trackers.append(canon)
    if not value["dht"] and not trackers:
        raise ValueError("Keep DHT on or configure at least one tracker.")
    return {**value, "trackers": trackers}


class Policy:
    def __init__(self, path: Path | None = None):
        self.store = Store(path if path is not None else paths.state_dir() / "magnet-discovery.json")

    def read(self) -> dict:
        raw = self.store.read()
        try:
            return validate_policy(raw)
        except ValueError:
            return {**DEFAULT_POLICY, "trackers": list(RECOMMENDED_TRACKERS)}

    def save(self, value: object) -> dict:
        clean = validate_policy(value)
        if not self.store.write(clean):
            raise OSError("Could not save magnet discovery settings.")
        return clean


def save_settings(body: object, *, policy: Policy | None = None, book=None) -> dict:
    """Validate and persist the host's magnet settings as one unit (#2143).

    Everything is validated before anything is written. The catalogue policy and the
    managed-tracker switch live in two files, so a failed second write restores the
    first: a 503 never leaves half the settings applied. Raises ``ValueError`` for bad
    input and ``OSError`` when nothing could be saved.
    """
    if not isinstance(body, dict):
        raise ValueError("Supply all magnet discovery settings.")
    body = dict(body)
    harvested = body.pop("use_harvested_trackers", None)
    if harvested is not None and type(harvested) is not bool:
        raise ValueError("Harvested trackers must be on or off.")
    clean = validate_policy(body)
    policy = policy if policy is not None else Policy()
    book = book if book is not None else tracker_book.Book()
    previous = policy.read()
    policy.save(clean)
    if harvested is not None and not book.set_enabled(harvested):
        if not policy.store.write(previous):
            raise OSError("Could not save or restore magnet discovery settings.")
        raise OSError("Could not save magnet discovery settings.")
    return clean


def tracker_options(policy: dict, harvested=()) -> list[str]:
    """Owner trackers first, then ``harvested`` in priority order; worker must be qualified."""
    clean = validate_policy(policy)
    trackers = list(clean["trackers"])
    for url in harvested:
        if len(trackers) >= tracker_book.MAX_ACTIVE:
            break
        if tracker_book.canonical(url) == url and url not in trackers:
            trackers.append(url)
    options = ["--enable-dht=" + ("true" if clean["dht"] else "false")]
    if trackers:
        options += ["--bt-tracker=" + ",".join(trackers),
                    "--bt-tracker-connect-timeout=10", "--bt-tracker-timeout=15"]
    return options


def settings_snapshot() -> dict:
    registry = Registry()
    rows = registry.store.read()
    health = {}
    for provider, origin in ORIGINS.items():
        row = _row(rows.get(provider), origin)
        health[provider] = {"origin": origin, "last_success": row["last_success"],
                            "last_failure": row["last_failure"], "failures": row["failures"],
                            "ready": registry.ready(provider)}
    return {"policy": Policy().read(), "health": health,
            "defaults": {**DEFAULT_POLICY, "trackers": list(RECOMMENDED_TRACKERS)},
            "tracker_limit": MAX_TRACKERS, "tracker_book": tracker_book.Book().snapshot()}


def panel_html() -> str:
    return """
<section id="magnetSettingsPanel" class="preference-map" hidden aria-labelledby="magnetSettingsHeading">
<h4 id="magnetSettingsHeading">Magnet search &amp; peer discovery</h4>
<p>Choose reviewed open-media catalogues. Trackers help find peers for a selected authorised torrent, not titles. Settings apply on this computer to new requests.</p>
<form id="magnetSettingsForm">
<div class="host-setting-grid">
<label class="host-setting"><strong>Internet Archive catalogue</strong><input id="magnetSettingArchive" type="checkbox"><span id="magnetHealthArchive" class="field-hint"></span></label>
<label class="host-setting"><strong>WebTorrent open films</strong><input id="magnetSettingWebtorrent" type="checkbox"><span id="magnetHealthWebtorrent" class="field-hint"></span></label>
<label class="host-setting"><strong>Maximum search results</strong><input id="magnetSettingLimit" type="number" min="1" max="8" step="1" required></label>
<label class="host-setting"><strong>Enable DHT peer discovery</strong><input id="magnetSettingDht" type="checkbox"><span class="field-hint">Default on; works without additional trackers on a qualified peer-capable worker.</span></label>
</div>
<div class="tracker-manager">
<div class="tracker-heading"><h5>My trackers</h5><span id="magnetTrackerCount" class="field-hint"></span></div>
<p class="field-hint">Your priority list. New authorised downloads try these before the managed list. Trackers are public announce endpoints, not title catalogues.</p>
<ul id="magnetTrackerRows" aria-label="My trackers in priority order"></ul>
<label class="host-setting" for="magnetTrackerImport"><strong>Add trackers</strong>
<textarea id="magnetTrackerImport" rows="3" maxlength="8224" spellcheck="false" placeholder="Paste one public announce URL per line (HTTP, HTTPS or UDP)"></textarea></label>
<div class="queue-actions"><button id="magnetTrackerAdd" type="button" class="secondary">Add to list</button><button id="magnetTrackerBundled" type="button" class="secondary">Add bundled defaults</button></div>
<p id="magnetTrackerFeedback" class="field-hint" role="status" aria-live="polite"></p>
<details><summary>Bulk edit entire priority list</summary><label for="magnetSettingTrackers" class="field-hint">One announce URL per line. Changes are saved only when you select Save magnet settings.</label>
<textarea id="magnetSettingTrackers" rows="5" maxlength="8224" spellcheck="false"></textarea></details>
<p class="field-hint">HTTPS is preferred. UDP requires an explicit port. Each tracker learns your IP and selected infohash. Private addresses, credentials and URL parameters are rejected by the host.</p>
<label class="host-setting"><strong>Use the managed tracker list</strong><input id="magnetSettingHarvested" type="checkbox"><span id="magnetBookStatus" class="field-hint"></span></label>
<details><summary id="magnetManagedSummary">Managed tracker directory</summary><ul id="magnetManagedRows" aria-label="Managed trackers by priority"></ul></details>
</div>
<div class="queue-actions"><button type="submit" id="magnetSettingsSave">Save magnet settings</button><button type="button" class="secondary" id="magnetSettingsDefaults">Restore defaults</button><button type="button" class="secondary" id="magnetSettingsRefresh">Refresh provider health</button></div>
<p id="magnetSettingsStatus" role="status" aria-live="polite"></p>
</form></section>"""


def settings_script() -> str:
    """Host Settings script for the magnet panel, spliced into the room page's main script scope."""
    return _SETTINGS_SCRIPT.rstrip("\n")


_SETTINGS_SCRIPT = r"""let magnetSettingsLoaded=false,magnetSettingsLoading=false,magnetDefaults=null,magnetSettingsRetryAt=0;
let magnetTrackerLimit=32;
function magnetSettingsUsable(on){for(const el of $("magnetSettingsForm").elements)el.disabled=!on;if(on)paintMagnetTrackers()}
function trackerDraft(){return $("magnetSettingTrackers").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean)}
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
function setTrackerDraft(entries){$("magnetSettingTrackers").value=entries.join("\n");paintMagnetTrackers()}
function paintMagnetTrackers(){
  const list=$("magnetTrackerRows"),count=$("magnetTrackerCount");if(!list||!count)return;
  const entries=trackerDraft();count.textContent=entries.length+" / "+magnetTrackerLimit;
  list.replaceChildren();
  for(const [i,url] of entries.entries()){
    const row=document.createElement("li");row.className="tracker-row";
    const name=document.createElement("span");name.className="tracker-url";name.textContent=(i+1)+". "+url;row.append(name);
    const actions=document.createElement("div");actions.className="tracker-row-actions";
    for(const [label,verb,disabled] of [["↑","Move up",i===0],["↓","Move down",i===entries.length-1],["Remove","Remove",false]]){
      const button=document.createElement("button");button.type="button";button.className="tiny secondary";button.textContent=label;
      button.setAttribute("aria-label",verb+" "+url);button.disabled=disabled||$("magnetSettingsSave").disabled;
      button.addEventListener("click",()=>{const next=trackerDraft();if(next[i]!==url)return;
        if(verb==="Remove")next.splice(i,1);else{const j=i+(verb==="Move up"?-1:1);if(j<0||j>=next.length)return;[next[i],next[j]]=[next[j],next[i]]}
        setTrackerDraft(next);$("magnetTrackerFeedback").textContent="Unsaved changes.";});
      actions.append(button);
    }
    row.append(actions);list.append(row);
  }
  if(!entries.length){const row=document.createElement("li");row.textContent="No custom trackers. Managed discovery can still be used.";list.append(row)}
}
function addMagnetTrackers(values,clearInput=false){
  const draft=trackerDraft(),merged=mergeTrackerDraft(draft,values,magnetTrackerLimit),feedback=$("magnetTrackerFeedback");
  if(merged.error){feedback.textContent=merged.error;return}
  setTrackerDraft(merged.entries);
  if(clearInput)$("magnetTrackerImport").value="";
  feedback.textContent=(merged.entries.length-draft.length>0?"Trackers added.":"No new trackers (duplicates removed).")+" Save magnet settings to apply.";
}
function renderManagedTrackers(book){
  if(!book)return;
  const date=book.last_refresh?new Date(book.last_refresh*1000).toLocaleString():"Not refreshed yet";
  $("magnetBookStatus").textContent=book.count+" of "+book.capacity+" retained · Last refresh: "+date+" · Up to "+book.active_limit+" total per download, including your entries.";
  $("magnetManagedSummary").textContent="Managed tracker directory ("+book.count+")";
  const list=$("magnetManagedRows");list.replaceChildren();
  for(const entry of (book.entries||book.top||[]).slice(0,100)){
    const row=document.createElement("li");row.className="tracker-row";
    const name=document.createElement("span");name.className="tracker-url";name.textContent=entry.url;
    const state=document.createElement("span");state.className="field-hint";state.textContent=(entry.ready===false?"Cooling down":"Eligible to try")+" · Priority "+entry.score;
    row.append(name,state);list.append(row);
  }
}
function renderMagnetSettings(data){
  const policy=data.policy,health=data.health||{};
  if(data.defaults)magnetDefaults=data.defaults;
  if(!policy)return;
  $("magnetSettingArchive").checked=policy.archive;
  $("magnetSettingWebtorrent").checked=policy.webtorrent;
  $("magnetSettingDht").checked=policy.dht;
  $("magnetSettingLimit").value=String(policy.result_limit);
  if(Number.isSafeInteger(data.tracker_limit)&&data.tracker_limit>0)magnetTrackerLimit=data.tracker_limit;
  setTrackerDraft(policy.trackers);
  if(data.tracker_book){$("magnetSettingHarvested").checked=data.tracker_book.enabled;renderManagedTrackers(data.tracker_book)}
  renderMagnetHealth(health);
}
function renderMagnetHealth(health){
  for(const [key,id] of [["archive","magnetHealthArchive"],["webtorrent","magnetHealthWebtorrent"]]){
    const row=health[key];if(!row){$(id).textContent="";continue}
    const when=row.last_success?new Date(row.last_success*1000).toLocaleString():"Not yet verified";
    $(id).textContent=row.origin+" · "+(row.ready?"Ready to try":"Cooling down")+" · Last success: "+when;
  }
}
async function loadMagnetSettings(){
  if(magnetSettingsLoaded||magnetSettingsLoading||!csrf||stalePage||Date.now()<magnetSettingsRetryAt)return;
  magnetSettingsLoading=true;const session=csrf;
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(session!==csrf||lastRoom?.can_rename!==true)return;
    if(!response.ok)throw Error(data.error||"Magnet settings are unavailable");
    renderMagnetSettings(data);magnetSettingsUsable(true);$("magnetSettingsStatus").textContent="";
    $("magnetSettingsPanel").hidden=false;magnetSettingsLoaded=true;
  }catch(error){
    // Shown, never silent (#3148): the form stays disabled so unloaded defaults cannot be saved over the host's choices.
    if(session===csrf&&lastRoom?.can_rename===true){
      magnetSettingsUsable(false);$("magnetSettingsPanel").hidden=false;
      $("magnetSettingsStatus").textContent=(error.message||"Magnet settings are unavailable")+". Retrying shortly…";
      magnetSettingsRetryAt=Date.now()+10000;
    }
  }finally{magnetSettingsLoading=false}
}
$("magnetSettingTrackers").addEventListener("input",paintMagnetTrackers);
$("magnetTrackerAdd").addEventListener("click",()=>addMagnetTrackers($("magnetTrackerImport").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean),true));
$("magnetTrackerBundled").addEventListener("click",()=>{if(magnetDefaults)addMagnetTrackers(magnetDefaults.trackers||[])});
$("magnetSettingsDefaults").addEventListener("click",()=>{if(magnetDefaults){renderMagnetSettings({policy:magnetDefaults});$("magnetTrackerFeedback").textContent="Defaults restored to draft; save to apply."}});
$("magnetSettingsRefresh").addEventListener("click",async()=>{
  if(!csrf||stalePage||lastRoom?.can_rename!==true||magnetSettingsLoading)return;
  const session=csrf,button=$("magnetSettingsRefresh"),status=$("magnetSettingsStatus");
  button.disabled=true;magnetSettingsLoading=true;
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(!response.ok)throw Error(data.error||"Provider health unavailable.");
    if(session===csrf&&lastRoom?.can_rename===true){renderMagnetHealth(data.health||{});renderManagedTrackers(data.tracker_book);status.textContent="Provider and tracker status refreshed. Unsaved settings preserved."}
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not refresh provider health."}
  finally{button.disabled=false;magnetSettingsLoading=false}
});
$("magnetSettingsForm").addEventListener("submit",async event=>{
  event.preventDefault();if(!csrf||stalePage||lastRoom?.can_rename!==true||!magnetSettingsLoaded)return;
  const save=$("magnetSettingsSave"),status=$("magnetSettingsStatus"),session=csrf;
  if(save.disabled)return;
  const merged=mergeTrackerDraft([],trackerDraft(),magnetTrackerLimit);
  if(merged.error){status.textContent=merged.error;return}
  magnetSettingsUsable(false);status.textContent="Saving magnet settings…";
  const policy={archive:$("magnetSettingArchive").checked,webtorrent:$("magnetSettingWebtorrent").checked,
    dht:$("magnetSettingDht").checked,result_limit:Number($("magnetSettingLimit").value),
    trackers:merged.entries,
    use_harvested_trackers:$("magnetSettingHarvested").checked};
  try{
    const data=await post("/api/settings/magnets",policy);
    if(session===csrf&&lastRoom?.can_rename===true){renderMagnetSettings(data);$("magnetTrackerFeedback").textContent="";status.textContent="Saved. Applies to new searches and acquisitions on this computer."}
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not save magnet settings."}
  finally{if(session===csrf&&lastRoom?.can_rename===true)magnetSettingsUsable(true)}
});
"""
