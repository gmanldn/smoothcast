"""The SmoothCast Companion browser extension, as packaged source text (#4241).

Kept in a Python module so every install path ships it without a data-file
manifest; ``portal_sender_http`` serves it as a zip and the browser tests load
exactly these bytes. Chrome/Chromium Manifest V3, no build step.

Least privilege: ``activeTab`` + ``scripting`` reach only the tab whose toolbar
button the user pressed. Host access is requested one origin at a time (the
SmoothCast computer, or a player embedded from another site), never all sites.
Only selected media metadata and optional numeric audio levels are reported to
the linked host. Room members can see the shared media details; host catalogue
lookup may send a parsed title to online providers. No source URL or raw audio.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

VERSION = "1.1.2"
# Set only after the owner has verified the approved Web Store listing (#7990).
WEB_STORE_ID: str | None = None
# Written in the install folder by setup/companion_offer.py once the person has answered.
CHOICE = ".smoothcast-companion-choice"
FOLDER = "smoothcast-companion"

MANIFEST = {
    "manifest_version": 3,
    "name": "SmoothCast Companion",
    "version": VERSION,
    "description": ("Shows SmoothCast the title, length and position of a tab you are casting. "
                    "Only the tab you choose; never its address or your history."),
    "minimum_chrome_version": "110",
    "permissions": ["activeTab", "scripting", "storage"],
    "optional_host_permissions": ["http://*/*", "https://*/*"],
    "action": {"default_title": "SmoothCast Companion", "default_popup": "popup.html",
               "default_icon": {"16": "icon-16.png", "48": "icon-48.png"}},
    "background": {"service_worker": "worker.js"},
    "icons": {"16": "icon-16.png", "48": "icon-48.png", "128": "icon-128.png"},
}

# Injected into the chosen tab's frames. Reads media elements only.
COLLECTOR_JS = r"""(() => {
  if (window.__smoothcastCompanion) return;
  const GENERIC = /^(chrome|chrome mirroring|chrome tab casting|casting tab|tab casting|title unavailable)$/i;
  const MAX_SECONDS = 7 * 86400;
  const top = window === window.top;
  let media = [], chosen = null, fixed = null, auto = true, source = "", timer = 0, soon = 0, listeners = null;

  // The host accepts printable text without path or address punctuation.
  const clean = (value) => {
    if (typeof value !== "string") return null;
    const text = value.replace(/[\p{C}\p{Z}]+/gu, " ").replace(/[\/\\@]/g, " ")
      .replace(/:(?!\s)/g, " ").replace(/ +/g, " ").trim().slice(0, 200).trim();
    return text && !GENERIC.test(text) && !/^[0-9a-f]{24,}$/i.test(text) ? text : null;
  };
  const sessionTitle = () => {
    try { return clean(navigator.mediaSession && navigator.mediaSession.metadata
      ? navigator.mediaSession.metadata.title : null); } catch (_) { return null; }
  };
  // A suggestion for the person to confirm or correct; never sent unseen from a guess alone.
  const pageTitle = () => {
    let text = (document.title || "").replace(/^\(\d+\)\s*/, "").split(/\s+[|•·]\s+/)[0];
    const cut = text.replace(/\s+[-–—]\s+[^-–—]*$/, "");
    if (cut.trim().length >= 3) text = cut;
    text = text.replace(/^watch\s+/i, "")
      .replace(/\s+(?:full\s+movie|online|free|streaming|in\s+hd|hd)\b.*$/i, "");
    return clean(text);
  };
  const suggested = () => sessionTitle() || (top ? pageTitle() : null);

  const usable = (el) => (el.currentSrc || el.srcObject) && el.readyState > 0;
  const collect = (root, out, budget) => {
    for (const el of root.querySelectorAll("*")) {
      if (budget.left-- <= 0) return;
      if (el instanceof HTMLMediaElement && usable(el)) out.push(el);
      if (el.shadowRoot) collect(el.shadowRoot, out, budget);
    }
  };
  const finite = (value, low) => (Number.isFinite(value) && value >= low && value <= MAX_SECONDS ? value : null);
  const describe = (el, index) => ({
    index, video: el instanceof HTMLVideoElement, duration: finite(el.duration, 0.001),
    position: finite(el.currentTime, 0), paused: el.paused || el.ended,
    area: Math.round(el.clientWidth * el.clientHeight),
  });
  const embedded = () => {
    const origins = new Set();
    for (const frame of document.querySelectorAll("iframe[src]")) {
      try {
        const url = new URL(frame.src, location.href);
        if (/^https?:$/.test(url.protocol) && url.origin !== location.origin
            && frame.clientWidth >= 200 && frame.clientHeight >= 100) origins.add(url.origin);
      } catch (_) { /* not an address */ }
      if (origins.size >= 4) break;
    }
    return [...origins];
  };

  // Opt-in passive capture of this element, not the playback graph.
  let meterEnabled = false, capture = null, context = null, analysers = null;
  let originalTracks = new Set(), analysedTrack = null, sourceObject = null;
  let heard = false, captureFailed = false, sending = false, shareEpoch = 0;
  const releaseMeter = () => {
    if (capture) for (const track of capture.getTracks()) {
      if (!originalTracks.has(track)) track.stop();
    }
    if (context) context.close().catch(() => {});
    capture = context = analysers = analysedTrack = null;
    originalTracks.clear(); heard = captureFailed = false;
  };
  const db = value => Math.max(-60, Math.min(0, 20 * Math.log10(value || 1e-12)));
  const meterSample = el => {
    if (!meterEnabled || captureFailed || el.paused || el.ended || el.readyState < 3) return null;
    try {
      if (!capture) {
        if (el.mediaKeys || typeof el.captureStream !== "function") { captureFailed = true; return null; }
        originalTracks = new Set(el.srcObject?.getTracks?.() || []);
        capture = el.captureStream();
        for (const track of capture.getVideoTracks()) {
          if (!originalTracks.has(track)) track.stop();
        }
      }
      const track = capture.getAudioTracks()[0];
      if (!track || track.muted || !track.enabled || track.readyState !== "live") { heard = false; return null; }
      if (analysedTrack && analysedTrack !== track) { releaseMeter(); return null; }
      if (!context) {
        context = new AudioContext(); analysedTrack = track;
        const sourceNode = context.createMediaStreamSource(new MediaStream([track]));
        const stereo = context.createGain();
        stereo.channelCount = 2; stereo.channelCountMode = "explicit"; stereo.channelInterpretation = "speakers";
        const split = context.createChannelSplitter(2);
        sourceNode.connect(stereo); stereo.connect(split);
        analysers = [0, 1].map(side => {
          const node = context.createAnalyser(); node.fftSize = 2048;
          split.connect(node, side); return {node, data: new Float32Array(node.fftSize)};
        });
        // No destination connection, no speaker output, no media element rerouting.
        context.resume().catch(() => {});
      }
      if (context.state !== "running") return null;
      const values = analysers.map(({node, data}) => {
        node.getFloatTimeDomainData(data);
        let sum = 0, peak = 0;
        for (const value of data) { sum += value * value; peak = Math.max(peak, Math.abs(value)); }
        return [db(Math.sqrt(sum / data.length)), db(peak), peak];
      });
      if (values.some(row => row[2] > 0.001)) heard = true;
      if (!heard) return null;  // blocked/never proven capture is not silence
      return {l: values[0][0], r: values[1][0], peak_l: values[0][1], peak_r: values[1][1]};
    } catch (_) { releaseMeter(); captureFailed = true; return null; }
  };

  const sample = () => {
    const el = chosen;
    const duration = finite(el.duration, 0.001);
    let position = finite(el.currentTime, 0);
    if (duration === null) position = null;  // a live edge has no source timeline
    else if (position !== null && position > duration) position = duration;
    const rate = Number.isFinite(el.playbackRate) && el.playbackRate > 0
      ? Math.min(4, Math.max(0.05, el.playbackRate)) : 1;
    const title = auto ? (suggested() || fixed) : fixed;
    if (title === null && duration === null && position === null) return null;
    const paused = el.paused || el.ended || el.readyState < 3;
    const levels = paused ? null : meterSample(el);
    return { title, duration, position, rate, paused, ...(levels ? {levels} : {}) };
  };
  const stop = () => {
    clearInterval(timer); clearTimeout(soon); timer = soon = 0;
    if (listeners) listeners.abort();
    releaseMeter(); ++shareEpoch; sending = false; sourceObject = null;
    listeners = chosen = null;
  };
  const send = async () => {
    if (!chosen || sending) return;
    if (!chosen.isConnected) {  // the page replaced its player, e.g. the next episode
      const found = []; collect(document, found, { left: 20000 });
      if (found.length !== 1) return stop();
      releaseMeter(); watch(found[0]);
    }
    if ((chosen.currentSrc || "") !== source || chosen.srcObject !== sourceObject) {  // new media: a typed title no longer applies
      releaseMeter(); sourceObject = chosen.srcObject; source = chosen.currentSrc || ""; if (!auto) { auto = true; fixed = null; }
    }
    const payload = sample();
    if (!payload) return;
    const epoch = shareEpoch;
    sending = true;
    try {
      const reply = await chrome.runtime.sendMessage({ type: "report", payload });
      if (epoch === shareEpoch && reply && reply.stop) stop();
    } catch (_) { if (epoch === shareEpoch) stop(); }
    finally { if (epoch === shareEpoch) sending = false; }
  };
  const watch = (el) => {
    if (listeners) listeners.abort();
    listeners = new AbortController(); chosen = el;
    for (const name of ["play", "pause", "seeked", "ratechange", "durationchange", "ended", "waiting", "playing"]) {
      el.addEventListener(name, () => { clearTimeout(soon); soon = setTimeout(send, 150); },
                          { signal: listeners.signal });
    }
  };

  chrome.runtime.onMessage.addListener((message) => { if (message && message.type === "stop") stop(); });
  window.__smoothcastCompanion = {
    scan() {
      media = []; collect(document, media, { left: 20000 });
      return { top, title: suggested(), media: media.map(describe), frames: top ? embedded() : [],
               sharing: !!chosen };
    },
    start(index, title, edited, estimateAudio = false) {
      const el = media[index];
      if (!el || !el.isConnected) return false;
      stop(); watch(el); meterEnabled = estimateAudio === true;
      fixed = clean(title); auto = !edited; source = el.currentSrc || ""; sourceObject = el.srcObject;
      timer = setInterval(send, meterEnabled ? 1000 : 2000); send();
      return true;
    },
    stop,
  };
})();
"""

# Service worker: the only part that talks to the SmoothCast computer.
WORKER_JS = r"""const sessions = new Map();  // authenticated capability snapshot per linked host
const GIVE_UP_MS = 10 * 60 * 1000, NO_MIRROR_MS = 90 * 1000;
let queue = Promise.resolve();
const serial = (work) => (queue = queue.then(work, work));

