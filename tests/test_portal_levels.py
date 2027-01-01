"""Live master output meter: markup, styles and the dB→bar mapping (#5042).

Static checks always run; the mapping itself runs in node against the real page
helpers with a small element stub. The meter is advisory: a missing payload must
read as unavailable, never as silence or 0 dB.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

import portal
import portal_page_live_css

IDS = ("masterLevels", "levelsL", "levelsR", "levelsPeakL", "levelsPeakR",
       "levelsClip", "levelsText")


def _script() -> str:
    return portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def test_meter_markup_is_labelled_bounded_and_not_string_built():
    html = portal._HTML
    for ident in IDS:
        assert f'id="{ident}"' in html, ident
    assert portal._HTML.count('id="masterLevels"') == 1
    assert 'hidden role="group" aria-labelledby="levelsLabel"' in html  # off until a level exists
    assert "innerHTML" not in html


def _meter_rules() -> str:
    """Only the meter's own rules; other components own the rest of the sheet."""
    rules = re.findall(r"[^{}]*\.np-levels[^{}]*\{[^{}]*\}", portal_page_live_css.LIVE_CSS)
    assert rules, "the meter has no styles"
    return "\n".join(rules)


def test_meter_styles_are_compact_and_respect_reduced_motion():
    css = portal_page_live_css.LIVE_CSS
    assert "#playback .np-levels" in css and "#playback .np-levels-fill" in css
    assert "prefers-reduced-motion:reduce" in css
    # The bars animate only their width; no keyframes, no layout thrash. Scoped to the
    # meter's own rules: the shared stylesheet legitimately animates unrelated panes.
    meter = _meter_rules()
    assert "@keyframes" not in meter and "animation" not in meter
    transitions = re.findall(r"transition:([^;}]+)", meter)
    assert transitions, "the meter fill keeps its width transition"
    assert all(step.strip() == "none" or step.strip().startswith("width") for step in transitions), transitions
    reduced = css[css.index("@media(prefers-reduced-motion:reduce)"):]
    assert "#playback .np-levels-fill{transition:none}" in reduced   # settled, not animated


def test_status_applies_the_levels_field_without_a_new_poll():
    # Source-text only: read the page directly so the node-slice drift guard does not treat
    # this slice as node-fed through the shared _script() helper.
    script = portal._HTML
    assert "renderLevels(s.levels,s);" in script
    meter = script[script.index("function meterPercent"):script.index("function renderExternalCast")]
    assert "setInterval" not in meter and "fetch(" not in meter


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_meter_maps_levels_and_never_fakes_a_missing_one():
    script = _script()
    helpers = script[script.index("function meterPercent"):script.index("function renderExternalCast")]
    harness = """
function node(){return {hidden:true,textContent:"",style:{setProperty(k,v){this[k]=v}},
  classList:{toggles:[],toggle(c,on){this.toggles.push([c,on]);this.last=on}}}}
const els={};
function $(id){return els[id]||(els[id]=node())}
function monitorText(id,value){$(id).textContent=String(value)}
%s
const out={};
renderLevels({l:-18.3,r:-17.9,peak_l:-3.1,peak_r:-2.8,clip:false,floor:-60});
out.level=els.levelsL.style["--level"];out.peak=els.levelsPeakL.style["--peak"];
out.text=els.levelsText.textContent;out.clipHidden=els.levelsClip.hidden;
out.boxHidden=els.masterLevels.hidden;
renderLevels({l:-2.0,r:-2.0,peak_l:-0.5,peak_r:-0.5,clip:true,floor:-60});
out.clipText=els.levelsText.textContent;out.clipShown=els.levelsClip.hidden;
renderLevels({l:-2.0,r:-20,peak_l:-0.5,peak_r:-9,clip:true,clip_l:true,clip_r:false,floor:-60});
out.sideL=els.levelsL.classList.last;out.sideR=els.levelsR.classList.last;
renderLevels({l:-2.0,r:-2.0,peak_l:-0.5,peak_r:-0.5,clip:true,floor:-60});
out.oldHostL=els.levelsL.classList.last;out.oldHostR=els.levelsR.classList.last;
renderLevels(null);
out.nullClipL=els.levelsL.classList.last;
out.nullText=els.levelsText.textContent;out.nullLevel=els.levelsL.style["--level"];
renderLevels({l:-60,r:-60,peak_l:-60,peak_r:-60,clip:false,floor:-60});
out.silentText=els.levelsText.textContent;out.silentLevel=els.levelsL.style["--level"];
renderLevels({l:-12,r:-30,peak_l:-6,peak_r:-20,clip:false,floor:-60,provenance:"sender_estimate"});
out.estimated=els.levelsText.textContent;
renderLevels(null,{levels_note:"No level meter for YouTube."});
out.noteText=els.levelsText.textContent;out.noteBars=new Map(els.masterLevels.classList.toggles).get("unmeasurable");
renderLevels({l:-12,r:-30,peak_l:-6,peak_r:-20,clip:false,floor:-60},{levels_note:"stale"});
out.meteredText=els.levelsText.textContent;out.meteredBars=new Map(els.masterLevels.classList.toggles).get("unmeasurable");
process.stdout.write(JSON.stringify(out));
""" % helpers
    done = subprocess.run(["node", "-e", harness], capture_output=True, text=True,
                          check=True, timeout=60)
    out = json.loads(done.stdout)
    assert out["boxHidden"] is False                       # a payload reveals the meter
    assert out["level"] == "70%" and out["peak"] == "95%"  # -18.3 dB and -3.1 dB of -60..0
    assert out["text"] == "Left -18 dB, right -18 dB" and out["clipHidden"] is True
    assert out["clipText"].endswith("· clipping") and out["clipShown"] is False
    assert out["sideL"] is True and out["sideR"] is False   # each side latches on its own flag
    assert out["oldHostL"] is True and out["oldHostR"] is True  # no per-channel field: fall back to overall
    assert out["nullClipL"] is False                       # unavailable never shows clipping
    assert out["nullText"] == "Metering unavailable" and out["nullLevel"] == "0%"
    assert out["silentText"] == "Left ≤ −60 dBFS, right ≤ −60 dBFS" and out["silentLevel"] == "0%"
    assert out["estimated"] == "Estimated source level · Left -12 dB, right -30 dB"
    assert out["noteText"] == "No level meter for YouTube." and out["noteBars"] is True  # bars hidden
    assert out["meteredText"] == "Left -12 dB, right -30 dB" and out["meteredBars"] is False


def test_unmeasurable_sources_hide_the_empty_bars():
    assert "#playback .np-levels.unmeasurable .np-levels-pair{display:none}" in portal_page_live_css.LIVE_CSS


def test_live_output_controls_use_full_width_and_keep_hidden_state():
    from portal_page_finish_css import CSS
    assert "#playback .np-control-deck #masterLevels{" in CSS
    rule = CSS.split("#playback .np-control-deck #masterLevels{", 1)[1].split("}", 1)[0]
    assert "grid-column:1/-1" in rule and "flex-wrap:wrap" in rule
    assert "#playback .np-control-deck #masterLevels[hidden]," in CSS
    assert "#playback .np-control-deck #levelsClip[hidden]{display:none}" in CSS
    volume = CSS.split("#playback .np-control-deck .np-audio #volume{", 1)[1].split("}", 1)[0]
    assert "min-height:44px" in volume and "min-width:0" in volume
