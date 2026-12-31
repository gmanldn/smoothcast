"""Compact Video tab built from validated host settings (#6343, regrouped in #9493).

The pane mirrors existing host controls. It owns no settings state and routes
changes through the same authorization, validation and save path as Settings.
Six groups: two for this screen (picture, inspect and capture) and four for the
Cast (picture, shape, quality, engine). Tools added in #9493 live in
``portal_video_tools``; every tooltip's use case comes from ``portal_video_guide``.
"""
from __future__ import annotations

from html import escape
from typing import cast

import portal_video_guide as guide
import portal_video_scopes as scopes
import portal_video_tools as tools
import settings_catalog

ADJUSTMENT_KEYS = ("picture_brightness", "picture_contrast", "picture_saturation", "picture_hue")
AUTO_KEYS = ("auto_crop", "auto_deinterlace")
# Group id (see portal_video_guide.GROUPS) -> the Cast settings it holds besides the colour and automatic rows.
VIDEO_GROUPS = (
    ("videoGroupCast", ("picture_enhancement",)),
    ("videoGroupShape", ("rotation", "aspect_override")),
    ("videoGroupQuality", ("quality_auto", "quality", "direct", "keep_streaming")),
    ("videoGroupEngine", ("lower_ffmpeg_priority", "cache_cap_mb", "hls_port")),
)
VIDEO_KEYS = (*ADJUSTMENT_KEYS, *AUTO_KEYS, *(key for _, keys in VIDEO_GROUPS for key in keys))
CLEAN_KEYS = VIDEO_GROUPS[0][1]
VIDEO_DESCRIPTIONS = {
    "picture_brightness": "Brightens or darkens the image. Zero keeps the source unchanged.",
    "picture_contrast": "Separates highlights from shadows. One keeps the source unchanged.",
    "picture_saturation": "Changes colour intensity. One keeps the source unchanged.",
    "picture_hue": "Rotates colour hues to correct a colour cast. Zero keeps the source unchanged.",
    "auto_crop": "Detects and removes baked-in black bars before transcoding; adds startup analysis time.",
    "auto_deinterlace": "Reduces combing on interlaced footage. Progressive video is left untouched.",
}