const load = async () => (await chrome.storage.session.get("share")).share || null;
const save = (share) => chrome.storage.session.set({ share });
const badge = (tabId, text) => chrome.action.setBadgeText({ tabId, text }).catch(() => {});

async function call(host, path, init) {
  try {
    const response = await fetch(host + path, { credentials: "include", cache: "no-store", ...init });
    let data = {};
    try { data = (await response.json()) || {}; } catch (_) { /* not JSON */ }
    return { status: response.status, data };
  } catch (_) { return { status: 0, data: {} }; }
}

// Every request carries the room session's CSRF token, like the SmoothCast page itself.
async function post(host, path, body) {
  let answer = { status: 401, data: {} };
  for (const fresh of [false, true]) {
    if (fresh || !sessions.has(host) || path === "/api/sender/bind") {
      sessions.delete(host);
      const session = await call(host, "/api/sender/session", {});
      if (session.status !== 200) return session;
      if (typeof session.data.csrf !== "string" || !session.data.csrf) return { status: 0, data: {} };
      sessions.set(host, { csrf: session.data.csrf,
        levels: Array.isArray(session.data.sender_features) && session.data.sender_features.includes("levels_v1") });
    }
    const negotiated = sessions.get(host);
    // The baseline metadata contract is permanent; optional fields need explicit host support.
    // Recompute on each retry, including after reauthentication against an older host.
    const outgoing = { ...body };
    if (path === "/api/sender/report" && !negotiated.levels) delete outgoing.levels;
    answer = await call(host, path, { method: "POST", body: JSON.stringify(outgoing),
      headers: { "Content-Type": "application/json", "X-CSRF-Token": negotiated.csrf } });
    if (answer.status !== 401) break;  // 401: SmoothCast restarted or the session was renewed
  }
  return answer;
}

