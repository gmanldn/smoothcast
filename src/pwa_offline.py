"""The installed app's recovery page when SmoothCast is not reachable (#3457, #3932).

Served by the shell worker, so it is static and public: the bytes carry no room
name, PIN, session or status. While shown it asks the daemon again (the manifest,
which the worker never caches) with a growing pause and reloads the original
address once SmoothCast answers, so an app window left open across a daemon
restart returns to the room by itself. "Try again now" asks at once.

Detail comes only from this browser's own ``localStorage["sc.recovery"]`` snapshot,
which the room page writes while it is connected (#3932): the running version,
whether the service was restarting for an update, the direct LAN address and
whether a persistent service serves the room. Never a room name, PIN or token.
With a snapshot the page can say *what happened* (an update restart, which is
expected and short, versus an unexpected stop), how long SmoothCast has been
unreachable, and offer recovery options: the direct address when the ``.local``
name fails, and, for a persistent service, the exact restart and repair commands
to run on the SmoothCast computer. Every value is rendered with ``textContent``.
"""
from __future__ import annotations

# Poll schedule in seconds; the last value repeats.
RETRY_SECONDS = (2, 3, 5, 10)
# An update restart that has not come back after this long is reported as slow.
UPDATE_GRACE_S = 90
# Unreachable for this long: open the "On the SmoothCast computer" options.
ESCALATE_S = 60
# A last contact this recent is when the outage began; older ones count from page open.
CONTACT_WINDOW_S = 600
SNAPSHOT_KEY = "sc.recovery"
RESTART_COMMAND = "systemctl --user restart smoothcast-core"
REPAIR_COMMAND = "python3 ~/.local/opt/SmoothCast/sc.py --clean"
STATUS_COMMAND = "journalctl --user -u smoothcast-core -n 50"

_CSS = (
    ":root{color-scheme:dark light;--bg:#101418;--card:#171c22;--line:#2a323b;--fg:#eef2f6;--dim:#9aa6b2;"
    "--accent:#2f6fb2;--ok:#4caf7a;--warn:#e0a03a}"
    "@media (prefers-color-scheme:light){:root{--bg:#f4f6f8;--card:#fff;--line:#d9dee4;--fg:#14191f;--dim:#5b6672}}"
    "*{box-sizing:border-box}"
    "body{font:16px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:0;padding:24px;"
    "min-height:100vh;display:grid;grid-template-columns:minmax(0,34rem);justify-content:center;align-content:center}"
    "main{width:100%;max-width:34rem;background:var(--card);border:1px solid var(--line);border-radius:16px;"
    "padding:24px}"
    "h1{font-size:1.25rem;margin:0;display:flex;align-items:center;gap:10px}"
    ".dot{width:10px;height:10px;border-radius:50%;background:var(--warn);flex:none;animation:p 1.6s ease-in-out infinite}"
    "main[data-kind=update] .dot{background:var(--accent)}"
    "@keyframes p{50%{opacity:.35}}@media (prefers-reduced-motion:reduce){.dot{animation:none}}"
    "#offlineLead{color:var(--dim);margin:8px 0 16px}"
    "dl{display:grid;grid-template-columns:auto 1fr;gap:4px 16px;margin:0 0 16px;font-size:.92rem}"
    "dt{color:var(--dim)}dd{margin:0;min-width:0;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}"
    ".row{display:flex;flex-wrap:wrap;gap:8px}"
    "button,a.btn{font:inherit;min-height:44px;min-width:44px;padding:0 18px;border-radius:10px;border:1px solid var(--line);"
    "background:transparent;color:var(--fg);cursor:pointer;display:inline-flex;align-items:center;text-decoration:none}"
    "button.primary{background:var(--accent);border-color:var(--accent);color:#fff}"
    "button:focus-visible,a.btn:focus-visible,summary:focus-visible{outline:3px solid #9cc6f2;outline-offset:2px}"
    "#offlineState{color:var(--dim);font-size:.9rem;margin:12px 0 0;min-height:1.5em}"
    "details{margin-top:16px;border-top:1px solid var(--line);padding-top:12px}"
    "summary{cursor:pointer;min-height:44px;display:flex;align-items:center;font-weight:600}"
    "ol{padding-left:1.2rem;margin:8px 0}li{margin:0 0 10px}"
    "code{font:13px ui-monospace,monospace;background:var(--bg);border:1px solid var(--line);border-radius:6px;"
    "padding:6px 8px;display:block;white-space:nowrap;overflow-x:auto;margin:4px 0}"
    ".cmd{display:flex;gap:8px;align-items:center}.cmd code{flex:1;min-width:0}"
    "@media (max-width:400px){body{padding:12px}main{padding:18px}}"
    "[hidden]{display:none!important}"
)

