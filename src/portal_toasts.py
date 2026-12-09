"""In-page notification toasts for the web room (#3360, GTK retirement #2007).

Web counterpart of the desktop Adw.Toast alerts (``notifications.py``): playback
finished, playback error and receiver lost. In-app only by policy, so it never
uses the browser or OS Notification API and asks for no permission. The page script
watches the Now Playing state text (``#state``), so it adds no polling and needs no
change to the status feed. Bounded (``MAX_TOASTS``), dismissible, announced politely.
"""
from __future__ import annotations

import json

import notifications
import state_labels

MAX_TOASTS = 3
HIDE_MS = 7000


def _labels() -> dict[str, str]:
    return {key: state_labels.present(key.upper()).label for key in ("playing", "idle", "error", "offline")}


def transition(prev: str, cur: str) -> tuple[str, str] | None:
    """(kind, message) for a state-text change worth a toast, else None. Mirrors the page script."""
    if prev == cur:
        return None
    lab = _labels()
    if cur == lab["error"]:
        return "error", notifications.event_title(notifications.ERROR)
    if cur == lab["offline"]:
        return "warn", notifications.event_title(notifications.DEVICE_LOST)
    if cur == lab["idle"] and prev == lab["playing"]:
        return "info", notifications.event_title(notifications.FINISHED)
    return None


CSS = """
#toastRegion{position:fixed;right:12px;bottom:12px;z-index:60;display:flex;flex-direction:column;gap:8px;max-width:min(92vw,360px)}
#toastRegion .toast{display:flex;gap:10px;align-items:center;padding:10px 12px;border-radius:var(--sc-radius-md,10px);
background:#16243a;color:#eef3fa;box-shadow:0 8px 28px rgba(0,0,0,.35);border-left:4px solid #3b82f6;animation:toastIn .18s ease-out}
#toastRegion .toast[data-kind="error"]{border-left-color:#ef4444}
#toastRegion .toast[data-kind="warn"]{border-left-color:#f59e0b}
#toastRegion .toast button{margin-left:auto;background:transparent;border:0;color:inherit;font:inherit;cursor:pointer;padding:2px 6px;min-height:44px;min-width:44px}
#toastRegion .toast button:focus-visible{outline:2px solid currentColor;outline-offset:2px;border-radius:var(--sc-radius-sm)}
@keyframes toastIn{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){#toastRegion .toast{animation:none}}
"""

SCRIPT = """(()=>{
  const L=__LABELS__,MAX=__MAX__,HIDE=__HIDE__;
  const state=document.getElementById("state");
  let region=document.getElementById("toastRegion");
  if(!state||!region)return;
  let prev=state.textContent||"";
  const MSG={error:"__ERR__",warn:"__LOST__",info:"__FIN__"};
  const entries=new Map();
  function cancel(entry){
    if(entry.timer!==null){clearTimeout(entry.timer);entry.timer=null}
  }
  function remove(entry){
    cancel(entry);entries.delete(entry.el);entry.el.remove();
  }
  function schedule(entry){
    cancel(entry);
    if(!entry.focused&&!entry.hovered&&entries.has(entry.el))
      entry.timer=setTimeout(()=>remove(entry),HIDE);
  }
  function show(kind,text){
    if(entries.size>=MAX){
      const oldest=[...entries.values()].find(entry=>!entry.focused&&!entry.hovered);
      if(!oldest)return;
      remove(oldest);
    }
    const el=document.createElement("div");el.className="toast";el.dataset.kind=kind;
    const msg=document.createElement("span");msg.textContent=text;
    const close=document.createElement("button");close.type="button";close.textContent="Dismiss";close.setAttribute("aria-label","Dismiss notification");
    const entry={el,timer:null,focused:false,hovered:false};
    close.addEventListener("click",()=>remove(entry));
    el.addEventListener("focusin",()=>{entry.focused=true;schedule(entry)});
    el.addEventListener("focusout",event=>{if(!el.contains(event.relatedTarget)){entry.focused=false;schedule(entry)}});
    el.addEventListener("pointerenter",()=>{entry.hovered=true;schedule(entry)});
    el.addEventListener("pointerleave",()=>{entry.hovered=false;schedule(entry)});
    el.append(msg,close);entries.set(el,entry);region.append(el);schedule(entry);
  }
  new MutationObserver(()=>{
    const cur=state.textContent||"";if(cur===prev)return;
    const was=prev;prev=cur;
    if(cur===L.error)show("error",MSG.error);
    else if(cur===L.offline)show("warn",MSG.warn);
    else if(cur===L.idle&&was===L.playing)show("info",MSG.info);
  }).observe(state,{childList:true,characterData:true,subtree:true});
})();
"""


def panel_html() -> str:
    script = (SCRIPT.replace("__LABELS__", json.dumps(_labels()))
              .replace("__MAX__", str(MAX_TOASTS)).replace("__HIDE__", str(HIDE_MS))
              .replace("__ERR__", notifications.event_title(notifications.ERROR))
              .replace("__LOST__", notifications.event_title(notifications.DEVICE_LOST))
              .replace("__FIN__", notifications.event_title(notifications.FINISHED)))
    return (f"<style>{CSS}</style><div id=\"toastRegion\" role=\"status\" aria-live=\"polite\"></div>"
            f"<script type=\"text/javascript\">{script}</script>")
