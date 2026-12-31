"""Page script: the page's state as attributes on ``<html>``, for page-wide styles (#10333).

``html:has(...)`` and ``body:has(...)`` make the browser re-check the whole page whenever
any text in it changes. These attributes change only when the state itself does.

* ``data-sc-room``: the room is open (joined), not the sign-in page.
* ``data-sc-pane``: the id of the pane on show; absent on the opening Live view.
* ``data-sc-rail``: the wide section rail is collapsed.
* ``data-sc-chips``: the header shows the update button or file transfers.
* ``data-sc-now``: the header has a now-playing chip.
* ``data-sc-float``: the floating Prev / Stop / Next bar is on show.
"""

from __future__ import annotations

SCRIPT = r"""(()=>{
  const root=document.documentElement,node=id=>document.getElementById(id),dash=node("dashboard");
  if(!dash?.hasAttribute||!root?.toggleAttribute)return;
  const shown=id=>{const item=node(id);return !!item&&!item.hidden};
  const sync=()=>{
    const pane=dash.getAttribute("data-room-blade");
    if(pane===null)root.removeAttribute("data-sc-pane");
    else if(root.getAttribute("data-sc-pane")!==pane)root.setAttribute("data-sc-pane",pane);
    root.toggleAttribute("data-sc-room",!dash.hidden);
    root.toggleAttribute("data-sc-rail",dash.getAttribute("data-room-rail-collapsed")==="true");
    root.toggleAttribute("data-sc-chips",shown("updateBtn")||shown("barTransfers"));
    root.toggleAttribute("data-sc-now",shown("barNow"));
    root.toggleAttribute("data-sc-float",shown("floatBar"));
  };
  // Code that scrolls or measures straight after a change calls this; the observer catches the rest before paint.
  window.scPageFacts=sync;
  sync();
  if(typeof MutationObserver!=="function")return;
  const watch=new MutationObserver(sync);
  watch.observe(dash,{attributes:true,attributeFilter:["hidden","data-room-blade","data-room-rail-collapsed"]});
  for(const id of ["updateBtn","barTransfers","barNow","floatBar"]){
    const item=node(id);if(item)watch.observe(item,{attributes:true,attributeFilter:["hidden"]});
  }
})();
"""