STYLE = r"""<style>
#videoPanel{min-width:0}
#videoPanel .video-adjustments{margin:var(--sc-space-md) 0;padding:var(--sc-space-md);border:1px solid color-mix(in srgb,var(--accent) 44%,var(--line));border-radius:var(--sc-radius-md);background:linear-gradient(155deg,color-mix(in srgb,var(--accent) 8%,var(--card)),var(--card) 65%)}
#videoPanel .video-adjustments-head{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:var(--sc-space-sm);margin-bottom:var(--sc-space-sm)}
#videoPanel .video-adjustments h3,#videoPanel .video-card h3{margin:0;font-size:1rem}
#videoPanel .video-adjustments-head p{margin:0;color:var(--muted);font-size:.78rem}
#videoPanel .video-adjustment-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));gap:0 var(--sc-space-sm)}
#videoPanel .video-adjustment,#videoPanel .video-row{min-width:0;padding:var(--sc-space-sm) 0;border-bottom:1px solid color-mix(in srgb,var(--line) 60%,transparent)}
#videoPanel .video-adjustment-head,#videoPanel .video-row-head{display:flex;align-items:center;justify-content:space-between;gap:var(--sc-space-sm)}
#videoPanel .video-adjustment-head label,#videoPanel .video-row label{font-weight:650}
#videoPanel .video-adjustment-controls{display:grid;grid-template-columns:minmax(0,1fr) 5.5rem;align-items:center;gap:var(--sc-space-sm);margin-top:var(--sc-space-xs)}
#videoPanel input[data-video-range]{width:100%;min-width:0;min-height:44px;margin:0;accent-color:var(--accent)}
#videoPanel input[data-video-mirror][type=number]{width:100%;min-width:0;min-height:44px}
#videoPanel .video-auto-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,18rem),1fr));gap:var(--sc-space-xs) var(--sc-space-sm);margin-top:var(--sc-space-sm);padding-top:var(--sc-space-sm);border-top:1px solid var(--line)}
#videoPanel .video-group:has(>.video-row):not([hidden]):not([data-video-miss]){display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,20rem),1fr));column-gap:var(--sc-space-md);align-items:start}
#videoPanel .video-group:has(>.video-row)>.video-group-head{grid-column:1/-1}
#videoPanel .video-auto-grid .video-row{padding:0;border:0}
#videoPanel .video-row input[type=checkbox]{flex:none;width:1.05rem;height:1.05rem;accent-color:var(--accent)}
#videoPanel .video-tooltip{display:block;color:var(--muted);font-size:.76rem;line-height:1.4}
#videoPanel .video-help{margin-top:var(--sc-space-xs);font-size:.77rem}
#videoPanel .video-help summary{cursor:pointer;color:var(--muted)}
#videoPanel .video-row-head{flex-wrap:wrap}
#videoPanel .video-row-head label{flex:1 1 8rem;min-width:0;overflow-wrap:anywhere}
#videoPanel .video-row-head select,#videoPanel .video-row-head input[type=number]{flex:1 1 7rem;width:auto;max-width:100%}
#videoPanel .video-tools{display:flex;flex-wrap:wrap;gap:var(--sc-space-xs);align-items:center}
#videoPanel .video-tools button{min-height:44px}
#videoPanel .video-local{margin-bottom:var(--sc-space-md)}
#videoPanel .video-local-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:var(--sc-space-xs) var(--sc-space-sm)}
#videoPanel .video-local-grid label{display:grid;gap:var(--sc-space-xs)}
#videoPanel .video-local-grid input,#videoPanel .video-local-grid select{min-width:0;width:100%;min-height:44px}
#videoPanel .video-local-grid output{font-variant-numeric:tabular-nums}
#videoPanel .video-status{color:var(--muted);font-size:.8rem}
#videoPanel .video-signal{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr));gap:var(--sc-space-xs);margin-bottom:var(--sc-space-sm);font-size:.78rem;color:var(--muted)}
#videoPanel .video-signal strong{display:block;color:var(--text);font-variant-numeric:tabular-nums}
#videoPanel .video-groups{columns:22rem;column-gap:var(--sc-space-md);margin-top:var(--sc-space-sm)}
#videoPanel .video-card{break-inside:avoid;min-width:0;margin:0 0 var(--sc-space-md);padding:var(--sc-space-md);border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--card)}
#videoPanel .video-card h3{margin-bottom:var(--sc-space-xs)}
#videoPanel .video-row:last-child{padding-bottom:0;border-bottom:0}
#videoPanel .video-row select{width:100%;min-width:0;min-height:44px;margin-top:var(--sc-space-xs)}
#videoPanel .video-reset{min-height:44px;margin:0}
#videoPanel .video-state{display:block;min-height:1.2em;margin-top:var(--sc-space-xs);color:var(--muted);font-size:.78rem}
@media(max-width:36rem){#videoPanel .video-groups{columns:1}#videoPanel .video-adjustments{padding:var(--sc-space-sm)}}
/* #compact: Help is a "?" beside its control, not a row of its own. */
#videoPanel .video-adjustment,#videoPanel .video-row{display:grid;grid-template-columns:minmax(0,1fr) auto;column-gap:var(--sc-space-xs);align-items:center;align-content:start;padding:var(--sc-space-xs) 0}
#videoPanel .video-adjustment-head,#videoPanel .video-row-head{grid-column:1;grid-row:1;min-width:0}
#videoPanel .video-adjustment-controls{display:contents}
#videoPanel input[data-video-range]{grid-column:1;grid-row:2}
#videoPanel .video-adjustment input[type=number]{grid-column:2;grid-row:2;width:4.5rem}
#videoPanel .video-help{grid-column:2;grid-row:1;justify-self:end;margin:0}
#videoPanel .video-help[open]{grid-column:1/-1;grid-row:auto;justify-self:stretch}
#videoPanel .video-help summary{list-style:none;background-image:none;display:flex;align-items:center;justify-content:center;width:1.5rem;height:1.5rem;min-height:0;margin-left:auto;padding:0;border:1px solid var(--line);border-radius:var(--sc-radius-pill);font-size:0}
#videoPanel .video-help summary::-webkit-details-marker{display:none}
#videoPanel .video-help summary::before{content:none}
#videoPanel .video-help summary::after{content:"?";position:static;width:auto;height:auto;margin:0;padding:0;border:0;transform:none;rotate:none;font-size:.8rem;font-weight:700}
#videoPanel .video-local-grid small{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#videoPanel .video-local-grid>label{min-width:0;grid-template-columns:minmax(0,1fr)}
#videoPanel .video-local-grid input{margin:0;box-sizing:border-box}
#videoPanel .video-local-grid:last-child label{max-width:14rem}
#videoPanel .video-adjustments,#videoPanel .video-card{margin:var(--sc-space-sm) 0;padding:var(--sc-space-sm)}
#videoPanel .video-auto-grid{margin-top:var(--sc-space-xs);padding-top:var(--sc-space-xs)}
#videoPanel h4{margin:var(--sc-space-sm) 0 var(--sc-space-xs);font-size:.9rem}
#videoPanel .video-groups{margin-top:0;column-gap:var(--sc-space-sm)}
#videoPanel .video-signal{grid-template-columns:repeat(auto-fit,minmax(min(100%,6.5rem),1fr));margin-bottom:var(--sc-space-xs)}
@media(pointer:coarse),(max-width:760px){#videoPanel .video-help summary{width:2.75rem;height:2.75rem}}
</style>"""


