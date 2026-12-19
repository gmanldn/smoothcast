"""Local resume must be driven by the current media's actual metadata readiness."""
import shutil

import pytest

from portal_local_preview import SCRIPT


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        try:
            instance = pw.chromium.launch(headless=True, executable_path=shutil.which("chromium"),
                                          args=["--disable-background-networking"])
        except Exception as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(service_workers="block")
    page = context.new_page()
    page.route("**/*", lambda route: route.abort())
    page.set_content('<video></video><button id="seek" disabled>Seek</button><output></output>')
    block = 'video.addEventListener("loadedmetadata",' + SCRIPT.split(
        'video.addEventListener("loadedmetadata",', 1)[1].split(
        'video.addEventListener("play",', 1)[0]
    page.add_script_tag(content='''
const video=document.querySelector('video');
let running=true,metadataReady=false,startAt=70,wantsPlayback=false;
const state={readyState:0,duration:10,currentTime:0};
for(const key of Object.keys(state))Object.defineProperty(video,key,{get:()=>state[key],set:v=>state[key]=v,configurable:true});
video.setAttribute('src','/synthetic');
function localReady(){return running&&video.hasAttribute('src')&&!video.hidden}
function applyPicture(){}
function syncControls(){document.querySelector('#seek').disabled=!metadataReady}
function note(text){document.querySelector('output').textContent=text}
window.deliver=patch=>{Object.assign(state,patch);video.dispatchEvent(new Event('loadedmetadata'))};
''' + block)
    yield page
    context.close()


def test_stale_metadata_does_not_consume_resume_position(page):
    page.evaluate("deliver({readyState:0,duration:10})")
    assert page.locator("#seek").is_disabled()
    assert page.evaluate("video.currentTime") == 0
    assert page.locator("output").text_content() == ""
    page.evaluate("deliver({readyState:1,duration:120})")
    assert page.locator("#seek").is_enabled()
    assert page.evaluate("video.currentTime") == 70
    assert page.locator("output").text_content().startswith("Paused here")


@pytest.mark.parametrize("inactive", ["video.hidden=true", "running=false", "video.removeAttribute('src')"])
def test_inactive_media_cannot_consume_resume_position(page, inactive):
    page.evaluate(inactive)
    page.evaluate("deliver({readyState:1,duration:120})")
    assert page.locator("#seek").is_disabled()
    assert page.evaluate("video.currentTime") == 0
    assert page.locator("output").text_content() == ""


def test_ready_shorter_source_clamps_resume_to_its_actual_duration(page):
    page.evaluate("deliver({readyState:1,duration:12})")
    assert page.locator("#seek").is_enabled()
    assert page.evaluate("video.currentTime") == pytest.approx(11.95)
    page.evaluate("deliver({readyState:4,duration:12,currentTime:6})")
    assert page.evaluate("video.currentTime") == 6


@pytest.mark.parametrize("transition,expected", [
    ("", "Press play in the local player to begin."),
    ("wantsPlayback=false;note('Paused here')", "Paused here"),
    ("state.paused=false;note('Playing here')", "Playing here"),
    ("state.ended=true;note('Finished here')", "Finished here"),
    ("epoch++;note('New source')", "New source"),
    ("running=false;note('Stopped here')", "Stopped here"),
    ("state.error={code:3};note('Decode failed')", "Decode failed"),
])
def test_delayed_play_rejection_respects_current_transport(browser, transition, expected):
    context = browser.new_context(service_workers="block")
    try:
        page = context.new_page()
        page.route("**/*", lambda route: route.abort())
        page.set_content('<video></video><output></output>')
        block = 'async function attachMedia(' + SCRIPT.split(
            'async function attachMedia(', 1)[1].split('async function prepareLocal(', 1)[0]
        page.add_script_tag(content='''
const video=document.querySelector('video');
let epoch=1,startAt=0,metadataReady=false,wantsPlayback=true,running=true;
const state={paused:true,ended:false,error:null};
for(const key of Object.keys(state))Object.defineProperty(video,key,{get:()=>state[key]});
function localReady(){return running&&video.hasAttribute('src')&&!video.hidden}
function localTransportLive(){return localReady()&&!video.ended&&!video.error}
function syncControls(){}
function note(text){document.querySelector('output').textContent=text}
let rejectPlay;
video.play=()=>new Promise((_,reject)=>{rejectPlay=reject});
''' + block)
        page.evaluate("window.pending=attachMedia('/synthetic',0,epoch);void 0")
        page.evaluate(transition or "void 0")
        page.evaluate("async()=>{rejectPlay(new DOMException('Rejected','AbortError'));await window.pending}")
        assert page.locator('output').text_content() == expected
    finally:
        context.close()
