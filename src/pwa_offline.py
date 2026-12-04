"""The installed app's "SmoothCast is not reachable" page, served by the shell worker (#3457).

Static and public: no room name, PIN, session or status. While shown it asks the
daemon again (the manifest, which the worker never caches) with a growing pause and
reloads the original address once SmoothCast answers, so an app window left open
across a daemon restart returns to the room by itself. "Try again" asks at once.
"""
from __future__ import annotations

# Poll schedule in seconds; the last value repeats.
RETRY_SECONDS = (2, 3, 5, 10)

_SCRIPT = ("(function(){var d=" + str(list(RETRY_SECONDS)).replace(" ", "") + ",n=0,t=null,"
           "s=document.getElementById('offlineState'),b=document.getElementById('offlineRetry');"
           "function wait(){var w=d[Math.min(n++,d.length-1)];s.textContent='Trying again in '+w+' seconds.';"
           "clearTimeout(t);t=setTimeout(ask,w*1000)}"
           "function ask(){clearTimeout(t);s.textContent='Checking for SmoothCast\\u2026';"
           "fetch('/manifest.webmanifest',{cache:'no-store'}).then(function(r){if(r.ok)location.reload();else wait()},wait)}"
           "b.addEventListener('click',function(){n=0;ask()});"
           "addEventListener('online',function(){n=0;ask()});wait()})();")

OFFLINE_HTML = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    '<meta name="color-scheme" content="dark light"><title>SmoothCast is not reachable</title>'
    '<style>body{font:16px system-ui,sans-serif;background:#101418;color:#eef2f6;margin:0;padding:24px;line-height:1.5}'
    'main{max-width:34rem;margin:0 auto}button{font:inherit;min-height:44px;min-width:44px;padding:0 20px;'
    'border-radius:10px;border:0;background:#2f6fb2;color:#fff;cursor:pointer}'
    'button:focus-visible{outline:3px solid #9cc6f2;outline-offset:2px}</style></head>'
    '<body><main><h1>SmoothCast is not reachable</h1>'
    '<p>On the computer that runs SmoothCast, check that SmoothCast is open. On a phone or tablet, '
    'check that it is on the same Wi-Fi as that computer.</p>'
    '<p>This window returns to your room by itself once SmoothCast answers.</p>'
    '<p><button type="button" id="offlineRetry">Try again now</button></p>'
    '<p id="offlineState" role="status" aria-live="polite"></p></main>'
    '<script>' + _SCRIPT + '</script></body></html>').encode()