def _descriptor(key: str) -> settings_catalog.HostControl:
    try:
        return settings_catalog.HOST_CONTROLS[key]
    except KeyError as exc:
        raise ValueError(f"Unknown Video setting: {key}") from exc


def _help(key: str, item: settings_catalog.HostControl) -> str:
    description = VIDEO_DESCRIPTIONS.get(key, cast(str, item["description"]))
    reason = settings_catalog.ADVANCED_SETTING_REASONS.get(key)
    if key == "direct":
        description = "Send a compatible file unchanged; sound filters and rotation may require conversion."
        reason = "Disable to force conversion when a TV or speaker cannot play an otherwise compatible file."
    text = f'{description} Default: {item["default"]}. {item["apply_timing"]}'
    text = f"{text} {reason}" if reason else text
    use = guide.use_text(key)
    return f"{text} {use}" if use else text


def _adjustment(key: str) -> str:
    item = _descriptor(key)
    low, high = float(cast(float, item["min"])), float(cast(float, item["max"]))
    step, default = float(cast(float, item["step"])), float(cast(float, item["default"]))
    unit, label = cast(str, item.get("unit", "")), cast(str, item["title"])
    title, hint = escape(f"{label} ({unit})" if unit else label), f"videoSetting-{key}-help"
    help_text = _help(key, item)
    common = (f'data-video-mirror="hostSetting-{key}" data-video-key="{key}" '
              f'data-default="{default:g}" aria-describedby="{hint}" title="{escape(help_text, quote=True)}" disabled')
    return (
        f'<div class="video-adjustment"><div class="video-adjustment-head">'
        f'<label for="videoRange-{key}">{title}</label><output id="videoValue-{key}" '
        f'for="videoRange-{key} videoNumber-{key}">{default:g}{escape(unit)}</output></div>'
        f'<div class="video-adjustment-controls">'
        f'<input id="videoRange-{key}" type="range" min="{low:g}" max="{high:g}" step="{step:g}" value="{default:g}" '
        f'data-video-range="{key}" {common} aria-label="{title} slider">'
        f'<input id="videoNumber-{key}" type="number" min="{low:g}" max="{high:g}" step="{step:g}" value="{default:g}" '
        f'{common} aria-label="{title} value">'
        f'<details class="video-help"><summary>Help</summary><small class="video-tooltip" id="{hint}">{escape(help_text)}</small></details></div></div>'
    )


