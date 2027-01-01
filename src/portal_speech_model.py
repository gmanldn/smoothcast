"""Beside the setting that chooses the speech model: whether it is here, and the button that fetches it (#8530)."""
from __future__ import annotations

import json
from typing import Any

import speech_models

NO_ENGINE = "Install the speech engine first, in the transcript of a film."

_PANEL = """<div id="speechModel" style="grid-column:1/-1"><p id="speechModelStatus" class="field-hint" role="status"></p>
<div class="actions"><button type="button" data-entry-action="true" id="speechModelGet" class="secondary" hidden>Download</button></div>
<script type="text/javascript">
(()=>{
const get=id=>document.getElementById(id),box=get("speechModel"),status=get("speechModelStatus"),button=get("speechModelGet");
get("hostSetting-speech_model")?.closest("label").after(box);
let fetching=false,timer=0;
async function ask(op){
  if(typeof csrf==="undefined"||!csrf)return;
  clearTimeout(timer);
  try{
    const m=await post("/api/transcript",{op});
    fetching=Boolean(m.fetching);button.hidden=!m.name||m.here||!m.engine;
    button.textContent=fetching?"Cancel the download":"Download "+m.name+" ("+m.megabytes+" MB)";
    status.textContent=!m.name?"":m.here?m.name+" is on this computer.":fetching?"Downloading: "+m.fetching.done+" of "+m.fetching.total+" MB."
      :(m.error?m.error+" ":"")+"Not on this computer yet, so the standard model is used. "+(m.engine?m.about:m.why);
    if(fetching)timer=setTimeout(()=>ask("model"),2000);
  }catch(error){status.textContent=error.message||"The speech model could not be checked."}
}
button.addEventListener("click",async()=>{
  if(!fetching)return ask("model_get");
  try{await post("/api/transcript",{op:"install_cancel"})}catch{}
  return ask("model");
});
document.addEventListener("change",event=>{if(event.target.id==="hostSetting-speech_model")timer=setTimeout(()=>ask("model"),1500)});  // once it is saved
new IntersectionObserver(rows=>{if(rows.some(row=>row.isIntersecting))ask("model")}).observe(box);
})();
</script></div>"""


# In the transcript's own script: which model read it, when another would do better, and reading again.
TRANSCRIPT_JS = r"""const MODELS=__MODELS__;
function readWith(model){return MODELS[model]?" Read with the "+MODELS[model]+" speech model.":""}
function drawModel(host){
  const mine=host&&cues.length&&!info.youtube;
  get("transcriptAdvice").textContent=mine&&info.better===""&&info.language&&info.language!=="en"
    ?"The more accurate speech models make fewer mistakes in "+languageName(info.language)+". You can choose one in Settings, under Sound and subtitles.":"";
  get("transcriptBetter").hidden=!mine||info.state!=="finished"||!info.better||info.better===info.model;
  get("transcriptBetter").textContent="Transcribe again with the "+MODELS[info.better]+" model";
}
get("transcriptBetter").addEventListener("click",()=>{
  if(globalThis.confirm(get("transcriptBetter").textContent+"? The present text and its corrections go."))
    return control("start_full",{...(film?{}:{cast_session:info.cast_session}),again:true,sound:info.sound,...(info.asked?{language:info.asked}:{})});
});""".replace("__MODELS__", json.dumps({name: larger.title for name, larger in speech_models.LARGER.items()}))


def panel_html() -> str:
    return _PANEL


def answer(w: Any, engine: Any, op: str) -> dict[str, Any]:
    """What the settings show of the chosen model; ``model_get`` is the host's press to fetch it."""
    name = w._larger_model()
    if not name:
        return {"name": ""}
    if op == "model_get":
        engine.install_larger(name)
    larger = speech_models.LARGER[name]
    model, beware = larger.model, larger.beware and larger.beware + " "
    return {"name": model.name, "here": engine.has_larger(name), "engine": engine.ready(), "why": NO_ENGINE,
            "fetching": engine.install_view(), "error": engine.install_error, "megabytes": round(model.size / 1e6),
            "about": f"{model.name} takes about {larger.times} as long as the standard model and needs {larger.needs / 1e9:.1f} GB of free memory. {beware}It comes from {model.source}, {model.credit}. Licence: {model.licence}, {model.licence_url}."}
