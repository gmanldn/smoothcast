"""Static in-page toast assets, split out of ``portal_toasts`` (#5394, #516).

The served bytes are unchanged: ``style_and_script`` fills the same placeholders
in the same order. Keeping the CSS and browser script here holds
``portal_toasts.py`` inside its committed complexity budget.
"""
from __future__ import annotations

import json

import notifications

CSS = """
#toastRegion{position:fixed;right:12px;bottom:12px;z-index:60;display:flex;flex-direction:column;gap:8px;max-width:min(92vw,360px)}
#toastRegion .toast{display:flex;gap:10px;align-items:center;padding:10px 12px;border-radius:var(--sc-radius-md,14px);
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
  let returnFocus=null;
  function cancel(entry){
    if(entry.timer!==null){clearTimeout(entry.timer);entry.timer=null}
  }
  function remove(entry){
    cancel(entry);entries.delete(entry.el);entry.el.remove();
    if(!entries.size)returnFocus=null;
  }
  function dismiss(entry){
    if(entry.el.contains(document.activeElement)){
      const next=[...entries.values()].find(other=>other!==entry);
      const target=next?next.close:returnFocus;
      if(target?.isConnected&&!target.matches(":disabled")&&target.getClientRects().length
          &&getComputedStyle(target).visibility==="visible")target.focus();
    }
    remove(entry);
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
    const entry={el,close,timer:null,focused:false,hovered:false};
    close.addEventListener("click",()=>dismiss(entry));
    el.addEventListener("focusin",event=>{
      if(!region.contains(event.relatedTarget))returnFocus=event.relatedTarget||null;
      entry.focused=true;schedule(entry);
    });
    el.addEventListener("focusout",event=>{if(!el.contains(event.relatedTarget)){entry.focused=false;schedule(entry)}});
    el.addEventListener("pointerenter",()=>{entry.hovered=true;schedule(entry)});
    el.addEventListener("pointerleave",()=>{entry.hovered=false;schedule(entry)});
    el.append(msg,close);entries.set(el,entry);region.append(el);schedule(entry);
  }
  // For other small scripts of this page. Live is hidden while another pane is open, and this must be seen there too.
  globalThis.scToast=(kind,text)=>{const live=region.closest("#dashboard");if(live)live.after(region);show(kind,text)};
  new MutationObserver(()=>{
    const cur=state.textContent||"";if(cur===prev)return;
    const was=prev;prev=cur;
    if(cur===L.error)show("error",MSG.error);
    else if(cur===L.offline)show("warn",MSG.warn);
    else if(cur===L.idle&&was===L.playing)show("info",MSG.info);
  }).observe(state,{childList:true,characterData:true,subtree:true});
})();
"""


def messages() -> dict[str, str]:
    """The fixed titles for the three toast kinds, from the shared vocabulary."""
    return {"error": notifications.event_title(notifications.ERROR),
            "warn": notifications.event_title(notifications.DEVICE_LOST),
            "info": notifications.event_title(notifications.FINISHED)}


def style_and_script(*, labels: dict[str, str], max_toasts: int, hide_ms: int,
                     titles: dict[str, str]) -> str:
    """The served style, live region and script, byte-identical to #3360 output."""
    script = (SCRIPT.replace("__LABELS__", json.dumps(labels))
              .replace("__MAX__", str(max_toasts)).replace("__HIDE__", str(hide_ms))
              .replace("__ERR__", titles["error"]).replace("__LOST__", titles["warn"])
              .replace("__FIN__", titles["info"]))
    return (f'<style>{CSS}</style><div id="toastRegion" role="status" aria-live="polite"></div>'
            f'<script type="text/javascript">{script}</script>')