def _row(key: str) -> str:
    item = _descriptor(key)
    label = escape(cast(str, item["title"]))
    help_text, hint = _help(key, item), f"videoSetting-{key}-help"
    common = (f'data-video-mirror="hostSetting-{key}" data-video-key="{key}" '
              f'data-default="{escape(str(item["default"]), quote=True)}" aria-describedby="{hint}" '
              f'title="{escape(help_text, quote=True)}" disabled')
    if item["kind"] == "boolean":
        control = f'<input id="videoSetting-{key}" type="checkbox" {common}>'
    elif item["kind"] == "choice":
        options = "".join(
            f'<option value="{escape(str(value), quote=True)}">{escape(str(option))}</option>'
            for option, value in settings_catalog._choices_for(key, item)
        )
        control = f'<select id="videoSetting-{key}" {common}>{options}</select>'
    elif item["kind"] == "number":
        low, high, step = float(item["min"]), float(item["max"]), float(item["step"])
        control = (f'<input id="videoSetting-{key}" type="number" min="{low:g}" max="{high:g}" '
                   f'step="{step:g}" {common}>')
    else:
        raise ValueError(f"Unsupported Video setting type: {key} ({item['kind']})")
    return (
        f'<div class="video-row"><div class="video-row-head">'
        f'<label for="videoSetting-{key}">{label}</label>{control}</div>'
        f'<details class="video-help"><summary>Help</summary><small class="video-tooltip" id="{hint}">{escape(help_text)}</small></details></div>'
    )


def _group(gid: str, keys: tuple[str, ...]) -> str:
    return tools.group_open(gid) + "".join(_row(key) for key in keys) + "</section>"


# Presets are conservative local looks, not scene analysis or HDR conversion.
LOCAL_FIELDS = (
    ("Brightness", "-0.5", "0.5", "0.05", "0", "Lift dark pictures; reduce for washed-out shadows."),
    ("Contrast", "0.5", "1.5", "0.05", "1", "Increase separation of light and dark; reduce if detail clips."),
    ("Saturation", "0", "2", "0.05", "1", "Control colour intensity; zero makes greyscale."),
    ("Hue", "-180", "180", "5", "0", "Correct a colour cast; zero preserves the original colours."),
)