async function end(share, reason) {
  await chrome.storage.session.remove("share");
  await chrome.storage.session.set({ ended: reason || "" });
  badge(share.tabId, "");
  chrome.tabs.sendMessage(share.tabId, { type: "stop" }, { frameId: share.frameId }).catch(() => {});
  return { stop: true, reason };
}

async function start(message) {
  const previous = await load();
  if (previous) {
    await post(previous.host, "/api/sender/release", { token: previous.token });
    await end(previous, "");
  }
  const bound = await post(message.host, "/api/sender/bind", {});
  if (bound.status !== 200) {
    return { ok: false, status: bound.status, code: bound.data.code || "",
             error: bound.data.error || (bound.status ? "SmoothCast refused the request."
               : "SmoothCast did not answer. Check it is running, then try again.") };
  }
  await save({ tabId: message.tabId, frameId: message.frameId, host: message.host,
               token: bound.data.token, session: bound.data.session, sequence: 0,
               last: Date.now(), rebound: 0, failing: 0 });
  await chrome.storage.session.remove("ended");
  badge(message.tabId, "ON");
  return { ok: true };
}

async function report(payload, sender) {
  const share = await load();
  if (!share || !sender.tab || sender.tab.id !== share.tabId || sender.frameId !== share.frameId) {
    return { stop: true };
  }
  const now = Date.now();
  const attempt = () => {
    share.sequence = Math.max(share.sequence + 1, Date.now());
    return post(share.host, "/api/sender/report", { token: share.token, sequence: share.sequence, ...payload });
  };
  let answer = await attempt();
  if (answer.status === 410) {
    // The lease lapsed (a paused background tab, or SmoothCast restarted). Renew it
    // for the same cast only; a different cast needs the person to share again.
    if (now - share.rebound < 30000 && now - share.last < 8000) return end(share, "Another tab is now shared.");
    const bound = await post(share.host, "/api/sender/bind", { expect: share.session });
    share.rebound = now;
    if (bound.status === 200) { share.token = bound.data.token; answer = await attempt(); }
    else answer = bound;
  }
  if (answer.status === 200) {
    share.last = now; share.failing = 0; await save(share);
    return { ok: true };
  }
  const code = answer.data.code || "";
  if (code === "portal.sender_session_changed" || answer.status === 403) return end(share, answer.data.error || "");
  if (answer.status !== 400) {  // unreachable, restarting, signed out or briefly unobserved: keep trying
    share.failing = share.failing || now;
    const limit = code === "portal.sender_no_mirror" ? NO_MIRROR_MS : GIVE_UP_MS;
    if (now - share.failing > limit) return end(share, answer.data.error || "SmoothCast stopped answering.");
  }
  await save(share);
  return { ok: false };
}