_SCRIPT = (
    "(function(){"
    "var d=" + str(list(RETRY_SECONDS)).replace(" ", "") + ",n=0,t=null,tries=0,"
    "since=Date.now(),G=" + str(UPDATE_GRACE_S) + "*1000,E=" + str(ESCALATE_S) + "*1000,L=" + str(CONTACT_WINDOW_S) + "*1000,"
    "$=function(i){return document.getElementById(i)},"
    "m=$('offlineMain'),s=$('offlineState'),b=$('offlineRetry'),snap=null;"
    "try{var raw=JSON.parse(localStorage.getItem('" + SNAPSHOT_KEY + "')||'null');"
    "if(raw&&raw.v===1&&typeof raw.at==='number')snap=raw}catch(_){}"
    "function txt(i,v){var e=$(i);if(e)e.textContent=v}"
    "function show(i,on){var e=$(i);if(e)e.hidden=!on}"
    "function str(v){return typeof v==='string'&&v.length<120?v:''}"
    "function ago(ms){var x=Math.max(0,Math.round(ms/1000));"
    "return x<60?x+' s':x<3600?Math.floor(x/60)+' min '+(x%60)+' s':Math.floor(x/3600)+' h '+Math.floor(x%3600/60)+' min'}"
    "function direct(){var u=str(snap&&snap.direct_url);if(!u)return '';"
    "try{var p=new URL(u);if((p.protocol==='http:'||p.protocol==='https:')&&p.origin!==location.origin)return p.href}"
    "catch(_){}return ''}"
    "var upd=!!(snap&&snap.update==='restarting'&&Date.now()-snap.at<G),svc=!!(snap&&snap.service===true),"
    "dir=direct();"
    "m.dataset.kind=upd?'update':'down';"
    "if(upd){txt('offlineTitle','SmoothCast is restarting for an update');"
    "txt('offlineLead','This usually takes a few seconds. This window returns to your room by itself.'+"
    "(str(snap.target_version)?' Installing '+str(snap.target_version)+'.':''))}"
    "show('factVersionRow',!!str(snap&&snap.version));txt('factVersion',str(snap&&snap.version)+"
    "(str(snap&&snap.build)?' ('+str(snap.build)+')':''));"
    "show('factSeenRow',!!snap);if(snap)txt('factSeen',new Date(snap.at).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'}));"
    "if(dir){var a=$('offlineDirect');a.href=dir;show('offlineDirect',true);txt('factDirect',dir.replace(/\\/$/,''));show('factDirectRow',true)}"
    "show('hostHelp',svc);"
    "function tick(){var gone=Date.now()-((snap&&since-snap.at<L)?snap.at:since);"
    "txt('factDown',ago(gone));txt('factTries',String(tries));"
    "txt('factNet',navigator.onLine===false?'This device is offline':'Connected');"
    "if(upd&&Date.now()-snap.at>=G){upd=false;m.dataset.kind='down';"
    "txt('offlineTitle','The update restart is taking longer than usual');"
    "txt('offlineLead','SmoothCast has not come back yet. It keeps trying; the options below can help.')}"
    "if(svc&&gone>=E){var h=$('hostHelp');if(h&&!h.dataset.auto){h.open=true;h.dataset.auto='1'}}}"
    "function wait(){var w=d[Math.min(n++,d.length-1)],end=Date.now()+w*1000;clearTimeout(t);"
    "(function c(){var r=Math.ceil((end-Date.now())/1000);s.textContent='Checking again in '+r+' s.';tick();"
    "if(r>1)t=setTimeout(c,1000);else t=setTimeout(ask,Math.max(0,end-Date.now()))})()}"
    "function ask(){clearTimeout(t);tries++;tick();s.textContent='Checking for SmoothCast\\u2026';"
    "fetch('/manifest.webmanifest',{cache:'no-store'}).then(function(r){if(r.ok){s.textContent='SmoothCast is back. Reopening your room\\u2026';"
    "location.reload()}else wait()},wait)}"
    "b.addEventListener('click',function(){n=0;ask()});"
    "Array.prototype.forEach.call(document.querySelectorAll('[data-copy]'),function(x){"
    "x.addEventListener('click',function(){var c=$(x.getAttribute('data-copy')).textContent;"
    "var ok=function(){x.textContent='Copied'},no=function(){x.textContent='Select and copy'};"
    "if(navigator.clipboard&&window.isSecureContext)navigator.clipboard.writeText(c).then(ok,no);else no();"
    "setTimeout(function(){x.textContent='Copy'},2000)})});"
    "addEventListener('online',function(){n=0;ask()});tick();wait()})();"
)


