"""One owner for the main-button tag: every command button gets data-entry-action (#9978).

Command buttons are built by many panes, some only at run time, so they are tagged where they
land. What is not a main action is named once below: chrome, tabs, state toggles, row controls,
destructive and minor transfer controls. Add data-entry-skip to opt any other button out.
"""
from __future__ import annotations

SKIP = ("#appBar *,#dashboard>nav *,.tiny,.vote,.video-fold,.media-delete,[role=tab],[role=option],"
        "[aria-pressed],[data-entry-skip],#smartUploadPause,#smartUploadForget,#smartShareImportPause,#mediaMore")

JS = r"""
(()=>{
  const skip=%r;
  const tag=b=>{if(b.textContent.trim().length>1&&!b.matches(skip))b.setAttribute("data-entry-action","true")};
  const scan=node=>{if(node.nodeType!==1)return;if(node.matches("button"))tag(node);node.querySelectorAll("button").forEach(tag)};
  scan(document.body);
  new MutationObserver(records=>{for(const r of records){r.addedNodes.forEach(scan);const b=r.target.closest?.("button");if(b)tag(b)}})
    .observe(document.body,{childList:true,subtree:true});
})();
""" % SKIP