async function halt() {
  const share = await load();
  if (share) {
    await post(share.host, "/api/sender/release", { token: share.token });
    await end(share, "");
  }
  return { ok: true };
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  const type = message && message.type;
  // Only the extension's own popup may start, stop or ask; a tab's collector may only report.
  const own = typeof sender.url === "string" && sender.url.startsWith(chrome.runtime.getURL(""));
  const work = type === "report" && !own ? () => report(message.payload, sender)
    : type === "start" && own ? () => start(message)
    : type === "stop" && own ? halt
    : type === "status" && own ? async () => {
        const share = await load();
        const { ended } = await chrome.storage.session.get("ended");
        return { tabId: share ? share.tabId : null, ended: ended || "" };
      }
    : null;
  if (!work) return false;
  serial(work).then(respond, () => respond({ ok: false }));
  return true;
});

chrome.tabs.onRemoved.addListener((tabId) => serial(async () => {
  const share = await load();
  if (share && share.tabId === tabId) await halt();
}));
"""

POPUP_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>SmoothCast Companion</title>
<style>
:root{color-scheme:dark light;--bg:#141a21;--card:#1c2530;--text:#eef2f6;--muted:#9fb0c0;--accent:#2dd4dc;--ink:#06262a;--line:#2c3947}
@media(prefers-color-scheme:light){:root{--bg:#f5f7f8;--card:#fff;--text:#16202a;--muted:#55636f;--accent:#0b7f86;--ink:#fff;--line:#d5dde3}}
*{box-sizing:border-box}body{margin:0;width:340px;padding:14px;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,sans-serif}
h1{font-size:16px;margin:0 0 10px}p{margin:0 0 10px}section{margin:0}[hidden]{display:none!important}
label{display:block;font-weight:600;margin:0 0 4px}small,.muted{color:var(--muted);font-size:12px}
input,select{width:100%;padding:8px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--text);font:inherit;margin:0 0 6px}
button{width:100%;padding:10px;border:0;border-radius:8px;background:var(--accent);color:var(--ink);font:inherit;font-weight:700;cursor:pointer;margin:6px 0 0}
button.secondary{background:transparent;color:var(--text);border:1px solid var(--line);font-weight:600}
button:disabled{opacity:.5;cursor:default}
#message{padding:8px 10px;border-radius:8px;background:var(--card);border:1px solid var(--line)}
#host{margin:12px 0 0;display:flex;gap:8px;align-items:center;justify-content:space-between}
#host button{width:auto;margin:0;padding:4px 10px}
</style></head><body>
<h1>SmoothCast Companion</h1>
<p id="message" role="status" aria-live="polite" hidden></p>
<section id="portal" hidden>
<p>This tab is SmoothCast. Link it once, and it can show the title, artwork and length of tabs you cast.</p>
<button id="link">Use this SmoothCast</button>
</section>
<section id="setup" hidden>
<p><strong>First, link SmoothCast.</strong> Open SmoothCast in this browser and press this button on that tab.</p>
<label for="address">Or type its address</label>
<input id="address" inputmode="url" placeholder="http://smoothcast.local:666" autocomplete="off" spellcheck="false">
<button id="saveAddress" class="secondary">Save address</button>
</section>
<section id="source" hidden>
<label for="title">Title to show</label>
<input id="title" maxlength="200" autocomplete="off" spellcheck="false">
<p><small>Check the title. Adding the year gives an exact match, for example: Field of Dreams (1989)</small></p>
<div id="chooser" hidden><label for="player">Which video is on the TV?</label><select id="player"></select></div>
<p id="detected" class="muted"></p>
<label for="estimateAudio"><input id="estimateAudio" type="checkbox" style="width:auto"> Estimate live audio levels</label>
<p><small>Optional. Sends only numerical levels from this player, never audio. May be unavailable for protected streams.</small></p>
<p><small>Room members can see your shared media details and optional levels. If online title lookup is enabled,
SmoothCast may send a parsed title to catalogue providers for artwork and metadata. You can stop sharing at any time.</small></p>
<button id="share">Share with SmoothCast</button>
</section>
<section id="sharing" hidden>
<p><strong>Sharing this tab with SmoothCast.</strong> Its title, length and position are shown while it plays.</p>
<button id="stop" class="secondary">Stop sharing</button>
</section>
<section id="frames" hidden>
<p id="framesText"></p>
<div id="frameButtons"></div>
</section>
<p id="host" class="muted" hidden><span id="hostName"></span><button id="forget" class="secondary">Change</button></p>
<script src="popup.js"></script>
</body></html>
"""