def _local_console() -> str:
    sliders = "".join(
        f'<label for="videoLocal{name}">{name}<input id="videoLocal{name}" type="range" '
        f'data-video-local="localPicture{name}" min="{low}" max="{high}" step="{step}" value="{neutral}" '
        f'title="{escape(guide.LOCAL_TIPS["videoLocal" + name], quote=True)}" disabled>'
        f'<output id="videoLocal{name}Value">{neutral}</output>'
        f'<small>{escape(help_text)}</small></label>'
        for name, low, high, step, neutral, help_text in LOCAL_FIELDS
    )
    def tip(element: str) -> str:
        return escape(guide.LOCAL_TIPS[element], quote=True)

    def signal(label: str, element: str, what: str, use: str) -> str:
        return (f'<span title="{escape(guide.tip(what, use), quote=True)}">{label} '
                f'<strong id="{element}">Unavailable</strong></span>')

    looks = "".join(
        f'<button type="button" data-video-look="{key}" disabled title="{escape(guide.LOOK_TIPS[key], quote=True)}">{label}</button>'
        for key, label in (("neutral", "Original"), ("cinema", "Cinema"), ("vivid", "Vivid"), ("night", "Night"), ("mono", "Mono")))
    screen = (
        tools.group_open("videoGroupScreen", "videoLocalHeading") + tools.monitor_html()
        + scopes.monitor_extras_html()
        + '<p id="videoLocalStats" class="video-status">Start Play Locally in Live to enable picture controls.</p>'
        '<div class="video-tools" aria-label="Local picture presets">' + looks + '</div>'
        f'<div class="video-local-grid">{sliders}'
        f'<label for="videoLocalFit">Image fit<select id="videoLocalFit" data-video-local="localPictureFit" disabled '
        f'title="{tip("videoLocalFit")}">'
        '<option value="contain">Fit entire picture</option><option value="cover">Crop to fill</option>'
        '<option value="fill">Stretch</option></select></label>'
        f'<label for="videoLocalAspect">Viewport<select id="videoLocalAspect" data-video-local="localPictureAspect" disabled '
        f'title="{tip("videoLocalAspect")}">'
        '<option value="16:9">16:9</option><option value="4:3">4:3</option>'
        '<option value="21:9">21:9</option></select></label></div>'
        '<div class="video-tools" aria-label="Local picture reset">'
        f'<button id="videoLocalReset" type="button" class="secondary" disabled title="{tip("videoLocalReset")}">'
        'Reset local picture</button></div>'
        + tools.view_tools_html() + '</section>')
    inspect = (
        tools.group_open("videoGroupInspect")
        + '<div class="video-signal" aria-label="Local playback measurements">'
        + signal("State", "videoLocalState", "What the player on this device is doing right now.",
                 "the film has stopped and you want to know whether it is paused, loading or has failed.")
        + signal("Position", "videoLocalPosition", "Where you are in the film, in seconds.",
                 "you need an exact time to note or to share.")
        + signal("Duration", "videoLocalDuration", "How long the player says the film is; live streams have no end.",
                 "the time bar looks wrong and you want to check the length.")
        + signal("Buffered ahead", "videoLocalBuffer", "How much film is already downloaded ahead of where you are; gaps are not counted.",
                 "playback keeps pausing: a number near zero means the network or the conversion cannot keep up.")
        + signal("Seek window", "videoLocalSeekWindow", "The stretch of the film you can jump within right now.",
                 "jumping forward does nothing: you can only jump inside this range until more has loaded.")
        + signal("Frame loss", "videoLocalFrameLoss", "The share of frames this device skipped since the film loaded.",
                 "movement looks jerky: a few percent or more means this device is struggling; try a lower quality.")
        + '</div><h4>Local playback inspection</h4>'
        '<div class="video-tools" aria-label="Local playback inspection">'
        f'<button id="videoLocalBack" type="button" class="secondary" disabled title="{tip("videoLocalBack")}">−10 s</button>'
        f'<button id="videoLocalFramePrev" type="button" class="secondary" disabled title="{tip("videoLocalFramePrev")}">−33 ms</button>'
        f'<button id="videoLocalFrameNext" type="button" class="secondary" disabled title="{tip("videoLocalFrameNext")}">+33 ms</button>'
        f'<button id="videoLocalForward" type="button" class="secondary" disabled title="{tip("videoLocalForward")}">+10 s</button></div>'
        '<div class="video-local-grid"><label for="videoLocalRate">Playback speed'
        f'<select id="videoLocalRate" disabled title="{tip("videoLocalRate")}">'
        '</select></label></div>' + tools.capture_tools_html() + scopes.scopes_html() + '</section>')
    return screen + inspect


