"""Local player delivery-path chip (#5153): observed, never planned.

The server names how the exact leased output was produced; the browser shows
Direct only after it has really loaded the original file. Synthetic: no browser,
no receiver, no encoder.
"""
import shutil
import subprocess

import pytest

import delivery_path
import portal_local_preview as local
import portal_local_rendition as worker
from portal_local_rendition_admission import Leased
from portal_local_route import Route
from test_local_soundtrack_switch_5030 import HARNESS, PREAMBLE, check
from test_portal_local_tracks_5030 import (_Handler, _Service, call, dual_facts, hevc_facts,
                                           http_source, service, source, wait_ready, wait_state)

NODE = shutil.which("node")
GENERIC = "The file is being converted to play on this device."


def test_the_default_profile_is_a_transcode_and_a_route_names_itself(tmp_path):
    assert worker.profile_mode() == "transcode"
    assert worker.profile_mode(Route("remux", 0, 1)) == "remux"
    assert worker.profile_mode(Route("transcode", 0, 1)) == "transcode"
    built = worker.command("ffmpeg", tmp_path / "in.mkv", tmp_path / "out.mp4", "video", 1024)
    assert "libx264" in built                     # the claim matches what really runs


@pytest.mark.parametrize("facts,audio,mode", [(dual_facts, 2, "remux"),
                                              (hevc_facts, 2, "transcode"),
                                              (dual_facts, None, "transcode")])
def test_a_lease_names_the_mode_of_the_output_it_holds(tmp_path, facts, audio, mode):
    args = source(tmp_path)
    admission = service(tmp_path / "cache", probe=lambda *a, **kw: facts())
    options = {} if audio is None else {"audio": audio}
    try:
        wait_ready(admission, args)
        wait_state(admission, args, "ready", **options)
        with admission.lease(*args, **options) as hit:
            assert isinstance(hit, Leased) and hit.mode == mode
            path, generation = hit                # still the two-part serving contract
            assert path.is_file() and len(generation) == 64
    finally:
        admission.close()


@pytest.mark.parametrize("mode,chip,reason", [("remux", "Remux", GENERIC),
                                              ("transcode", "Transcode", GENERIC),
                                              ("planned-remux", "Unknown", ""),
                                              (None, "Unknown", "")])
def test_a_ready_preparation_reports_the_leased_mode(tmp_path, mode, chip, reason):
    path, generation = http_source(tmp_path)
    handler = _Handler(_Service(request_state="ready", lease_hit=Leased((path, "b" * 64), mode)))
    call(handler, path, {"preview": ["1"], "prepare": ["1"], "generation": [generation]})
    status, payload = handler.sent[0]
    assert status == 200 and payload["delivery"] == {"chip": chip, "reason": reason}
    assert payload["rendition"] == "b" * 64


def test_a_lease_that_cannot_say_how_it_was_made_is_unknown(tmp_path):
    path, generation = http_source(tmp_path)
    handler = _Handler(_Service(request_state="ready", lease_hit=(path, "b" * 64)))
    call(handler, path, {"preview": ["1"], "prepare": ["1"], "generation": [generation]})
    assert handler.sent[0][1]["delivery"] == {"chip": "Unknown", "reason": ""}


def test_pending_work_and_the_direct_descriptor_claim_no_delivery_path(tmp_path):
    path, generation = http_source(tmp_path, name="plain.mp4")
    handler = _Handler(_Service(request_state="pending"))
    call(handler, path, {"preview": ["1"], "prepare": ["1"], "generation": [generation]})
    call(handler, path, {"preview": ["1"]})
    assert [status for status, _ in handler.sent] == [202, 200]
    assert all("delivery" not in payload for _, payload in handler.sent)


def test_the_page_uses_the_shared_labels_and_one_status_region():
    for label in (*delivery_path._CHIPS.values(), delivery_path.UNKNOWN):
        assert f'"{label}"' in local.SCRIPT or f"{label}:" in local.SCRIPT, label
    chip = local.HTML.split('id="localPreviewPath"', 1)[1].split(">", 1)[0]
    assert "hidden" in chip and "role=\"status\"" not in chip and "aria-live" not in chip
    # The Smart Subtitles dialog owns its own status line; the player has exactly one.
    player = local.HTML.split('<dialog id="localPreviewSubtitleDialog"', 1)[0]
    player += local.HTML.split("</dialog>", 1)[1]
    assert player.count('role="status"') == 1
    assert "#localPreviewPath[hidden]{display:none}" in local.CSS
    assert "white-space:nowrap" in local.CSS.split("#localPreviewPath{", 1)[1].split("}", 1)[0]
    block = local.SCRIPT.split("function showPath", 1)[1].split("function select(s){", 1)[0]
    assert "innerHTML" not in block


SLICE_START = "function syncControls(){"
SLICE_END = 'video.addEventListener("play"'