POPUP_JS = r"""const $ = (id) => document.getElementById(id);
const query = new URLSearchParams(location.search);
let tab = null, host = null, candidates = [], edited = false;

const say = (text) => { $("message").textContent = text || ""; $("message").hidden = !text; };
const show = (...ids) => {
  for (const id of ["portal", "setup", "source", "sharing", "frames"]) $(id).hidden = !ids.includes(id);
};
const clock = (seconds) => {
  const total = Math.floor(seconds), h = Math.floor(total / 3600), m = Math.floor(total % 3600 / 60);
  const s = String(total % 60).padStart(2, "0");
  return h ? h + ":" + String(m).padStart(2, "0") + ":" + s : m + ":" + s;
};
const describe = (item) => (item.video ? "Video" : "Audio") + " · "
  + (item.duration ? clock(item.duration) : "live or unknown length") + " · " + (item.paused ? "paused" : "playing");
// Permission patterns carry no port; one host is the narrowest grant the browser offers.
const pattern = (origin) => { const url = new URL(origin); return [url.protocol + "//" + url.hostname + "/*"]; };
const allow = (origin) => chrome.permissions.request({ origins: pattern(origin) }).catch(() => false);
const allowed = (origin) => chrome.permissions.contains({ origins: pattern(origin) }).catch(() => false);

async function inject(target, details) {
  try { return await chrome.scripting.executeScript({ target, ...details }); } catch (_) { return null; }
}

async function scan() {
  const everywhere = { tabId: tab.id, allFrames: true };
  let results = await inject(everywhere, { files: ["collector.js"] })
    && await inject(everywhere, { func: () => window.__smoothcastCompanion.scan() });
  if (!results) {  // a frame refused: read the page itself
    results = await inject({ tabId: tab.id }, { files: ["collector.js"] })
      && await inject({ tabId: tab.id }, { func: () => window.__smoothcastCompanion.scan() });
  }
  return results ? results.filter((r) => r.result).map((r) => ({ frameId: r.frameId, ...r.result })) : null;
}

function setHost(origin) {
  host = origin; $("host").hidden = !origin; $("hostName").textContent = origin ? "Linked to " + origin : "";
}

async function sourceView() {
  let status = await chrome.runtime.sendMessage({ type: "status" });
  const frames = await scan();
  if (status && status.tabId === tab.id) {
    if (frames && frames.some((frame) => frame.sharing)) { say(""); return show("sharing"); }
    await chrome.runtime.sendMessage({ type: "stop" });  // the page moved on without its player
    status = null;
  }
  if (!frames) { show(); return say("This page cannot be shared. Open the tab you are casting, then press this button there."); }
  candidates = frames.flatMap((frame) => frame.media.map((item) => ({ ...item, frameId: frame.frameId })));
  const main = frames.find((frame) => frame.top) || { title: null, frames: [] };
  if (!candidates.length) {
    const blocked = [];
    for (const origin of main.frames) if (!await allowed(origin)) blocked.push(origin);
    if (!blocked.length) { show(); return say("No playing video found on this tab. Start the video, then press this button again."); }
    $("framesText").textContent = "The player on this page comes from another site. Allow the Companion to read that player:";
    $("frameButtons").replaceChildren(...blocked.map((origin) => {
      const button = document.createElement("button");
      button.textContent = "Allow " + new URL(origin).hostname;
      button.addEventListener("click", async () => { if (await allow(origin)) sourceView(); });
      return button;
    }));
    say(""); return show("frames");
  }
  const playing = candidates.filter((item) => !item.paused);
  const pick = candidates.length === 1 ? candidates[0] : playing.length === 1 ? playing[0] : null;
  const select = $("player");
  select.replaceChildren(...(pick ? [] : [new Option("Choose a video", "")]),
    ...candidates.map((item, i) => new Option(describe(item), String(i), false, item === pick)));
  $("chooser").hidden = candidates.length === 1;
  const refresh = () => {
    const item = candidates[Number(select.value)] && select.value !== "" ? candidates[Number(select.value)] : null;
    $("detected").textContent = item ? "Found: " + describe(item) : "";
    $("share").disabled = !item;
  };
  select.onchange = refresh; refresh();
  if (!edited) $("title").value = main.title || frames.map((frame) => frame.title).find(Boolean) || "";
  if (status && status.ended) say(status.ended); else say("");
  show("source");
}

async function share() {
  const item = candidates[Number($("player").value)];
  if (!item) return;
  $("share").disabled = true;
  if (!await allowed(host) && !await allow(host)) {
    $("share").disabled = false;
    return say("Allow access to SmoothCast so the Companion can reach it.");
  }
  const reply = await chrome.runtime.sendMessage({ type: "start", tabId: tab.id, frameId: item.frameId, host });
  if (!reply || !reply.ok) {
    $("share").disabled = false;
    return say((reply && reply.error) || "SmoothCast could not be reached.");
  }
  const started = await inject({ tabId: tab.id, frameIds: [item.frameId] }, {
    func: (index, title, typed, estimate) => window.__smoothcastCompanion.start(index, title, typed, estimate),
    args: [item.index, $("title").value, edited, $("estimateAudio").checked] });
  if (!started || !started[0] || !started[0].result) {
    await chrome.runtime.sendMessage({ type: "stop" });
    return sourceView();
  }
  say(""); show("sharing");
}

async function link(origin) {
  if (!await allow(origin)) return say("Allow access to SmoothCast so the Companion can reach it.");
  await chrome.storage.local.set({ host: origin });
  setHost(origin);
}

async function open() {
  tab = query.has("tab") ? await chrome.tabs.get(Number(query.get("tab")))
    : (await chrome.tabs.query({ active: true, currentWindow: true }))[0];
  setHost((await chrome.storage.local.get("host")).host || null);
  const probe = tab && await inject({ tabId: tab.id }, { func: () => ({
    portal: !!document.querySelector('meta[name="smoothcast-portal"]'), origin: location.origin }) });
  const page = probe && probe[0] ? probe[0].result : null;
  if (page && page.portal) {
    if (page.origin === host) { show(); return say("SmoothCast is linked. Now open the tab you are casting and press this button there."); }
    $("link").onclick = async () => { await link(page.origin); open(); };
    say(""); return show("portal");
  }
  if (!host) { say(""); return show("setup"); }
  if (!page) { show(); return say("This page cannot be shared. Open the tab you are casting, then press this button there."); }
  return sourceView();
}

$("title").addEventListener("input", () => { edited = true; });
$("share").addEventListener("click", share);
$("stop").addEventListener("click", async () => { await chrome.runtime.sendMessage({ type: "stop" }); sourceView(); });
$("forget").addEventListener("click", async () => {
  await chrome.runtime.sendMessage({ type: "stop" });
  await chrome.storage.local.remove("host"); open();
});
$("saveAddress").addEventListener("click", async () => {
  let origin = null;
  try {
    const typed = $("address").value.trim();
    const url = new URL(/^https?:\/\//i.test(typed) ? typed : "http://" + typed);
    origin = /^https?:$/.test(url.protocol) ? url.origin : null;
  } catch (_) { origin = null; }
  if (!origin) return say("Type the address shown in SmoothCast's address bar, for example http://smoothcast.local:666");
  await link(origin); open();
});
open();
"""

