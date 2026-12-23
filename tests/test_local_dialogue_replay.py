"""Local replay policy: real browser TextTracks, deterministic source-clock events."""
import os

import pytest

import portal_local_preview as local


def test_replay_controls_are_local_and_have_bounded_intervals():
    assert 'id="localDialogueReplay"' in local.HTML
    assert 'id="localDialogueLength"' in local.HTML
    assert 'type="button"' in local.HTML.split('id="localDialogueReplay"', 1)[1].split(">", 1)[0]
    assert 'endDialogue();epoch++' in local.SCRIPT
    assert 'endDialogue();preparedAttempted=true' in local.SCRIPT


@pytest.fixture
def page():
    if os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1":
        pytest.skip("explicit opt-in: installed Playwright Chromium")
    from playwright.sync_api import sync_playwright

    block = local.SCRIPT.split("// Dialogue replay is scoped", 1)[1]
    block = "// Dialogue replay is scoped" + block.split('video.addEventListener("playing",', 1)[0]
    keys = local.SCRIPT.split('root.addEventListener("keydown"', 1)[1].split("},true);", 1)[0]
    keys = 'root.addEventListener("keydown"' + keys + "},true);"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content(local.HTML)
            page.add_script_tag(content="""
const video=document.querySelector('video');let epoch=1,metadataReady=true;
video.setAttribute('src','/synthetic');
let noteText='';function note(s){noteText=s}
function localTransportLive(){return !video.hidden&&!video.error&&!video.ended}
video.hidden=false;
const state={currentTime:30,duration:100,seeking:false,paused:true,ended:false,error:null,playbackRate:1};
for(const key of Object.keys(state))Object.defineProperty(video,key,{get:()=>state[key],set:v=>state[key]=v,configurable:true});
window.drive=(patch,event)=>{Object.assign(state,patch);video.dispatchEvent(new Event(event))};
window.make=(mode='disabled')=>{const t=video.addTextTrack('subtitles','English','en');t.mode=mode;return t};
window.runReplay=()=>{const b=document.querySelector('#localDialogueReplay');b.disabled=false;b.click()};
const root=document.getElementById('localPreview');
function localReady(){return true}
function syncControls(){}
function seekLocal(){window.seekCalls=(window.seekCalls||0)+1}
function stepFrame(){}
""" + block + keys)
            yield page
        finally:
            browser.close()


def make_track(page, mode="disabled"):
    # Let the browser deliver the track-list events queued by setup before replay.
    page.evaluate("""async mode=>{
        window.t=make(mode);
        await new Promise(resolve=>setTimeout(resolve,0));
    }""", mode)


def test_replay_restores_on_source_time(page):
    make_track(page)
    page.evaluate("runReplay()")
    assert page.evaluate("[state.currentTime,state.paused,t.mode]") == [20, True, "showing"]
    page.evaluate("drive({seeking:true},'seeking');drive({seeking:false},'seeked');drive({currentTime:29.9},'timeupdate')")
    assert page.evaluate("t.mode") == "showing"
    page.evaluate("drive({currentTime:30},'timeupdate')")
    assert page.evaluate("t.mode") == "disabled"


def test_manual_caption_override_wins(page):
    make_track(page, "hidden")
    page.evaluate("runReplay()")
    assert page.evaluate("t.mode") == "showing"
    page.evaluate("t.mode='disabled';video.textTracks.dispatchEvent(new Event('change'));drive({currentTime:30},'timeupdate')")
    assert page.evaluate("t.mode") == "disabled"


def test_manual_seek_restores_captions(page):
    make_track(page, "hidden")
    page.evaluate("runReplay()")
    page.evaluate("drive({seeking:true},'seeking');drive({seeking:false},'seeked');drive({seeking:true,currentTime:70},'seeking')")
    assert page.evaluate("t.mode") == "hidden"


def test_already_visible_captions_remain_visible(page):
    make_track(page, "showing")
    page.evaluate("runReplay();drive({},'seeked');drive({currentTime:30},'timeupdate')")
    assert page.evaluate("t.mode") == "showing"


@pytest.mark.parametrize("duration,position,expected", [(100,3,0),(100,30,15),(None,30,30),(0,30,30)])
def test_bounds_and_no_caption_track(page, duration, position, expected):
    page.evaluate("""([d,p])=>{state.duration=d===null?Infinity:d;state.currentTime=p;replayLength.value="15";runReplay()}""",
                  [duration, position])
    assert page.evaluate("state.currentTime") == expected


def test_repeated_replay_owns_only_latest_interval(page):
    make_track(page, "hidden")
    page.evaluate("runReplay();drive({},'seeked');drive({currentTime:25},'timeupdate');runReplay();drive({},'seeked');drive({currentTime:25},'timeupdate')")
    assert page.evaluate("[state.currentTime,t.mode]") == [25, "hidden"]


def test_teardown_restores_before_source_changes(page):
    make_track(page)
    page.evaluate("runReplay();endDialogue();epoch++;video.setAttribute('src','/new')")
    assert page.evaluate("t.mode") == "disabled"


def test_speed_change_during_replay_keeps_captions_until_the_source_end(page):
    make_track(page, "hidden")
    page.evaluate("runReplay();drive({},'seeked')")
    page.evaluate("drive({playbackRate:2},'ratechange');drive({currentTime:25},'timeupdate')")
    assert page.evaluate("t.mode") == "showing"
    page.evaluate("drive({playbackRate:0.5},'ratechange');drive({currentTime:30},'timeupdate')")
    assert page.evaluate("t.mode") == "hidden"


def press(page, key, target="video", **init):
    return page.evaluate("""([key,target,init])=>{
        const el=target==='video'?video:document.getElementById('localDialogueReplay');
        el.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true,cancelable:true,...init}));
        return [state.currentTime,t.mode];
    }""", [key, target, init])


def test_r_on_the_focused_video_replays_and_other_contexts_do_not(page):
    make_track(page, "hidden")
    assert press(page, "r", target="button") == [30, "hidden"]
    assert press(page, "r", ctrlKey=True) == [30, "hidden"]
    assert press(page, "r", repeat=True) == [30, "hidden"]
    assert press(page, "R") == [20, "showing"]
    assert page.evaluate("window.seekCalls||0") == 0
