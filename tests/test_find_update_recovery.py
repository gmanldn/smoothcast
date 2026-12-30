"""A Find search interrupted by an update is repeated once, and nothing else is (#3155).

The production page functions run in Node over a small fake page: the real 409 handling,
the real reload fence and the real draft module. The served page is driven end to end in
``test_major_browser_journeys_update_search.py``.
"""
import shutil
import subprocess

import pytest

import js_slice
from portal_page_js import JS
from portal_page_update_js import JS as UPDATE_JS

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")

DRAFTS = UPDATE_JS[UPDATE_JS.index("// Session-local restoration of harmless navigation state."):]
PAGE = js_slice.functions(
    JS, "showUpdateNotice", "retainedLocalFile", "localWatching", "reloadBlocked", "reloadWithGrace",
    "flipForward", "post", "postMagnetStream")
ROUTE = JS[JS.index("window.scBootRoute=()=>{"):JS.index('window.addEventListener("hashchange",()=>syncRoomBlade(true));')]
KEY = "sc_reload_draft_v1"

HARNESS = r"""
const assert=require("node:assert/strict");
const KEY="sc_reload_draft_v1",STALE={code:"client_reload_required",error:"SmoothCast was updated. Reload this page to continue."};
const STALE_PAGE_COPY="stale page",REPEAT_STALE_COPY="search again in a moment",FAILED_REQUEST_COPY="failed";
let now=1e12;Date.now=()=>now;
const store=new Map(),timers=[],watches=[];
const sessionStorage={getItem:k=>store.get(k)??null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)};
const setTimeout=(fn,ms)=>timers.push({fn,ms}),clearTimeout=id=>{if(id)timers[id-1]=null};
const setInterval=fn=>watches.push(fn),clearInterval=id=>{watches[id-1]=null};
let csrf="room",stalePage=false,uploading=false,casting=false,reloads=0,sent=[],answer=null;
let linkCapabilities={youtube_search:true},rateDelayUntil=0,preview=false;
const clientHeaders={},off=new Set(),events=[],nodes=new Map(),listeners={};
class El{constructor(id){this.id=id;this.value="";this.hidden=false;this.files=[];this.dataset={};this.on={}}
  addEventListener(n,f){(this.on[n]??=[]).push(f)}
  dispatchEvent(e){events.push(e.type);for(const f of this.on[e.type]||[])f(e)}
  close(){this.open=false}focus(){}getAttribute(){return this.src||null}
  matches(){return this.settings===true}}
const $=id=>{if(!nodes.has(id))nodes.set(id,new El(id));return nodes.get(id)};
const document={getElementById:$,addEventListener:(n,f)=>{listeners[n]=f}};
const location={hash:"#findPanel",reload(){reloads++}};
const window=globalThis;window.scrollY=0;window.findSourceOff=s=>off.has(s);
window.scLocalPreview={active:()=>preview,reset(){}};
const roomEvents={stop(){}};
function stopPlayhead(){}function showReloadPrompt(){}async function syncRemoteWakeLock(){}
function refresh(){}
const reply=(status,data)=>()=>({ok:status<400,status,json:async()=>data});
const fetch=async path=>{sent.push(path);return answer()};
const Q="Big Buck Bunny",find=$("findInput");find.value=Q;
const saved=()=>JSON.parse(store.get(KEY)||"null");
const magnet=repeat=>postMagnetStream({q:Q},undefined,()=>{},repeat);
const youtube=repeat=>post("/api/search/youtube",{q:Q},repeat);
const pressed=()=>events.filter(e=>e.startsWith("sc-find-resume"));
"""


