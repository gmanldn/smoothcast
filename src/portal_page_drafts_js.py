"""Page script: what an update refresh waits for or carries over (#3155).

A fragment of the draft module in ``portal_page_update_js``, whose ``$`` and ``dirty`` it uses.
"""
from __future__ import annotations

SCRIPT = r"""  // Neither form is emptied once used, so what was used is remembered: it no longer waits.
  // The share link may be private: it holds the refresh and is never stored.
  const SEASON=["findSeasonShow","findSeasonNumber","findSeasonEpisodes"],used={share:"",season:""};
  const shareLink=()=>$("smartShareImportUrl")?.value?.trim()||"";
  const seasonForm=()=>{
    if($("findSeason")?.hidden||$("findLists")?.hidden)return "";
    const fields=SEASON.map($).filter(Boolean);
    return fields.some(field=>field.value.trim()!==(field.defaultValue??""))?fields.map(field=>field.value.trim()).join("\n"):"";
  };
  const unused=(name,value)=>!!value&&value!==used[name];
  $("findSeasonSearch")?.addEventListener?.("click",()=>{if($("findSeasonShow").value.trim())used.season=seasonForm()});
  let sending="";
  $("smartShareImport")?.addEventListener?.("click",()=>{sending=shareLink()});
  window.addEventListener?.("sc-smart-upload-stored",()=>{if(sending){used.share=sending;sending=""}});
  window.scHasDrafts=()=>dirty.size>0||["linkInput","liveLinkInput","projectCreateName"].some(id=>!!$(id)?.value?.trim())||
    unused("share",shareLink())||unused("season",seasonForm());
  const POOL_TABS=["mediaTabVideo","mediaTabMusic","mediaTabPictures","mediaTabOther"],POOL_FILTERS=["mediaSort","mediaAvailability","mediaSource"];
  const poolTab=()=>POOL_TABS.find(id=>$(id)?.getAttribute?.("aria-selected")==="true");
  const restorePool=pool=>{
    // The list reads the filters when it next draws. A choice this version lacks keeps its default.
    for(const id of POOL_FILTERS){
      const select=$(id);
      if([...(select?.options||[])].some(option=>option.value===pool?.[id]))select.value=pool[id];
    }
    if(POOL_TABS.includes(pool?.tab)&&pool.tab!==poolTab())$(pool.tab)?.click?.();
  };
"""
