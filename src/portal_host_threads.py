"""Host-only Python thread liveness readout for the web Settings pane (#3187).

Web counterpart of the desktop Info tab "PYTHON THREADS" label. Read-only,
host session only, bounded, fetched on demand (no polling).
"""
from __future__ import annotations

import async_jobs

MAX_ROWS = 200

PANEL = r"""<details id="hostThreads" class="host-setting"><summary><strong>Python threads</strong> <span class="field-hint">Liveness of this program's own threads</span></summary>
<p id="hostThreadsSummary" class="field-hint" role="status">Open to sample live threads.</p>
<ol id="hostThreadsList" aria-label="Python threads" tabindex="0" style="list-style:none;margin:6px 0;padding:6px 10px;max-height:12em;overflow-y:auto;font:12px/1.5 ui-monospace,monospace"></ol>
<button id="hostThreadsRefresh" type="button" class="secondary">Refresh</button>
<span class="field-hint">Python-visible thread liveness only; native libraries and child processes are separate.</span></details>
"""

SCRIPT = r"""(()=>{
  const box=document.getElementById("hostThreads"),list=document.getElementById("hostThreadsList"),sum=document.getElementById("hostThreadsSummary");
  const refresh=document.getElementById("hostThreadsRefresh");
  if(!box||!list||!sum||!refresh)return;
  let busy=false;
  async function load(){
    if(busy||!box.open)return;busy=true;
    try{
      const d=await post("/api/update",{action:"threads"});
      list.replaceChildren(...d.rows.map(r=>{const li=document.createElement("li");li.textContent=r;return li}));
      sum.textContent=d.count+" Python threads reporting alive";
    }catch(error){sum.textContent=error.message||"Thread status is unavailable."}
    finally{busy=false}
  }
  box.addEventListener("toggle",()=>{if(box.open)void load()});
  refresh.addEventListener("click",()=>void load());
})();
"""


def threads_response(handler) -> None:
    """Answer ``POST /api/update {action: threads}`` for the host session only."""
    import portal_host_session
    if not portal_host_session.is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    rows = async_jobs.thread_inventory()
    handler._send(200, {"ok": True, "count": len(rows), "rows": list(rows[:MAX_ROWS])})