def _check_in_node(checks: str, *, before: str = "", drafts: str = DRAFTS) -> None:
    script = (HARNESS + PAGE + before + drafts
              + "\n(async()=>{" + checks + "})().catch(e=>{console.error(e);process.exitCode=1});")
    result = subprocess.run(["node", "-"], input=script, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr


def _next_page(at: str = "", *, retry: str = '["magnet","youtube"]') -> str:
    """What an interrupted search left behind for the page that replaces it."""
    return (f'store.set("{KEY}",JSON.stringify({{find:Q,hash:"#findPanel",scroll:0,saved:now,'
            f'again:{{at:{at or "now-1000"},from:{retry}}}}}));find.value="";')


@pytest.mark.parametrize("first", ["magnet", "youtube"])
def test_a_stale_reply_reloads_once_and_hands_on_every_search_still_out(first):
    _check_in_node(f"""
scFindStarted("magnet",Q);scFindStarted("youtube",Q);answer=reply(409,STALE);
await assert.rejects({first}());
assert.equal(reloads,1);assert.equal(scFindHeld(),"Waiting for this page to refresh…");
assert.deepEqual(saved().again.from,["magnet","youtube"]);
scFindSettled("magnet");
await assert.rejects(magnet());await assert.rejects(youtube());
assert.equal(reloads,1);assert.equal(sent.length,1,"a stale page sends nothing more");
""")


def test_a_repeated_search_never_reloads_even_if_the_server_stays_stale():
    _check_in_node("""
answer=reply(409,STALE);
await assert.rejects(magnet(true),{message:REPEAT_STALE_COPY});
await assert.rejects(youtube(true),{message:REPEAT_STALE_COPY});
assert.equal(reloads,0);assert.equal(stalePage,false);assert.equal(scFindHeld(),"");
// Another reload for its own reason does not hand the repeat on a second time.
reloadWithGrace();assert.equal(saved().again,undefined);
""")


def test_only_searches_are_handed_on_never_a_change_to_the_room():
    _check_in_node("""
answer=reply(409,STALE);
for(const path of ["/api/action","/api/link-jobs","/api/settings","/api/uploads/target","/api/profile"]){
  stalePage=false;await assert.rejects(post(path,{q:Q}));assert.equal(saved().again,undefined,path);
}
// A finished search is not repeated either.
stalePage=false;scFindStarted("magnet",Q);scFindSettled("magnet");
await assert.rejects(post("/api/action",{}));assert.equal(saved().again,undefined);
""")
    _check_in_node("""
scRestoreDrafts();scResumeFind();assert.deepEqual(pressed(),["sc-find-resume-magnet"]);
assert.deepEqual(sent,[]);
""", before=_next_page(retry='["magnet","/api/action","queue"]'))


@pytest.mark.parametrize("start,finish", [
    ("uploading=true", "uploading=false"),
    ("casting=true", "casting=false"),
    ("preview=true", "preview=false"),
    ('$("videoFile").files=[{name:"a.mp4"}]', '$("videoFile").files=[]'),
    ('$("openLocalVideo").src="blob:film"', '$("openLocalVideo").src=""'),
    ('$("displayName").settings=true;listeners.input({target:$("displayName")})', 'scDraftSaved($("displayName"))'),
    ('$("linkInput").value="https://example.org"', '$("linkInput").value=""'),
    ('$("findListText").value="A film";listeners.input({target:$("findListText")})',
     '$("findListText").value="";listeners.input({target:$("findListText")})'),
    ('$("findListText").value="A film";listeners.input({target:$("findListText")})', 'scDraftSaved($("findListText"))'),
    ('$("projectCreateName").value="Half a na"', '$("projectCreateName").value=""'),
], ids=["upload", "cast", "this-device", "chosen-file", "local-film", "name", "link", "list-emptied", "list-searched", "project"])
def test_work_in_progress_holds_the_reload_and_the_search_waits_for_it(start, finish):
    _check_in_node(f"""
{start};scFindStarted("magnet",Q);answer=reply(409,STALE);
await assert.rejects(magnet());
assert.equal(reloads,0);assert.match(scFindHeld(),/refreshes by itself when your playback, transfer or unsaved/);
scFindSettled("magnet");watches[0]();assert.equal(reloads,0);
{finish};watches[0]();
assert.equal(reloads,1);assert.equal(watches[0],null);assert.deepEqual(saved().again.from,["magnet"]);
""")


def test_a_search_held_for_too_long_or_changed_meanwhile_is_not_repeated():
    start = """
uploading=true;scFindStarted("magnet",Q);answer=reply(409,STALE);await assert.rejects(magnet());
"""
    end = 'uploading=false;watches[0]();assert.equal(reloads,1);assert.equal(saved().again,undefined);'
    _check_in_node(start + "now+=600001;" + end)
    _check_in_node(start + 'find.value="New title";find.dispatchEvent(new Event("input"));' + end)
    _check_in_node(start + 'find.value=Q+" 2";' + end)
    _check_in_node(start + 'location.hash="#queuePanel";' + end)


@pytest.mark.parametrize("answer,message", [
    ('()=>{throw new TypeError("Failed to fetch")}', "Failed to fetch"),
    ('reply(401,{error:"Session expired"})', None),
    ('reply(503,{error:"Magnet discovery is unavailable in this room."})',
     "Magnet discovery is unavailable in this room."),
], ids=["no-network", "no-sign-in", "off"])
@pytest.mark.parametrize("source", ["magnet", "youtube"])
def test_an_ordinary_failure_keeps_its_own_message_and_the_page(source, answer, message):
    expected = f"{{message:{message!r}}}" if message else "Error"
    _check_in_node(f"""
scFindStarted({source!r},Q);answer={answer};
await assert.rejects({source}(),{expected});scFindSettled({source!r});
assert.equal(reloads,0);assert.equal(stalePage,false);assert.equal(scFindHeld(),"");
assert.equal(store.size,0);reloadWithGrace();assert.equal(saved().again,undefined);
""")


def test_the_next_page_repeats_only_after_sign_in_only_once_and_cleans_up():
    _check_in_node("""
csrf="";scRestoreDrafts();scResumeFind();
assert.equal(find.value,Q);assert.deepEqual(pressed(),[]);assert.equal(store.has(KEY),false);
csrf="room";scResumeFind();scResumeFind();
assert.deepEqual(pressed(),["sc-find-resume-magnet","sc-find-resume-youtube"]);
assert.equal(location.hash,"#findPanel");
""", before=_next_page())


@pytest.mark.parametrize("change,expected", [
    ('find.value="Other";find.dispatchEvent(new Event("input"))', []),
    ('find.value="Other"', []),
    ('location.hash="#queuePanel"', []),
    ("now+=600000", []),
    ('off.add("youtube")', ["sc-find-resume-magnet"]),
], ids=["typed", "changed", "left-find", "expired", "source-off"])
def test_the_next_page_drops_a_search_that_no_longer_applies(change, expected):
    _check_in_node(f"""
csrf="";scRestoreDrafts();{change};csrf="room";scResumeFind();
assert.deepEqual(pressed(),{expected});
""", before=_next_page())


def test_youtube_waits_until_the_restarted_host_offers_it_without_clearing_magnet_rows():
    _check_in_node("""
linkCapabilities={youtube_search:false};scRestoreDrafts();scResumeFind();scResumeFind();
assert.deepEqual(pressed(),["sc-find-resume-magnet"]);
linkCapabilities={youtube_search:true};scResumeFind();scResumeFind();
assert.deepEqual(pressed(),["sc-find-resume-magnet","sc-find-resume-youtube"]);
assert.equal(events.filter(e=>e==="sc-find-submit").length,1);
""", before=_next_page())


def test_saved_words_leave_storage_on_time_when_nobody_signs_in_again():
    _check_in_node("""
assert.equal(timers[0].ms,600000-120000);timers[0].fn();assert.equal(store.size,0);
""", before=_next_page() + "now+=120000;")
    _check_in_node("assert.equal(store.size,0);", before=_next_page() + "now+=600000;")
    # A page that waits for a restart but stays keeps no search for a later manual refresh.
    _check_in_node("""
scFindStarted("magnet",Q);scSaveDrafts();assert.equal(saved().again,undefined);
timers.at(-1).fn();assert.equal(store.size,0);
""")


def test_a_refreshed_page_returns_to_where_it_was_scrolled_and_only_on_the_same_pane():
    """#3155: an update refresh keeps the place in the pane, once, and never moves another pane."""
    _check_in_node("""
window.scrollY=640;reloadWithGrace();
assert.equal(reloads,1);assert.equal(saved().scroll,640);assert.equal(saved().hash,"#findPanel");
""")
    for pane, moved in (("#findPanel", "[640]"), ("#queuePanel", "[]")):
        _check_in_node(f"""
const tops=[];window.scrollTo=place=>tops.push(place.top);
scRestoreDrafts();scBootRoute();scBootRoute();  // the boot script calls this just before it reveals the room
assert.deepEqual(tops,{moved});
""", before="const dash={hidden:false};function syncRoomBlade(){}\n" + ROUTE + f"""
store.set(KEY,JSON.stringify({{find:"",hash:"#findPanel",scroll:640,saved:now}}));location.hash="{pane}";""")


def test_a_library_search_is_still_there_and_runs_again_after_an_update_refresh():
    """#3155: words typed into the Library search are no more lost than those typed into Find."""
    _check_in_node("""
const library=$("mediaSearch"),searched=[];library.addEventListener("input",()=>searched.push(library.value));
location.hash="#mediaPanel";library.value="blade runner";
reloadWithGrace();assert.equal(reloads,1);
library.value="";  // the page that replaces this one starts empty
scRestoreDrafts();
assert.equal(library.value,"blade runner");assert.deepEqual(searched,["blade runner"]);
""")