SETUP = r"""
const pathChip=el("localPreviewPath");pathChip.hidden=true;
const device=el("localPreviewDevice"),autoplay=el("localPreviewAutoplay");
function applyPicture(){}
const loaded=()=>video.listeners.loadedmetadata.forEach(fn=>fn());
function queued(){
  source={id:"sample",title:"Sample",kind:"video",key:"local",position:0};session="csrf";
}
const shown=()=>pathChip.hidden?null:pathChip.textContent;
"""


def run(scenario: str):
    script = local.SCRIPT
    block = script[script.index(SLICE_START):script.index(SLICE_END)]
    assert "function showPath" in block and "loadedmetadata" in block
    block = block.replace('const pathChip=document.getElementById("localPreviewPath");', "")
    return subprocess.run([NODE, "-"], input=HARNESS + SETUP + block + PREAMBLE + scenario,
                          capture_output=True, text=True, timeout=30)


@pytest.mark.skipif(not NODE, reason="requires Node.js")
def test_direct_is_shown_only_after_the_original_file_has_loaded_here():
    check(run(r"""
(async()=>{
  queued();
  replies.push(reply(200,{ok:true,generation:GENERATION,mime:"video/mp4",delivery:{chip:"Remux",reason:"x"}}));
  await begin();
  assert.equal(shown(),null);               // a descriptor is a plan, not playback
  loaded();
  assert.equal(shown(),"Direct");
  assert.ok(pathChip.attrs["aria-label"].startsWith("Delivery to this device: Direct. "));
  assert.ok(pathChip.title.length>0);
  // The browser then fails to decode it: the claim is withdrawn while a copy is prepared.
  replies.push(reply(202,{ok:true,state:"pending",generation:GENERATION}));
  void prepareLocal(nativeGeneration,0);    // what the decode-error handler does
  await settle();
  assert.equal(shown(),"Preparing");
  clear();
  assert.equal(shown(),null);
  assert.equal(pathChip.title,"");
  assert.equal("aria-label" in pathChip.attrs,false);
  console.log("ok");
})().catch(err=>{console.error(err);process.exit(1)});
"""))


@pytest.mark.skipif(not NODE, reason="requires Node.js")
@pytest.mark.parametrize("delivery,chip,title", [
    ('{chip:"Remux",reason:"Repackaged for this device."}', "Remux", "Repackaged for this device."),
    ('{chip:"Transcode",reason:"' + "r" * 400 + '"}', "Transcode", "r" * 160),
    ('{chip:"Direct",reason:"claimed"}', "Unknown", "How this is reaching this device is not known."),
    ('{chip:"<b>Remux</b>",reason:"x"}', "Unknown", "How this is reaching this device is not known."),
    ('"Remux"', "Unknown", "How this is reaching this device is not known."),
    ("undefined", "Unknown", "How this is reaching this device is not known."),
])
def test_a_prepared_copy_shows_the_served_path_once_loaded(delivery, chip, title):
    check(run(r"""
(async()=>{
  queued();
  replies.push(reply(415,{ok:false}));
  replies.push(reply(202,{ok:true,state:"pending",generation:GENERATION}));
  void begin();
  await settle();
  assert.equal(shown(),"Preparing");
  replies.push(reply(200,{ok:true,generation:GENERATION,rendition:RENDITION,mime:"video/mp4",delivery:%s}));
  await new Promise(resolve=>setTimeout(resolve,1700));
  assert.equal(shown(),"Preparing");        // ready on the server is not yet loaded here
  loaded();
  assert.equal(shown(),%s);
  assert.equal(pathChip.title,%s);
  console.log("ok");
})().catch(err=>{console.error(err);process.exit(1)});
""" % (delivery, repr(chip).replace("'", '"'), repr(title).replace("'", '"'))))


@pytest.mark.skipif(not NODE, reason="requires Node.js")
def test_a_failed_soundtrack_switch_keeps_the_chip_of_what_is_still_playing():
    check(run(r"""
(async()=>{
  live(null,"/api/media/sample?preview=1&generation="+GENERATION);listTracks();
  nativeGeneration=GENERATION;loaded();
  assert.equal(shown(),"Direct");
  replies.push(reply(422,{ok:false,error:"That soundtrack cannot play on this device."}));
  chooseAudio("2");
  await settle();
  assert.equal(shown(),"Direct");           // never Preparing over live playback
  replies.push(reply(200,{ok:true,generation:GENERATION,rendition:RENDITION,mime:"video/mp4",audio:1,
                          delivery:{chip:"Remux",reason:"Repackaged."}}));
  chooseAudio("1");
  await settle();
  assert.equal(shown(),"Preparing");        // the old source is gone; no stale claim
  loaded();
  assert.equal(shown(),"Remux");
  console.log("ok");
})().catch(err=>{console.error(err);process.exit(1)});
"""))
