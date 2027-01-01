"""Open & Play Locally (#5586): page contract and the pure helpers. No browser, no receiver.

The real-browser journey is ``test_major_browser_journeys_open_local.py``.
"""
import json
import re
import shutil
import subprocess

import pytest

import portal_open_local as local
import subtitle_charset
from test_portal import PortalRig


@pytest.fixture(scope="module")
def page():
    room = PortalRig()
    try:
        status, body, headers = room.request("GET", "/")
        assert status == 200
        yield (body.decode() if isinstance(body, bytes) else body), headers
    finally:
        room.close()


def test_button_is_a_prominent_sibling_of_the_cast_button_on_the_live_pane(page):
    html, _headers = page
    card = html.split('id="quickCastCard"', 1)[1].split('id="homeActions"', 1)[0]
    actions = card.split('<div class="actions">', 1)[1].split("</div>", 1)[0]
    buttons = re.findall(r'<(?:button|a)\b[^>]*\bid="([^"]+)"', actions)
    assert buttons[:2] == ["uploadCastNow", "openLocalNow"], buttons
    tag = re.search(r'<button id="openLocalNow"[^>]*>([^<]*)</button>', actions)
    assert tag.group(1) == "Open &amp; Play Locally"
    assert 'class="primary-action"' in tag.group(0) and 'type="button"' in tag.group(0)
    assert 'aria-controls="openLocal"' in tag.group(0) and "disabled" not in tag.group(0)
    assert "Nothing is uploaded" in tag.group(0)


def test_player_sits_in_the_live_card_between_the_buttons_and_now_playing(page):
    html, _headers = page
    playback = html.split('<section id="playback"', 1)[1]
    assert playback.index('id="quickCastCard"') < playback.index('id="homeActions"') \
        < playback.index('<div id="openLocal"') < playback.index('class="np-overview"')
    assert html.count('id="openLocalVideo"') == 1 and "__SC_OPEN_LOCAL" not in html


def test_policy_allows_object_url_media_and_nothing_else_new(page):
    _html, headers = page
    directives = {part.strip().split()[0]: part.strip().split()[1:]
                  for part in headers["Content-Security-Policy"].split(";") if part.strip()}
    assert directives["media-src"] == ["'self'", "blob:"]
    assert directives["default-src"] == ["'self'"] and directives["connect-src"] == ["'self'"]
    assert "blob:" not in directives["script-src"]


def test_the_file_never_leaves_the_device():
    script = local.HELPERS + local.SCRIPT
    for banned in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "EventSource", "/api/",
                   "FormData", "data-action", "act("):
        assert banned not in script, banned
    assert "URL.createObjectURL" in local.SCRIPT and "URL.revokeObjectURL" in local.SCRIPT


def test_every_control_is_labelled_and_the_player_starts_hidden():
    assert re.search(r'<div id="openLocal" role="region" hidden aria-labelledby="openLocalTitle">', local.HTML)
    video = re.search(r'<video id="openLocalVideo"[^>]*>', local.HTML).group(0)
    assert "playsinline" in video and "disableremoteplayback" in video and "autoplay" not in video
    assert "not the television" in video
    for ident in ("openLocalToggle", "openLocalBack", "openLocalForward", "openLocalSubs", "openLocalSubAdd",
                  "openLocalFullscreen", "openLocalMute", "openLocalAnother", "openLocalClose"):
        tag = re.search(r'<button id="%s"[^>]*>' % ident, local.HTML).group(0)
        assert 'type="button"' in tag and 'title="' in tag, tag
    seek = re.search(r'<input id="openLocalSeek"[^>]*>', local.HTML).group(0)
    assert 'type="range"' in seek and "disabled" in seek and 'aria-label="Position in this file"' in seek
    assert 'id="openLocalStatus" class="field-hint" role="status" aria-live="polite"' in local.HTML
    for ident in ("openLocalFile", "openLocalSubFile"):
        tag = re.search(r'<input id="%s"[^>]*>' % ident, local.HTML).group(0)
        assert "hidden" in tag and 'tabindex="-1"' in tag and "multiple" in tag
    assert ".srt" in local.MEDIA_ACCEPT and "video/*" in local.MEDIA_ACCEPT and "audio/*" in local.MEDIA_ACCEPT