GUIDE_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light"><title>SmoothCast Companion</title>
<style>
:root{color-scheme:dark light;--bg:#141a21;--card:#1c2530;--text:#eef2f6;--muted:#9fb0c0;--accent:#2dd4dc;--ink:#06262a;--line:#2c3947}
@media(prefers-color-scheme:light){:root{--bg:#f5f7f8;--card:#fff;--text:#16202a;--muted:#55636f;--accent:#0b7f86;--ink:#fff;--line:#d5dde3}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.55 system-ui,sans-serif}
main{max-width:720px;margin:0 auto;padding:20px 16px 48px}
header{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
h1{font-size:1.6rem;margin:0}h2{font-size:1.1rem;margin:0 0 6px}
.button{display:inline-block;padding:10px 16px;border-radius:10px;background:var(--accent);color:var(--ink);font-weight:700;text-decoration:none}
.button.secondary{background:transparent;color:var(--text);border:1px solid var(--line)}
ol{list-style:none;padding:0;margin:20px 0;counter-reset:step}
li{counter-increment:step;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px 14px 56px;margin:0 0 12px;position:relative}
li::before{content:counter(step);position:absolute;left:14px;top:14px;width:30px;height:30px;border-radius:50%;background:var(--accent);color:var(--ink);font-weight:700;display:grid;place-items:center}
li p{margin:0 0 8px}li p:last-child{margin:0}code{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:1px 6px}
.note{color:var(--muted);font-size:.92rem}
</style></head><body><main>
<header><h1>SmoothCast Companion</h1><a class="button secondary" href="/">Home</a></header>
<p>When you cast a browser tab, the TV receives only a picture of it, so SmoothCast cannot see
the title, artwork or length. The Companion is a small browser extension that tells SmoothCast
what the tab you choose is playing.</p>
<ol>
<!--SC_COMPANION_STORE--><li><h2>Install the Companion</h2><p>The Chrome Web Store listing is not available yet.
You can still cast normally and identify your media manually in SmoothCast. If you already have the Companion,
continue below.</p></li><!--/SC_COMPANION_STORE-->
<li><h2>Link it to SmoothCast</h2><p>Go back to SmoothCast&rsquo;s <a href="/">Home</a> page, press the
<strong>SmoothCast Companion</strong> button in the toolbar, then <strong>Use this SmoothCast</strong>.
You do this once.</p></li>
<li><h2>Share the tab you are casting</h2><p>On the tab you are casting, press the Companion button,
check the title and press <strong>Share with SmoothCast</strong>. The Live page then shows the
title, artwork, length and position.</p></li>
</ol>
<details id="companionDeveloper"><summary>Developer and test installations only</summary>
<p>These instructions are for engineering and testing, not the normal customer installation.</p>
<ol>
<!--SC_COMPANION_GET--><li><h2>Download it</h2><p><a class="button" href="/companion/smoothcast-companion.zip">Download SmoothCast Companion</a></p>
<p>Unzip the download. You get a folder called <code>smoothcast-companion</code>.</p></li><!--/SC_COMPANION_GET-->
<li><h2>Add it to your browser</h2><p>In Chrome, Edge or Brave, open <code>chrome://extensions</code> and switch on
<strong>Developer mode</strong> (top right). Press <strong>Load unpacked</strong> and choose the
<code>smoothcast-companion</code> folder.</p>
<p>Then press the puzzle-piece button in the toolbar and pin <strong>SmoothCast Companion</strong>.</p></li>
</ol>
</details>
<p class="note">Privacy: only the title, length, position, paused state, speed and optional numerical audio levels of the one tab you
choose are reported to the linked SmoothCast host. Room members can see shared media details and optional levels.
If online title lookup is enabled (on by default), the host may send a parsed title to catalogue providers
for artwork and metadata. The room owner can disable online title lookup in Shared room settings.
The Companion does not send source web addresses, browsing history or raw audio. Sharing stops when
you press Stop sharing, close the tab, or the cast ends; cached media metadata may remain on the host.</p>
</main></body></html>
"""


def files() -> dict[str, bytes]:
    """Every file of the unpacked extension, by name."""
    import portal_pwa
    text = {"manifest.json": json.dumps(MANIFEST, indent=2) + "\n", "collector.js": COLLECTOR_JS,
            "worker.js": WORKER_JS, "popup.html": POPUP_HTML, "popup.js": POPUP_JS}
    return {**{name: body.encode("utf-8") for name, body in text.items()},
            **{f"icon-{size}.png": portal_pwa.icon_png(size) for size in (16, 48, 128)}}


def local_folder() -> Path:
    """Where the installer unpacks the extension for this computer's own browser."""
    import paths
    return paths.data_dir() / "companion" / FOLDER


def write(folder: Path) -> Path:
    """Unpack the extension into ``folder``; rewriting refreshes an already loaded copy."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in files().items():
        target = folder / name
        try:
            if target.read_bytes() == data:
                continue
        except OSError:
            pass
        # A unique scratch name keeps concurrent writers from mixing bytes, and a
        # failed write leaves neither debris nor a damaged copy of the target.
        scratch = folder / f"{name}.{uuid.uuid4().hex[:8]}.new"
        try:
            scratch.write_bytes(data)
            scratch.replace(target)
        except BaseException:  # noqa: BLE001 - remove the scratch file then re-raise
            scratch.unlink(missing_ok=True)
            raise
    return folder


def offer_pending(root: Path | None = None) -> bool:
    """True until the person has answered the install-time question for this install."""
    choice = (root or Path(__file__).resolve().parents[1]) / CHOICE
    return not (choice.exists() or choice.is_symlink())


# First-run question for the person on the SmoothCast computer, on every platform
# (the terminal installer asks the same once; installers without a terminal rely on this).
OFFER_SCRIPT = (
    '<script>addEventListener("DOMContentLoaded",function(){var key="sc_companion_offer",at=document.getElementById("playback");'
    'try{if(localStorage.getItem(key))return}catch(_){}if(!at||document.getElementById("companionOffer"))return;'
    'var card=document.createElement("section"),h=document.createElement("h2"),p=document.createElement("p"),'
    'row=document.createElement("div"),yes=document.createElement("button"),no=document.createElement("button");'
    'card.id="companionOffer";card.setAttribute("aria-labelledby","companionOfferTitle");h.id="companionOfferTitle";'
    'h.textContent="See the title, artwork and length of tabs you cast";'
    'p.textContent="When you cast a browser tab, the TV only receives a picture of it, so SmoothCast shows Title unavailable. '
    'The SmoothCast Companion is a small browser extension that tells SmoothCast what the tab you choose is playing. '
    'It sends media details and optional numerical audio levels to the linked host, never web addresses or history. '
    'Room members can see the details; online title lookup may send a parsed title to catalogue providers. No raw audio is sent.";'
    'row.className="actions";yes.type=no.type="button";yes.textContent="Set up the Companion";'
    'yes.title="Check installation availability and open the guide in a new tab";no.textContent="Not now";no.className="secondary";'
    'no.title="Hide this. The guide stays available from the Live page while a tab is cast.";'
    'function done(v){try{localStorage.setItem(key,v)}catch(_){}card.remove()}'
    'yes.addEventListener("click",function(){window.open("/companion","_blank","noopener");done("accepted")});'
    'no.addEventListener("click",function(){done("declined")});'
    'row.append(yes,no);card.append(h,p,row);at.after(card)});</script>')