def panel_html() -> str:
    """Render Video controls from the host catalogue, with one real source of truth."""
    return STYLE + tools.STYLE + scopes.STYLE + (
        '<section id="videoPanel" aria-labelledby="videoHeading">'
        '<div class="room-heading"><h2 id="videoHeading" class="pane-title" tabindex="-1">Video</h2></div>'
        '<p class="section-desc">Picture tools for this screen, then everything that shapes the Cast. '
        'Rest on any control to see what it does and when to use it.</p>'
        + tools.jump_html() + _local_console()
        + tools.group_open("videoGroupCast", "videoAdjustmentsHeading")
        + '<section class="video-adjustments" aria-label="Cast colour">'
        '<div class="video-adjustments-head"><p>Neutral values preserve the source picture.</p>'
        '<button id="videoReset" class="secondary video-reset" type="button" disabled '
        'title="Puts brightness, contrast, saturation and hue for the Cast back to neutral. '
        'Use it when a film looks wrong and you suspect an old adjustment.">Reset picture</button></div>'
        + tools.cast_looks_html()
        + f'<div class="video-adjustment-grid">{"".join(_adjustment(key) for key in ADJUSTMENT_KEYS)}</div>'
        '<h4>Filters and automatic processing</h4>'
        f'<div class="video-auto-grid">{"".join(_row(key) for key in (*AUTO_KEYS, *CLEAN_KEYS))}</div></section></section>'
        + "".join(_group(gid, keys) for gid, keys in VIDEO_GROUPS[1:])
        + '<small id="videoSettingsStatus" class="video-state" role="status" aria-live="polite">'
        'Open this page on the SmoothCast computer to change video settings.</small></section>'
    ) + SCRIPT + tools.SCRIPT + scopes.SCRIPT