def test_keyboard_shortcuts_cover_play_scrub_fullscreen_mute_and_subtitles():
    keys = local.SCRIPT.split('root.addEventListener("keydown"', 1)[1].split("window.addEventListener", 1)[0]
    for token in ('key===" "||key==="k"', '"ArrowLeft"', '"ArrowRight"', 'key==="f"', 'key==="m"', 'key==="c"',
                  "/^[0-9]$/"):
        assert token in keys, token
    # Typing in a select or dragging the volume never triggers a shortcut.
    assert 'tag==="SELECT"||tag==="INPUT"&&target!==seek' in keys


def _node(expression: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = local.HELPERS + "\nconst H=OpenLocalHelpers;\nconsole.log(JSON.stringify(" + expression + "));\n"
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_srt_becomes_valid_webvtt():
    srt = "﻿1\r\n00:00:01,000 --> 00:00:03,500\r\nHello <i>there</i>\r\nsecond line\r\n\r\n2\r\n00:01:02,5 --> 01:00:04,000 X1:10 Y1:20\r\n{\\an8}Top\r\n"
    assert _node("H.toVtt(%s)" % json.dumps(srt)) == (
        "WEBVTT\n\n00:00:01.000 --> 00:00:03.500\nHello <i>there</i>\nsecond line\n\n"
        "00:01:02.500 --> 01:00:04.000\nTop\n")


def test_webvtt_is_kept_with_its_cue_settings_and_without_its_header_blocks():
    vtt = "WEBVTT - film\nKind: captions\n\nNOTE made by hand\n\nSTYLE\n::cue{color:red}\n\nintro\n00:01.000 --> 00:02.000 line:10% align:start\nHi\n"
    assert _node("H.toVtt(%s)" % json.dumps(vtt)) == (
        "WEBVTT\n\n00:00:01.000 --> 00:00:02.000 line:10% align:start\nHi\n")


@pytest.mark.parametrize("text", ["", "just words\nno timings\n", "1\n00:00:01 -> 00:00:02\nbad arrow\n",
                                  "<html><body>not subtitles</body></html>"])
def test_a_file_without_cue_timings_is_refused_not_guessed(text):
    assert _node("H.toVtt(%s)" % json.dumps(text)) is None


def test_a_cue_cannot_smuggle_a_second_timing_line():
    out = _node("H.toVtt(%s)" % json.dumps("1\n00:00:01,000 --> 00:00:02,000\nA --> B\n"))
    assert out.count("-->") == 1 and "A → B" in out


def test_subtitle_text_is_decoded_from_utf8_utf16_or_legacy_bytes():
    """The page reads Unicode itself; what it declines, the room reads."""
    read = _node("[[0x63,0x61,0x66,0xC3,0xA9],[0x63,0x61,0x66,0xE9],[0xFF,0xFE,0x68,0x00,0x69,0x00]]"
                 ".map(b=>H.unicode(new Uint8Array(b).buffer)?.replace(/^\\uFEFF/,'')??null)")
    assert [text or b"caf\xe9".decode(subtitle_charset.detect(b"caf\xe9")) for text in read] == ["café", "café", "hi"]


def test_unicode_subtitles_are_read_here_and_old_writings_are_never_guessed():
    assert _node("[H.unicode(new Uint8Array([0x63,0x61,0x66,0xC3,0xA9]).buffer),"
                 "H.unicode(new Uint8Array([0x63,0x61,0x66,0xE9]).buffer),"
                 "H.unicode(new Uint8Array([0xFF,0xFE,0x68,0x00,0x69,0x00]).buffer).replace(/^\\uFEFF/,'')]") == [
        "café", None, "hi"]


def test_one_selection_is_sorted_into_the_film_and_its_subtitles():
    files = [{"name": "Other.fr.srt", "type": ""}, {"name": "notes.txt", "type": "text/plain"},
             {"name": "Film (2020).mkv", "type": ""}, {"name": "Film (2020).en.srt", "type": "application/x-subrip"},
             {"name": "second.mp4", "type": "video/mp4"}]
    result = _node("(()=>{const r=H.sortFiles(%s);return {media:r.media&&r.media.name,"
                   "subs:r.subtitles.map(f=>f.name),ignored:r.ignored,tooMany:r.tooMany}})()" % json.dumps(files))
    assert result == {"media": "Film (2020).mkv", "subs": ["Film (2020).en.srt", "Other.fr.srt"],
                      "ignored": 2, "tooMany": False}


def test_subtitle_only_and_unplayable_selections_have_no_media():
    assert _node("H.sortFiles([{name:'a.srt',type:''}]).media") is None
    assert _node("H.sortFiles([{name:'a.pdf',type:'application/pdf'}]).media") is None
    many = [{"name": f"s{i}.srt", "type": ""} for i in range(12)]
    assert _node("(()=>{const r=H.sortFiles(%s);return [r.subtitles.length,r.tooMany]})()" % json.dumps(many)) == [8, True]


def test_media_kind_follows_the_type_then_the_extension():
    assert _node("[H.kindOf({name:'a.bin',type:'audio/mpeg'}),H.kindOf({name:'a.flac',type:''}),"
                 "H.kindOf({name:'a.mkv',type:''}),H.kindOf({name:'a.ogg',type:'video/ogg'}),"
                 "H.isMedia({name:'a.mkv',type:''}),H.isMedia({name:'a.srt',type:'video/x'}),H.isMedia(null)]") == [
        "audio", "audio", "video", "video", True, False, False]


def test_subtitle_labels_name_the_language_when_the_file_name_gives_one():
    names = "(code=>({en:'English',fr:'French',pt:'Portuguese'})[code]||code)"
    assert _node(f"[H.subtitleLabel('Film.en.srt','Film.mkv',0,{names}),"
                 f"H.subtitleLabel('Film.fr.forced.srt','Film.mkv',1,{names}),"
                 f"H.subtitleLabel('Film.en.sdh.vtt','Film.mkv',2,{names}),"
                 f"H.subtitleLabel('Film.srt','Film.mkv',0,{names}),"
                 f"H.subtitleLabel('Film.zz.srt','Film.mkv',3,{names}),"
                 f"H.subtitleLabel('Film.en.srt','Film.mkv',0,()=>{{throw new Error('x')}})]") == [
        "English", "French (forced)", "English (SDH)", "Subtitles 1", "Subtitles 4", "Subtitles 1"]


def test_the_subtitle_button_cycles_off_then_each_track_then_off():
    assert _node("[H.nextSubtitle(-1,0),H.nextSubtitle(-1,1),H.nextSubtitle(0,1),"
                 "H.nextSubtitle(-1,3),H.nextSubtitle(0,3),H.nextSubtitle(1,3),H.nextSubtitle(2,3),"
                 "H.nextSubtitle(7,3)]") == [-1, 0, -1, 0, 1, 2, -1, -1]


def test_clock_and_spoken_times_never_show_nonsense():
    assert _node("[H.clock(0),H.clock(65.9),H.clock(3725),H.clock(NaN),H.clock(-4),H.clock(Infinity),"
                 "H.spoken(0),H.spoken(61),H.spoken(3723)]") == [
        "0:00", "1:05", "1:02:05", "0:00", "0:00", "0:00", "0 seconds", "1 minute 1 second",
        "1 hour 2 minutes 3 seconds"]


def test_resume_only_where_it_helps_and_without_storing_the_file_name():
    assert _node("[H.resumeAt(300,3600),H.resumeAt(5,3600),H.resumeAt(3590,3600),H.resumeAt(20,45),"
                 "H.resumeAt(NaN,3600),H.resumeAt(300,Infinity)]") == [300, 0, 0, 0, 0, 0]
    key = _node("H.resumeKey({name:'Private Family Video.mkv',size:123456,lastModified:1700000000000})")
    assert re.fullmatch(r"[0-9a-z]+-[0-9a-z]+", key) and "private" not in key.lower()
    assert key != _node("H.resumeKey({name:'Private Family Video.mkv',size:123457,lastModified:1700000000000})")
    assert "sc-open-local-resume" in local.SCRIPT and "RESUME_MAX=24" in local.SCRIPT


def test_room_shortcut_handlers_ignore_keys_typed_inside_a_local_player():
    """K, S, J, L and the digits are room commands on the page; inside a local player they
    must never reach the TV. Both page-wide handlers bail out before mapping the key."""
    import portal_host_maintenance
    import portal_page_js

    guard = 'event.target.closest("#openLocal,#localPreview"))return;'
    host = portal_host_maintenance.SCRIPT if hasattr(portal_host_maintenance, "SCRIPT") else \
        open(portal_host_maintenance.__file__, encoding="utf-8").read()
    handler = host.split('window.addEventListener("keydown"', 1)[1].split("},true);", 1)[0]
    assert guard in handler and handler.index(guard) < handler.index('key==="k"')
    page_js = open(portal_page_js.__file__, encoding="utf-8").read()
    handler = page_js.split('window.addEventListener("keydown"', 1)[1].split("shortcutMap.get(key)", 1)[0]
    assert guard in handler

def test_all_five_quick_cast_entry_actions_opt_in_to_shared_brand(page):
    html, _headers = page
    card = html.split('id="quickCastCard"', 1)[1].split('id="homeActions"', 1)[0]
    actions = card.split('<div class="actions">', 1)[1].split("</div>", 1)[0]
    tags = re.findall(r'<(?:button|a)\b[^>]*>', actions)
    promoted = [re.search(r'\bid="([^"]+)"', tag).group(1)
                for tag in tags if " data-entry-action" in tag]
    assert promoted == ["uploadCastNow", "openLocalNow", "homeAddToggle", "homeChooseScreen", "identifyExternal"]
    identify = next(tag for tag in tags if 'id="identifyExternal"' in tag)
    assert " disabled" in identify


def test_queue_and_media_entry_actions_opt_in_without_promoting_transfer_controls(page):
    html, _headers = page
    for ident in ("openUploadEntry", "queueAddNext", "openLinkAcquisition",
                  "openFindEntry", "queueShareFolder", "smartUploadStart"):
        tag = re.search(r'<(?:button|a)\b[^>]*\bid="' + ident + r'"[^>]*>', html).group(0)
        assert 'data-entry-action="true"' in tag, ident
        if ident == "queueShareFolder":
            assert " hidden" in tag
        if ident == "smartUploadStart":
            assert " disabled" in tag
    for ident in ("uploadButton", "pauseUpload", "cancelUpload", "smartUploadPause",
                  "smartUploadForget"):
        tag = re.search(r'<button\b[^>]*\bid="' + ident + r'"[^>]*>', html).group(0)
        assert "data-entry-action" not in tag, ident


def test_cues_a_browser_would_drop_are_not_accepted():
    srt = ("1\n00:00:01,000 --> 00:00:02,000\nkept\n\n"
           "2\n00:75:00,000 --> 00:76:00,000\nminutes past 59\n\n"
           "3\n00:00:61,000 --> 00:00:62,000\nseconds past 59\n\n"
           "4\n00:00:05,000 --> 00:00:04,000\nends before start\n\n"
           "5\n00:00:06,000 --> 00:00:06,000\nzero length\n\n"
           "6\n00:00:07,000 --> 00:00:08,000\nalso kept\n")
    assert _node("H.toVtt(%s)" % json.dumps(srt)) == (
        "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nkept\n\n00:00:07.000 --> 00:00:08.000\nalso kept\n")


def test_a_file_whose_every_cue_is_unshowable_is_refused():
    assert _node("H.toVtt(%s)" % json.dumps("1\n00:00:05,000 --> 00:00:04,000\nbackwards\n")) is None


def test_local_subtitle_offset_shifts_clamps_and_drops_cues_before_zero():
    srt = "1\n00:00:01,000 --> 00:00:02,000\nA\n\n2\n00:00:10,500 --> 00:00:12,000\nB\n"
    assert _node("H.toVtt(%s, 2.5)" % json.dumps(srt)) == (
        "WEBVTT\n\n00:00:03.500 --> 00:00:04.500\nA\n\n00:00:13.000 --> 00:00:14.500\nB\n"
    )
    # Negative shift: first cue ends before 0 and is dropped; the other moves earlier.
    assert _node("H.toVtt(%s, -5)" % json.dumps(srt)) == (
        "WEBVTT\n\n00:00:05.500 --> 00:00:07.000\nB\n"
    )
    assert _node("H.toVtt(%s, 0)" % json.dumps(srt)) == _node("H.toVtt(%s)" % json.dumps(srt))
    assert _node("[H.clampOffset(99999), H.clampOffset(-99999), H.clampOffset('x'), H.clampOffset(1.2345)]") == [600, -600, 0, 1.235]


def test_player_relocation_uses_same_node_and_exact_insertion_point():
    assert _node(r"""(()=>{
      const player={identity:"private player"},before={identity:"original slot"},calls=[];
      const parent={moveBefore:(p,b)=>calls.push(["atomic",p===player,b===before]),
                    insertBefore:(p,b)=>calls.push(["fallback",p===player,b===before])};
      H.movePlayer(parent,player,before);
      parent.moveBefore=()=>{throw Error("atomic unavailable")};
      H.movePlayer(parent,player,before);
      delete parent.moveBefore;
      H.movePlayer(parent,player,before);
      return calls;
    })()""") == [["atomic", True, True], ["fallback", True, True], ["fallback", True, True]]


def test_private_recovery_host_is_outside_authenticated_dashboard(page):
    html, _headers = page
    assert html.count('id="localFileRecovery"') == 1
    assert html.index('id="login"') < html.index('id="localFileRecovery"') < html.index('id="dashboard"')
    assert re.search(r'<section id="localFileRecovery"[^>]* hidden>', html)
    assert html.count('id="openLocalVideo"') == 1
    assert 'window.scParkOpenLocal?.()' in html and 'window.scRestoreOpenLocal?.()' in html


def test_smart_subtitle_appearance_preserves_authored_cue_coordinates():
    assert _node(r"""(()=>{
      const originals=new WeakMap(),cue={line:10,snapToLines:false};
      const result=[H.captionAppearance("top","large","transparent"),
                    H.captionAppearance("invalid","invalid","invalid")];
      H.positionCue(cue,"top",originals);result.push({...cue});
      H.positionCue(cue,"bottom",originals);result.push({...cue});
      H.positionCue(cue,"original",originals);result.push({...cue});
      H.positionCue(cue,"invalid",originals);result.push({...cue});
      H.positionCue(Object.freeze({line:5,snapToLines:false}),"top",originals);
      return result;
    })()""") == [
        {"position": "top", "size": "large", "background": "transparent"},
        {"position": "original", "size": "normal", "background": "shaded"},
        {"line": 0, "snapToLines": True}, {"line": -1, "snapToLines": True},
        {"line": 10, "snapToLines": False}, {"line": 10, "snapToLines": False},
    ]


def test_live_smart_subtitle_entry_and_transport_share_brand_tokens(page):
    html, _ = page
    for ident in ("subtitlesOpen", "openLocalSmartSubs", "localPreviewSmartSubs",
                  "openLocalToggle", "openLocalBack", "openLocalForward",
                  "localPreviewBack", "localPreviewForward", "localPreviewMute"):
        tag = re.search(r'<button\b[^>]*\bid="%s"[^>]*>' % ident, html)
        assert tag and 'data-entry-action="true"' in tag.group(0), ident
    transport = html.split('class="actions np-transport"', 1)[1].split("</div>", 1)[0]
    assert len(re.findall(r'<button\b[^>]*\bdata-entry-action="true"', transport)) == 4
    assert html.count('id="subtitlesOpen"') == 1
    assert 'aria-controls="subtitlesDialog"' in html
    assert 'aria-controls="openLocalSubtitleDialog"' in html
    assert 'aria-controls="localPreviewSubtitleDialog"' in html


def test_cast_smart_subtitles_closes_when_session_changes():
    from portal_page_js import JS

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    start = JS.index("function smartSubtitleState(")
    end = JS.index('$("subtitlesOpen").addEventListener("click"', start)
    harness = r"""
const assert=require("node:assert/strict");
let subtitleSession="a".repeat(32);
const elements={subtitlesOpen:{},subtitlesDialog:{open:false,closed:0,close(){this.open=false;this.closed++}},subtitleAvailability:{}};
const $=id=>elements[id];
"""
    checks = r"""
const state={active:true,session_id:"a".repeat(32),revision:1,can_select_subtitle_track:true,busy:false};
assert.equal(smartSubtitleState(state).available,true);
assert.equal(smartSubtitleState({...state,busy:true}).available,false);
assert.equal(smartSubtitleState({...state,session_id:"bad"}).available,false);
assert.equal(smartSubtitleState({...state,can_select_subtitle_track:false}).available,false);
renderSmartSubtitles(state);assert.equal(elements.subtitlesOpen.hidden,false);
elements.subtitlesDialog.open=true;renderSmartSubtitles({...state,revision:2});
assert.equal(elements.subtitlesDialog.open,true);
renderSmartSubtitles({...state,session_id:"b".repeat(32)});assert.equal(elements.subtitlesDialog.closed,1);
renderSmartSubtitles({active:false});assert.equal(elements.subtitlesOpen.hidden,true);
"""
    subprocess.run(["node", "-"], input=harness + JS[start:end] + checks, text=True,
                   check=True, timeout=10)


def test_cast_smart_subtitles_dialog_follows_the_session_its_own_command_rotated():
    from portal_page_js import JS

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    render = JS[JS.index("function smartSubtitleState("):JS.index('$("subtitlesOpen").addEventListener("click"')]
    change = JS[JS.index("let subtitlePending="):JS.index('$("subtitlesToggle").addEventListener')]
    harness = r"""
const assert=require("node:assert/strict");
const A="a".repeat(32),B="b".repeat(32),C="c".repeat(32);
let subtitleSession=A,csrf="x",stalePage=false,extraTransportSequence=0,extraTransportClient="p";
const dialog={open:true,close(){this.open=false}},feedback={textContent:""};
const elements={subtitlesOpen:{},subtitlesDialog:dialog,subtitleAvailability:{},subtitleFeedback:feedback};
const $=id=>elements[id];
const at=session_id=>({active:true,session_id,revision:1,can_toggle_subtitles:true,busy:false});
let shortcutState=at(A);
const post=async()=>{
  shortcutState=at(B);renderSmartSubtitles(shortcutState);  // status overtakes the reply
  return {session_id:B,message:"Captions toggled."};
};
"""
    checks = r"""
(async()=>{
  await changeSubtitles("subtitle_toggle",{});
  renderSmartSubtitles(at(A));renderSmartSubtitles(at(B));  // a late old status, then the new one
  assert.equal(dialog.open,true);
  assert.equal(feedback.textContent,"Captions toggled.");
  renderSmartSubtitles(at(C));assert.equal(dialog.open,false);  // somebody else's change still closes it
})().catch(error=>{console.error(error);process.exit(1)});
"""
    subprocess.run(["node", "-"], input=harness + render + change + checks, text=True,
                   check=True, timeout=10)


def test_picking_a_subtitle_track_keeps_the_dialog_open():
    from portal_page_js import JS

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    render = JS[JS.index("function smartSubtitleState("):JS.index('$("subtitlesOpen").addEventListener("click"')]
    change = JS[JS.index("let subtitlePending=false"):JS.index('$("subtitlesToggle").addEventListener')]
    start = JS.index('$("subtitleTrackJump")?.addEventListener')
    pick = JS[start:JS.index('$("pictureOpen")?.addEventListener', start)]
    harness = r"""
const assert=require("node:assert/strict");
const A="a".repeat(32),B="b".repeat(32),TRACK="t"+"1".repeat(12);
let subtitleSession=A,csrf="x",stalePage=false,busy=false,extraTransportSequence=0,extraTransportClient="p";
const tracks=[{id:TRACK,label:"English",available:true}];
const sig=id=>JSON.stringify([id,tracks.map(t=>[t.id,t.label,t.available,t.reason])]);
const dialog={open:true,close(){this.open=false}},feedback={textContent:""};
let picked;
const select={value:TRACK,dataset:{sig:sig(A)},addEventListener(_,fn){picked=fn}};
const elements={subtitlesOpen:{},subtitlesDialog:dialog,subtitleAvailability:{},subtitleFeedback:feedback,subtitleTrackJump:select};
const $=id=>elements[id];
const at=session_id=>({active:true,session_id,revision:1,can_select_subtitle_track:true,subtitle_tracks:tracks,busy:false});
let shortcutState=at(A),sent;
const post=async(_,body)=>{sent=body;return {session_id:B,message:"Subtitle-track change requested."}};
const act=async(action,_,extra)=>{await post("/api/action",{action,...extra})};
"""
    checks = r"""
(async()=>{
  picked();await new Promise(setImmediate);
  renderSmartSubtitles(at(A));renderSmartSubtitles(at(B));  // late old status, then the rotated one
  assert.equal(dialog.open,true);
  assert.equal(feedback.textContent,"Subtitle-track change requested.");
  assert.equal(sent.action,"subtitle_track");
  assert.deepEqual(sent.payload,{track_id:TRACK});
  assert.equal(sent.expected_session_id,A);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    subprocess.run(["node", "-"], input=harness + render + change + pick + checks, text=True,
                   check=True, timeout=10)


def test_queued_local_subtitles_fence_late_reads_and_revoke_sidecars():
    from portal_caption_tools import JS
    from portal_local_preview import SCRIPT

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    start = SCRIPT.index("const captionTracks=")
    end = SCRIPT.index("function dialogueOwns(", start)
    harness = r"""
const assert=require("node:assert/strict");
const mk=()=>({value:"",open:false,addEventListener(){},replaceChildren(){this.options=[]},
  append(o){(this.options??=[]).push(o)},close(){this.open=false},showModal(){this.open=true}});
const elements=new Map(),video={dataset:{},textTracks:[],append(t){this.textTracks.push(t.track)}};
video.textTracks.addEventListener=video.addEventListener=()=>{};
const document={getElementById(id){if(!elements.has(id))elements.set(id,mk());return elements.get(id)},
  createElement(tag){
    if(tag!=="track")return mk();
    const track={kind:"subtitles",label:"",mode:"disabled",activeCues:[],addEventListener(){}};
    return {track,addEventListener(){},set label(v){track.label=v},remove(){video.textTracks.splice(video.textTracks.indexOf(track),1)}};
  }};
const revoked=[],created=[];
const URL={createObjectURL(){const u="blob:fixture-"+created.length;created.push(u);return u},
  revokeObjectURL(u){revoked.push(u)}};
class Blob{}
let source={id:"a",title:"Film"},session="",active=true;
const localReady=()=>active;
const endDialogue=()=>{};
"""
    checks = r"""
(async()=>{
  const file={name:"Film.en.srt",size:50,arrayBuffer:async()=>new TextEncoder().encode("1\n00:00:01,000 --> 00:00:02,000\nHello\n").buffer};
  syncPreviewSubtitleEntry(true);
  assert.equal(subButton.hidden,false);
  await loadPreviewSubtitles([file]);
  assert.equal(video.textTracks.length,1);
  assert.equal(video.textTracks[0].mode,"showing");
  assert.equal(created.length,1);
  assert.equal(subPick.value,"0");
  let finish;
  const late={...file,arrayBuffer:()=>new Promise(resolve=>{finish=resolve})};
  const old=loadPreviewSubtitles([late]);
  clearPreviewSubtitles();source={id:"b",title:"Next"};
  finish(await file.arrayBuffer());await old;
  assert.equal(video.textTracks.length,0);
  assert.deepEqual(revoked,created);
  assert.equal(created.length,1);
  await loadPreviewSubtitles([file]);
  assert.equal(video.textTracks.length,1);
  clearPreviewSubtitles();active=false;syncPreviewSubtitleEntry(false);
  assert.equal(subButton.hidden,true);
  assert.deepEqual(revoked,created);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=local.HELPERS + harness + JS + SCRIPT[start:end] + checks,
                   text=True, check=True, timeout=10)
