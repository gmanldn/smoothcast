"""Actual DOM write budget and control projection for the local playback status path."""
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
    page.set_content('''<video></video><div id="controls">
      <button id="back"></button><button id="forward"></button><button id="replay"></button>
      <button id="framePrev"></button><button id="frameNext"></button>
      <p id="queueTitle" hidden></p><div id="queueAudioCard" hidden></div>
      <details id="picture"></details><button id="previous"></button><button id="nextItem"></button>
      <select id="picker"><option value="a">A</option><option value="b">B</option></select>
      <select id="rate"><option value="1">1</option><option value="1.5">1.5</option></select>
      <input id="volume" type="range" min="0" max="100"><output id="volumeText"></output>
      <button id="mute"></button><button id="subs"></button>
      <span id="audioRow"></span><select id="audioPick">
        <option value="">Default</option><option value="1">eng</option></select></div>''')
    block = 'function syncControls(){' + SCRIPT.split('function syncControls(){', 1)[1].split(
        'root.addEventListener("keydown"', 1)[0]
    subtitle_entry = 'function syncPreviewSubtitleEntry(' + SCRIPT.split(
        'function syncPreviewSubtitleEntry(', 1)[1].split('function applyPreviewCaptionAppearance', 1)[0]
    page.add_script_tag(content='''
const video=document.querySelector('video');
const controls=document.getElementById('controls'),back=document.getElementById('back'),
 forward=document.getElementById('forward'),replay=document.getElementById('replay'),
 framePrev=document.getElementById('framePrev'),frameNext=document.getElementById('frameNext'),
 picture=document.getElementById('picture'),previous=document.getElementById('previous'),
 nextItem=document.getElementById('nextItem'),picker=document.getElementById('picker'),
 rate=document.getElementById('rate'),volume=document.getElementById('volume'),
 volumeText=document.getElementById('volumeText'),mute=document.getElementById('mute'),
 audioRow=document.getElementById('audioRow'),audioPick=document.getElementById('audioPick');
const root=controls.parentElement.appendChild(document.createElement('details')),
 queueTitle=document.getElementById('queueTitle'),queueAudioCard=document.getElementById('queueAudioCard');
controls.append(root);
let running=true,metadataReady=true,session='auth',source={id:'a',kind:'video'};
let playlist=[{id:'a'},{id:'b'}];const rates=new Set([1,1.5]);
let audioTracks=[],audioChoice=null;
const previewSubReady=true,subButton=document.getElementById('subs'),subDialog={open:false};
function localReady(){return running&&video.hasAttribute('src')&&!video.hidden}
video.setAttribute('src','/synthetic');
const state={duration:120,ended:false,error:null,videoWidth:160};
for(const key of Object.keys(state))Object.defineProperty(video,key,{get:()=>state[key]});
const observer=new MutationObserver(()=>{});
observer.observe(controls,{subtree:true,attributes:true,childList:true,characterData:true});
let valueWrites=0;
for(const el of [picker,rate,volume]){
 const descriptor=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value');
 Object.defineProperty(el,'value',{get(){return descriptor.get.call(this)},
   set(v){valueWrites++;descriptor.set.call(this,v)}});
}
window.measure=count=>{observer.takeRecords();valueWrites=0;
 for(let i=0;i<count;i++)syncControls();
 return [observer.takeRecords().length,valueWrites];};
''' + subtitle_entry + block)
    page.evaluate('syncControls()')
    yield page
    context.close()


def test_steady_status_refreshes_do_not_write_dom(page):
    assert page.evaluate('measure(1000)') == [0, 0]


def test_changed_media_state_updates_then_quiesces(page):
    assert not page.locator('#picture').evaluate('el=>el.hidden')
    page.evaluate("video.volume=.37;video.muted=true;video.playbackRate=1.5;source={id:'b',kind:'audio'};syncControls()")
    assert page.locator('#picker').input_value() == 'b'
    assert page.locator('#rate').input_value() == '1.5'
    assert page.locator('#volume').input_value() == '37'
    assert page.locator('#volumeText').text_content() == '37%'
    assert page.locator('#mute').text_content() == 'Unmute'
    assert page.locator('#mute').get_attribute('aria-pressed') == 'true'
    assert page.locator('#picture').evaluate('el=>el.hidden')
    assert page.locator('#previous').is_enabled()
    assert page.locator('#nextItem').is_disabled()
    assert page.evaluate('measure(100)') == [0, 0]


def test_actual_control_drift_is_reconciled_without_a_shadow_cache(page):
    page.evaluate("volume.value='12';mute.textContent='wrong';mute.setAttribute('aria-pressed','true');syncControls()")
    assert page.locator('#volume').input_value() == '100'
    assert page.locator('#mute').text_content() == 'Mute'
    assert page.locator('#mute').get_attribute('aria-pressed') == 'false'
    assert page.evaluate('measure(100)') == [0, 0]


def test_idle_and_metadata_transitions_preserve_disabled_controls(page):
    page.evaluate('metadataReady=false;syncControls()')
    assert page.locator('#back').is_disabled()
    assert page.locator('#forward').is_disabled()
    assert page.locator('#replay').is_disabled()
    page.evaluate('metadataReady=true;syncControls()')
    assert page.locator('#back').is_enabled()
    assert page.locator('#replay').is_enabled()
    assert page.locator('#subs').is_enabled()
    page.evaluate('running=false;session=null;syncControls()')
    assert not page.locator('#controls').is_visible()
    assert page.locator('#subs').is_disabled()
    assert page.locator('#picker').is_disabled()
    assert page.evaluate('measure(100)') == [0, 0]


@pytest.mark.parametrize("event", ["seeked", "playing"])
def test_replay_reenabled_on_media_restart_without_status_poll(page, event):
    page.evaluate("state.ended=true;syncControls()")
    assert page.locator('#replay').is_disabled()
    page.evaluate("event=>{state.ended=false;video.dispatchEvent(new Event(event))}", event)
    assert page.locator('#replay').is_enabled()


def test_replay_disabled_immediately_at_end_without_status_poll(page):
    assert page.locator('#replay').is_enabled()
    page.evaluate("state.ended=true;video.dispatchEvent(new Event('ended'))")
    assert page.locator('#replay').is_disabled()
    assert page.locator('#back').is_enabled()


def test_stale_and_repeated_media_events_do_not_write_unchanged_controls(page):
    assert page.evaluate("""()=>{
      observer.takeRecords();valueWrites=0;
      for(let i=0;i<1000;i++)video.dispatchEvent(new Event(['ended','seeked','playing'][i%3]));
      return [observer.takeRecords().length,valueWrites];
    }""") == [0, 0]
    assert page.locator('#replay').is_enabled()
