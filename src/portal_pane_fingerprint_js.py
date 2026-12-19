"""Page script: pure pane-fingerprint admission for update reloads (#6927, #8237).

Extracted from ``portal_page_js``. ``paneUnchanged`` and ``aheadUnchanged`` read only the
``CLIENT_SCHEMA`` and ``PAGE_PANES`` page constants plus the viewed pane attribute, and
fail closed on any missing or unknown fingerprint. GTK-free and dependency-free.
"""

from __future__ import annotations

SCRIPT = r"""// #6927: the pane on screen decides whether an update is worth announcing. Only an
// explicit, complete fingerprint match for the shared page and the viewed pane
// qualifies; anything missing or unknown is treated as changed.
function paneUnchanged(data){
  const next=data?.pane_builds;
  if(!next||typeof next!=="object"||data.client_schema!==CLIENT_SCHEMA)return false;
  const now=PAGE_PANES;
  if(!now||typeof now!=="object")return false;
  if(typeof next["*"]!=="string"||next["*"]!==now["*"])return false;
  const pane=document.getElementById("dashboard")?.getAttribute("data-room-blade")||"homePanel";
  return !(pane in now)||(typeof next[pane]==="string"&&next[pane]===now[pane]);
}
// The old host may announce the staged build's fingerprints before it restarts
// (status field ``candidate_panes``: {schema, panes}); same rules as paneUnchanged.
function aheadUnchanged(status){
  const c=status?.candidate_panes;
  return !!c&&typeof c==="object"&&paneUnchanged({pane_builds:c.panes,client_schema:c.schema});
}
"""