SCRIPT = r"""<script>
(()=>{
  const get=id=>document.getElementById(id),panel=get("videoPanel"),dash=get("dashboard");
  if(!panel||!dash||typeof MutationObserver!=="function")return;
  const mirrors=[...panel.querySelectorAll("[data-video-mirror]")];
  const ranges=mirrors.filter(el=>el.type==="range");
  const local=[...panel.querySelectorAll("[data-video-local]")];
  const looks=[...panel.querySelectorAll("[data-video-look]")];
  const status=get("videoSettingsStatus"),reset=get("videoReset"),host=get("hostSettingsControls");
  const video=get("localPreviewVideo"),picture=get("localPicture");
  const actions=[
    ["videoLocalReset","localPictureReset"],["videoLocalBack","localPreviewBack"],
    ["videoLocalFramePrev","localPreviewFramePrev"],["videoLocalFrameNext","localPreviewFrameNext"],
    ["videoLocalForward","localPreviewForward"]
  ].map(([mine,real])=>[get(mine),get(real)]);
  const rate=get("videoLocalRate"),realRate=get("localPreviewRate");
  if(rate&&realRate)rate.replaceChildren(...Array.from(realRate.options,o=>o.cloneNode(true)));
  const colourNames=["Brightness","Contrast","Saturation","Hue"];
  const presets={neutral:[0,1,1,0],cinema:[0,1.1,0.9,0],vivid:[0.05,1.1,1.2,0],night:[-0.1,0.9,0.9,0],mono:[0,1,0,0]};
  const text=(node,value)=>{if(node&&node.textContent!==value)node.textContent=value};
  const flag=(node,name,value)=>{if(node&&node[name]!==value)node[name]=value};
  const fire=(node,type)=>node.dispatchEvent(new Event(type,{bubbles:true}));
  const source=mine=>get(mine.dataset.videoMirror);
  const authorized=real=>!!host&&!host.hidden&&!!real&&!real.disabled&&!!real.dataset.bound;
  const localActive=()=>!!video&&!video.hidden;
  const localReady=()=>localActive()&&!!picture&&!picture.hidden&&video.videoWidth>0&&!video.error;
  const actionReady=real=>localReady()&&!!real&&!real.disabled;
  const seconds=value=>Number.isFinite(value)&&value>=0?value.toFixed(1)+" s":"Unavailable";
  function mediaRange(key,position){
    if(!Number.isFinite(position)||position<0)return null;
    try{
      const ranges=video[key];
      if(!ranges)return null;
      for(let i=0;i<ranges.length;i++){
        const start=ranges.start(i),end=ranges.end(i);
        if(!Number.isFinite(start)||!Number.isFinite(end)||start<0||end<start)return null;
        if(start<=position&&position<=end)return [start,end];
      }
      return [];
    }catch(_error){return null}
  }
  function frameQuality(){
    try{
      const quality=video.getVideoPlaybackQuality?.();
      const total=quality?.totalVideoFrames,dropped=quality?.droppedVideoFrames;
      return Number.isSafeInteger(total)&&Number.isSafeInteger(dropped)&&
        dropped>=0&&total>=dropped?[dropped,total]:null;
    }catch(_error){return null}
  }
  const shown=()=>dash.getAttribute("data-room-blade")==="videoPanel";
  let queued=false,resetting=false,resetError="";
  function request(){
    if(queued||!shown())return;
    queued=true;requestAnimationFrame(()=>{queued=false;if(shown())sync()});
  }
  window.scVideoTabSync=request;
  function sync(){
    let editable=false;
    for(const mine of mirrors){
      const real=source(mine),usable=authorized(real)&&!resetting;
      flag(mine,"disabled",!usable);
      if(!real)continue;
      editable=editable||usable;
      if(document.activeElement!==mine){
        if(mine.type==="checkbox")flag(mine,"checked",real.checked);
        else if(real.value!==""&&mine.value!==real.value)mine.value=real.value;
      }
      const output=get("videoValue-"+mine.dataset.videoKey);
      if(output)text(output,real.value+(mine.dataset.videoKey==="picture_hue"?"°":""));
    }
    flag(reset,"disabled",resetting||!editable||!ranges.every(m=>authorized(source(m)))||typeof window.scSavePictureDefaults!=="function");
    const hostStatus=get("hostSettingsStatus")?.textContent;
    text(status,resetError||(!host||host.hidden?"Open this page on the SmoothCast computer to change Cast settings.":hostStatus||"Host settings loading…"));
    const ready=localReady();
    for(const mine of local){
      const real=get(mine.dataset.videoLocal);
      flag(mine,"disabled",!ready||!real||real.disabled);
      if(ready&&real&&document.activeElement!==mine)mine.value=real.value;
      text(get(mine.id+"Value"),ready&&real?real.value:"—");
    }
    for(const button of looks)flag(button,"disabled",!ready);
    for(const [mine,real] of actions)flag(mine,"disabled",!actionReady(real));
    flag(rate,"disabled",!actionReady(realRate));
    if(rate&&realRate&&document.activeElement!==rate)flag(rate,"value",realRate.value);
    const active=localActive(),metadata=active&&video.readyState>=1&&!video.error;
    const quality=ready&&!video.error?frameQuality():null;
    let stats="Start Play Locally in Live to enable picture controls.";
    if(active&&video.error)stats="Local playback error.";
    else if(ready){
      stats=video.videoWidth+" × "+video.videoHeight+" · "+video.playbackRate+"×";
      if(quality)stats+=" · "+quality[0]+" dropped / "+quality[1]+" frames";
    }else if(active)stats="Local picture measurements are not available yet.";
    text(get("videoLocalStats"),stats);
    const state=!active?"Unavailable":video.error?"Playback error":video.readyState===0?"Loading metadata":
      video.ended?"Ended":video.seeking?"Seeking":video.paused?"Paused":
      video.readyState<3?"Waiting for data":video.readyState>=3?"Playing":"Unavailable";
    const position=metadata?video.currentTime:NaN;
    // Only count the contiguous range containing the current playhead.
    const buffered=metadata?mediaRange("buffered",position):null;
    const seekable=metadata?mediaRange("seekable",position):null;
    const ahead=buffered===null?null:buffered.length?Math.max(0,buffered[1]-position):0;
    text(get("videoLocalState"),state);
    text(get("videoLocalPosition"),seconds(position));
    text(get("videoLocalDuration"),metadata?(video.duration===Infinity?"Indefinite":seconds(video.duration)):"Unavailable");
    text(get("videoLocalBuffer"),ahead===null?"Unavailable":seconds(ahead));
    text(get("videoLocalSeekWindow"),seekable?.length?seconds(seekable[0])+" – "+seconds(seekable[1]):"Unavailable");
    text(get("videoLocalFrameLoss"),quality&&quality[1]>0?(100*quality[0]/quality[1]).toFixed(1)+"%":"Unavailable");
  }
  function write(mine){
    const real=source(mine);
    if(resetting||!authorized(real)||!mine.checkValidity())return;
    resetError="";
    if(mine.type==="checkbox")real.checked=mine.checked;
    else{
      real.value=mine.value;
      const output=get("videoValue-"+mine.dataset.videoKey);  // show the typed value now, not at the next sync
      if(output)text(output,mine.value+(mine.dataset.videoKey==="picture_hue"?"°":""));
    }
    fire(real,"change");request();
  }
  mirrors.forEach(mine=>mine.addEventListener("change",()=>write(mine)));
  ranges.forEach(range=>range.addEventListener("input",()=>{
    const box=get("videoNumber-"+range.dataset.videoKey);
    if(!range.disabled&&box)box.value=range.value;
    text(get("videoValue-"+range.dataset.videoKey),range.value+(range.dataset.videoKey==="picture_hue"?"°":""));
  }));
  reset.addEventListener("click",async ()=>{
    if(reset.disabled||resetting)return;
    resetting=true;resetError="";sync();
    try{
      const ok=await window.scSavePictureDefaults(ranges.map(m=>[m.dataset.videoKey,m.dataset.default]));
      if(!ok)resetError="Picture reset incomplete. Review the host settings and try again.";
    } catch(error){resetError="Picture reset failed: "+String(error.message||error)}
    finally{resetting=false;request()}
  });
  function changeLocal(mine){
    const real=get(mine.dataset.videoLocal);
    if(!localReady()||!real||real.disabled||!mine.checkValidity())return;
    real.value=mine.value;fire(real,mine.type==="range"?"input":"change");request();
  }
  for(const mine of local)mine.addEventListener(mine.type==="range"?"input":"change",()=>changeLocal(mine));
  for(const button of looks)button.addEventListener("click",()=>{
    if(!localReady()||button.disabled)return;
    const values=presets[button.dataset.videoLook];
    if(!values)return;
    colourNames.forEach((name,i)=>{
      const mine=local.find(m=>m.dataset.videoLocal==="localPicture"+name);
      if(mine){mine.value=String(values[i]);changeLocal(mine)}
    });
  });
  for(const [mine,real] of actions)mine?.addEventListener("click",()=>{
    if(!shown()||mine.disabled||!actionReady(real))return;
    real.click();request();
  });
  rate?.addEventListener("change",()=>{
    if(!shown()||rate.disabled||!actionReady(realRate)||
        !Array.from(realRate.options).some(o=>o.value===rate.value&&!o.disabled))return;
    realRate.value=rate.value;fire(realRate,"change");request();
  });
  const watch=new MutationObserver(request);
  for(const node of [host,picture,video,realRate,...actions.map(([,real])=>real)])if(node)watch.observe(node,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:["hidden","disabled"]});
  if(host){host.addEventListener("input",request,true);host.addEventListener("change",request,true)}
  if(picture){picture.addEventListener("input",request,true);picture.addEventListener("change",request,true)}
  if(video)for(const event of ["loadstart","loadedmetadata","loadeddata","canplay","emptied","timeupdate","ratechange","resize","progress","waiting","stalled","playing","pause","seeking","seeked","ended","durationchange","error"])video.addEventListener(event,request);
  new MutationObserver(request).observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  request();
})();
</script>"""
