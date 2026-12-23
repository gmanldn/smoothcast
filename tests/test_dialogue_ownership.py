"""Dialogue replay owns only its temporary caption mode, never other tracks."""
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
    page.set_content('''<video></video><button id="localDialogueReplay">Replay</button>
      <select id="localDialogueLength"><option value="10">10s</option></select>''')
    block = SCRIPT.split("// Dialogue replay is scoped", 1)[1]
    block = "// Dialogue replay is scoped" + block.split('video.addEventListener("playing",', 1)[0]
    page.add_script_tag(content='''
const video=document.querySelector('video');let epoch=1,metadataReady=true;
video.setAttribute('src','/synthetic');
function note(s){}
function localTransportLive(){return !video.error&&!video.ended}
const state={currentTime:30,duration:100,seeking:false,ended:false,error:null};
for(const key of Object.keys(state))Object.defineProperty(video,key,{get:()=>state[key],set:v=>state[key]=v,configurable:true});
window.setup=async (first,second)=>{
  window.a=video.addTextTrack('subtitles','English','en');a.mode=first;
  if(second!==null){window.b=video.addTextTrack('subtitles','French','fr');b.mode=second}
  await new Promise(resolve=>setTimeout(resolve,0));
  document.querySelector('#localDialogueReplay').click();
  await new Promise(resolve=>setTimeout(resolve,0));
};
window.finish=()=>{video.dispatchEvent(new Event('seeked'));state.currentTime=30;video.dispatchEvent(new Event('timeupdate'))};
''' + block)
    yield page
    context.close()


@pytest.mark.parametrize("new_mode", ["showing", "hidden"])
def test_other_track_change_releases_only_temporary_caption(page, new_mode):
    page.evaluate("setup('hidden','disabled')")
    assert page.evaluate("[a.mode,b.mode]") == ["showing", "disabled"]
    page.evaluate("mode=>{b.mode=mode;video.textTracks.dispatchEvent(new Event('change'))}", new_mode)
    assert page.evaluate("[a.mode,b.mode]") == ["hidden", new_mode]
    page.evaluate("finish()")
    assert page.evaluate("[a.mode,b.mode]") == ["hidden", new_mode]


def test_explicit_override_of_temporary_track_is_preserved(page):
    page.evaluate("setup('hidden',null)")
    assert page.evaluate("a.mode") == "showing"
    page.evaluate("a.mode='disabled';video.textTracks.dispatchEvent(new Event('change'));finish()")
    assert page.evaluate("a.mode") == "disabled"


def test_original_disabled_track_restored_after_replay(page):
    page.evaluate("setup('disabled',null)")
    assert page.evaluate("a.mode") == "showing"
    page.evaluate("finish()")
    assert page.evaluate("a.mode") == "disabled"


def test_stale_source_cannot_restore_caption_mode(page):
    page.evaluate("setup('hidden',null)")
    assert page.evaluate("a.mode") == "showing"
    page.evaluate("epoch++;video.setAttribute('src','/new');endDialogue()")
    assert page.evaluate("a.mode") == "showing"


def test_already_selected_caption_is_not_owned_by_replay(page):
    page.evaluate("setup('showing','disabled')")
    page.evaluate("b.mode='showing';video.textTracks.dispatchEvent(new Event('change'));finish()")
    assert page.evaluate("[a.mode,b.mode]") == ["showing", "showing"]