def _command(cid: str, text: str) -> str:
    return (f'<div class="cmd"><code id="{cid}">{text}</code>'
            f'<button type="button" data-copy="{cid}" aria-label="Copy command">Copy</button></div>')


OFFLINE_HTML = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    '<meta name="color-scheme" content="dark light"><title>SmoothCast is not reachable</title>'
    '<style>' + _CSS + '</style></head>'
    '<body><main id="offlineMain" data-kind="down" aria-labelledby="offlineTitle">'
    '<h1><span class="dot" aria-hidden="true"></span><span id="offlineTitle">SmoothCast is not reachable</span></h1>'
    '<p id="offlineLead">This window returns to your room by itself once SmoothCast answers.</p>'
    '<dl>'
    '<dt>Unreachable for</dt><dd id="factDown">0 s</dd>'
    '<div id="factSeenRow" hidden style="display:contents"><dt>Last contact</dt><dd id="factSeen"></dd></div>'
    '<div id="factVersionRow" hidden style="display:contents"><dt>Last version</dt><dd id="factVersion"></dd></div>'
    '<div id="factDirectRow" hidden style="display:contents"><dt>Direct address</dt><dd id="factDirect"></dd></div>'
    '<dt>Checks</dt><dd id="factTries">0</dd>'
    '<dt>This device</dt><dd id="factNet">Connected</dd>'
    '</dl>'
    '<div class="row"><button type="button" class="primary" id="offlineRetry">Try again now</button>'
    '<a class="btn" id="offlineDirect" hidden rel="noreferrer">Open direct address</a></div>'
    '<p id="offlineState" role="status" aria-live="polite"></p>'
    '<details><summary>On a phone or tablet</summary><ol>'
    '<li>Check it is on the same Wi-Fi as the SmoothCast computer.</li>'
    '<li>If the <code style="display:inline;padding:1px 5px">smoothcast.local</code> name does not open, '
    'use the direct address shown on the SmoothCast computer.</li></ol></details>'
    '<details id="hostHelp" hidden><summary>On the SmoothCast computer</summary><ol>'
    '<li>Restart the service:' + _command("cmdRestart", RESTART_COMMAND) + '</li>'
    '<li>See why it stopped:' + _command("cmdStatus", STATUS_COMMAND) + '</li>'
    '<li>Still down? Repair the installation (keeps your settings and media):'
    + _command("cmdRepair", REPAIR_COMMAND) + '</li></ol></details>'
    '</main>'
    '<script>' + _SCRIPT + '</script></body></html>').encode()
