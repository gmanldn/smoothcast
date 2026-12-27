"""Local soundtrack selection: bounded policy, evidence and route binding (#5030).

Synthetic and deterministic: no receiver, no network, no real encoder unless a
test explicitly proves the selected stream with FFmpeg.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import pytest

import portal_local_tracks as tracks
from portal_local_rendition_admission import RenditionAdmission
from portal_local_rendition_cache import RenditionCache
from portal_local_route import Route

LIMIT = 2 * 1024**2
REFUSED_MISSING = "That soundtrack is not in this media."
REFUSED_INVALID = "That soundtrack is not available for local playback."
REFUSED_UNPLAYABLE = "That soundtrack cannot play on this device."


def video_row(index=0, **overrides):
    row = {"index": index, "codec_type": "video", "codec_name": "h264", "profile": "High",
           "level": 41, "pix_fmt": "yuv420p", "width": 1920, "height": 1080,
           "disposition": {"default": 1}}
    row.update(overrides)
    return row


def audio_row(index, **overrides):
    row = {"index": index, "codec_type": "audio", "codec_name": "aac", "profile": "LC",
           "channels": 2, "disposition": {"default": 0}}
    row.update(overrides)
    return row


def dual_facts():
    return {"format_name": "matroska,webm", "streams": [
        video_row(),
        audio_row(1, tags={"language": "eng"}, disposition={"default": 1}),
        audio_row(2, tags={"language": "deu", "title": "Commentary"}),
    ]}


def hevc_facts():
    return {"streams": [video_row(codec_name="hevc"), audio_row(1), audio_row(2)]}


# -- bounded track policy --------------------------------------------------

def test_audio_rows_are_labelled_from_the_source_and_index_ordered():
    rows = tracks.audio_rows(dual_facts())
    assert [row["index"] for row in rows] == [1, 2]
    assert rows[0] == {"index": 1, "label": "eng · AAC 2ch", "codec": "aac",
                       "channels": 2, "default": True}
    assert rows[1]["label"] == "Commentary · AAC 2ch"
    assert rows[1]["default"] is False


def test_audio_rows_never_invent_a_language_or_echo_a_path():
    facts = {"streams": [audio_row(0, tags={"language": "eng"}),
                         audio_row(1, tags={"language": "/private/movie.mkv"}),
                         audio_row(2, tags={"title": "y" * 60}),
                         audio_row(3, codec_name=None, channels="two"),
                         audio_row(4, tags={"title": "z" * 400}),
                         {"index": True, "codec_type": "audio"},
                         {"index": -1, "codec_type": "audio"},
                         {"index": 5, "codec_type": "subtitle"},
                         {"index": 6, "codec_type": "audio"}]}
    rows = tracks.audio_rows(facts)
    assert [row["index"] for row in rows] == [0, 1, 2, 3, 4, 6]
    assert rows[0]["label"] == "eng · AAC 2ch"
    assert rows[1]["label"] == "AAC 2ch"        # a path-like tag is dropped, not echoed
    assert rows[1]["codec"] == "aac"
    assert rows[2]["label"] == "y" * 40 + " · AAC 2ch"   # bounded tag, keeping the codec
    assert rows[3]["label"] == "Audio track"    # no codec evidence, so no claimed codec
    assert rows[4]["label"] == "AAC 2ch"        # an absurd tag is refused outright
    assert all(len(row["label"]) <= tracks.MAX_LABEL for row in rows)


@pytest.mark.parametrize("facts", [None, {}, {"streams": []}, {"streams": [None]},
                                   {"streams": [{}] * 129}, {"streams": "video"}])
def test_unusable_evidence_offers_nothing(facts):
    assert tracks.audio_rows(facts) == []
    index, reason = tracks.select_audio(facts, 0)
    assert index is None and reason == REFUSED_MISSING


def test_audio_rows_are_bounded():
    rows = tracks.audio_rows({"streams": [audio_row(index) for index in range(40)]})
    assert len(rows) == tracks.MAX_ROWS == 32


@pytest.mark.parametrize("requested", ["1", True, -1, 70000, 9, None, 1.5])
def test_select_audio_refuses_with_a_reason(requested):
    index, reason = tracks.select_audio(dual_facts(), requested)
    assert index is None
    assert reason == (REFUSED_MISSING if isinstance(requested, int) and not isinstance(requested, bool)
                      and 0 <= requested <= tracks.MAX_INDEX else REFUSED_INVALID)


def test_lossless_choice_keeps_the_chosen_track():
    route, reason = tracks.audio_choice(dual_facts(), "video", 2)
    assert (route, reason) == (Route("remux", 0, 2, 'video/mp4; codecs="avc1.640029, mp4a.40.2"'), "")
    audio_route, _ = tracks.audio_choice({"streams": [audio_row(1), audio_row(2)]}, "audio", 2)
    assert audio_route == Route("remux", None, 2, 'audio/mp4; codecs="mp4a.40.2"')


def test_incompatible_source_still_offers_the_chosen_track_by_transcoding_it():
    route, reason = tracks.audio_choice(hevc_facts(), "video", 2)
    assert (route, reason) == (Route("transcode", 0, 2), "")
    assert route.mode == "transcode"


def test_ambiguous_video_is_refused_honestly():
    facts = {"streams": [video_row(0, disposition={}), video_row(1, disposition={}),
                         audio_row(2)]}
    assert tracks.audio_choice(facts, "video", 2) == (None, REFUSED_UNPLAYABLE)
    menu = tracks.audio_menu(facts, "video")
    assert [row["index"] for row in menu] == [2]
    assert menu[0]["available"] is False and menu[0]["reason"] == REFUSED_UNPLAYABLE
    assert menu[0]["label"] == "AAC 2ch"          # visible, honestly unavailable


def test_cover_art_is_never_mistaken_for_an_ambiguous_video():
    facts = {"streams": [video_row(0),
                         {"index": 1, "codec_type": "video", "disposition": {"attached_pic": 1}},
                         audio_row(2)]}
    route, reason = tracks.audio_choice(facts, "video", 2)
    assert (route.mode, route.video_index, reason) == ("remux", 0, "")


def test_audio_menu_marks_every_track_it_can_play():
    menu = tracks.audio_menu(hevc_facts(), "video")
    assert [row["index"] for row in menu] == [1, 2]
    assert all(row["available"] and row["reason"] == "" for row in menu)


# -- selected-track preparation --------------------------------------------

def test_transcode_route_maps_exactly_the_chosen_streams(tmp_path):
    from portal_local_rendition import MAX_BYTES, command
    built = command("ffmpeg", tmp_path / "in.mkv", tmp_path / "out.mp4", "video", MAX_BYTES,
                    route=Route("transcode", 0, 2))
    assert [built[i + 1] for i, arg in enumerate(built) if arg == "-map"] == ["0:0", "0:2"]
    assert built[built.index("-c:v") + 1] == "libx264"
    assert built[built.index("-c:a") + 1] == "aac"
    audio_only = command("ffmpeg", tmp_path / "in.mkv", tmp_path / "out.m4a", "audio", MAX_BYTES,
                         route=Route("transcode", None, 3))
    assert [audio_only[i + 1] for i, arg in enumerate(audio_only) if arg == "-map"] == ["0:3"]


@pytest.mark.parametrize("kind,route", [
    ("video", Route("transcode", None, 2)), ("audio", Route("transcode", 0, 2)),
    ("audio", Route("transcode", None, None)), ("video", Route("direct")),
    ("video", Route("remux", 0, 0)),
])
def test_invalid_selection_is_rejected(tmp_path, kind, route):
    from portal_local_rendition import MAX_BYTES, command, rendition_key
    with pytest.raises(ValueError):
        rendition_key("a" * 64, kind, route=route)
    with pytest.raises(ValueError):
        command("ffmpeg", tmp_path / "in.mkv", tmp_path / "out.mp4", kind, MAX_BYTES, route=route)


def test_single_stream_transcode_routes_stay_valid(tmp_path):
    from portal_local_rendition import MAX_BYTES, command, rendition_key
    for kind, route, maps in (("video", Route("transcode", 0, None), ["0:0"]),
                              ("audio", Route("transcode", None, 3), ["0:3"])):
        assert rendition_key("a" * 64, kind, route=route)
        built = command("ffmpeg", tmp_path / "in.mkv", tmp_path / "out.mp4", kind, MAX_BYTES,
                        route=route)
        assert [built[i + 1] for i, arg in enumerate(built) if arg == "-map"] == maps


def test_each_selected_track_has_its_own_rendition_identity():
    from portal_local_rendition import rendition_key
    digest = "a" * 64
    routes = (None, Route("remux", 0, 1), Route("remux", 0, 2),
              Route("transcode", 0, 1), Route("transcode", 0, 2))
    keys = {rendition_key(digest, "video", route=route) for route in routes}
    assert len(keys) == len(routes)
    assert (rendition_key(digest, "video", route=Route("transcode", 0, 1))
            == rendition_key(digest, "video", route=Route("transcode", 0, 1)))


# -- admission: bounded evidence and a server-derived route ----------------

def source(root, name="dual.mkv", data=b"source"):
    from portal_local_rendition import _generation as generation
    path = root / name
    path.write_bytes(data)
    return path, generation(path), "video"


def service(root, *, probe, prepare=None, verify=None, capacity=8):
    import hashlib as _hashlib
    import tempfile as _tempfile

    def default_verify(path, generation, **kwargs):
        return _hashlib.sha256(path.read_bytes()).hexdigest()

    def default_prepare(path, directory, kind, generation, **kwargs):
        target = Path(_tempfile.mkdtemp(dir=directory)) / "media.mp4"
        target.write_bytes(b"prepared")
        return target

    return RenditionAdmission(
        root, max_identities=capacity, verify=verify or default_verify, probe=probe,
        cache_factory=lambda directory: RenditionCache(
            directory, budget=LIMIT, job_bytes=LIMIT,
            prepare=prepare or default_prepare))


def wait_state(service_, args, expected, **kwargs):
    deadline = time.monotonic() + 5
    last = None
    while time.monotonic() < deadline:
        last = service_.request(*args, **kwargs)
        if last == expected:
            return
        time.sleep(.01)
    pytest.fail(f"admission did not reach {expected}; last {last}")


def wait_ready(service_, args):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state, rows = service_.describe(*args)
        if state == "ready":
            return rows
        time.sleep(.01)
    pytest.fail("track evidence did not become ready")


def test_listing_soundtracks_never_encodes_or_blocks(tmp_path):
    import threading
    args = source(tmp_path)
    probes, prepares = [], []
    started, release = threading.Event(), threading.Event()

    def probe(path, generation, **kwargs):
        probes.append((path, generation))
        started.set()
        assert release.wait(5)
        return dual_facts()

    admission = service(tmp_path / "cache", probe=probe,
                        prepare=lambda *a, **kw: prepares.append(1))
    try:
        assert admission.describe(*args) == ("verifying", None)
        assert started.wait(5)
        release.set()
        rows = wait_ready(admission, args)
        assert [row["index"] for row in rows] == [1, 2]
        assert rows[0]["available"] is True and rows[0]["label"] == "eng · AAC 2ch"
        assert prepares == []                       # evidence alone never encodes
        assert probes and probes[0][1] == args[1]   # bound to the exact generation
    finally:
        admission.close()


def test_missing_probe_tools_report_no_tracks_rather_than_guessing(tmp_path):
    args = source(tmp_path)
    admission = service(tmp_path / "cache", probe=lambda *a, **kw: {})
    try:
        assert wait_ready(admission, args) == []
    finally:
        admission.close()


def test_track_evidence_is_fenced_to_the_current_generation(tmp_path):
    args = source(tmp_path)
    admission = service(tmp_path / "cache", probe=lambda *a, **kw: dual_facts())
    try:
        args[0].write_bytes(b"replaced bytes")
        assert admission.describe(*args)[0] == "stale"
    finally:
        admission.close()


def test_selection_prepares_and_serves_only_the_chosen_track(tmp_path):
    args = source(tmp_path)
    routes = []

    def prepare(path, directory, kind, generation, **kwargs):
        route = kwargs.get("route")
        routes.append(route)
        target = Path(tempfile.mkdtemp(dir=directory)) / "media.mp4"
        target.write_bytes(f"track-{route.audio_index}".encode())
        return target

    admission = service(tmp_path / "cache", probe=lambda *a, **kw: dual_facts(),
                        prepare=prepare)
    try:
        wait_ready(admission, args)
        wait_state(admission, args, "ready", audio=2)
        assert [(route.mode, route.video_index, route.audio_index) for route in routes] == [
            ("remux", 0, 2)]
        assert routes[0].mime == 'video/mp4; codecs="avc1.640029, mp4a.40.2"'
        with admission.lease(*args, audio=2) as hit:
            assert hit and hit[0].read_bytes() == b"track-2"
        # A read without the same selection can never be handed another track.
        with admission.lease(*args) as hit:
            assert hit is None
        with admission.lease(*args, audio=1) as hit:
            assert hit is None
    finally:
        admission.close()


def test_refused_selection_is_explained_and_encodes_nothing(tmp_path):
    args = source(tmp_path)
    prepares = []
    admission = service(tmp_path / "cache", probe=lambda *a, **kw: dual_facts(),
                        prepare=lambda *a, **kw: prepares.append(1))
    try:
        wait_ready(admission, args)
        assert admission.request(*args, audio=9) == "unsupported"
        assert admission.refusal(*args) == REFUSED_MISSING
        assert admission.request(*args, audio=True) == "unsupported"
        assert prepares == []
        with admission.lease(*args, audio=9) as hit:
            assert hit is None
    finally:
        admission.close()


def test_a_track_choice_and_a_route_are_never_combined(tmp_path):
    args = source(tmp_path)
    admission = service(tmp_path / "cache", probe=lambda *a, **kw: dual_facts())
    try:
        with pytest.raises(ValueError):
            admission.request(*args, audio=2, route=Route("remux", 0, 2))
        with pytest.raises(ValueError):
            with admission.lease(*args, audio=2, route=Route("remux", 0, 2)):
                pass
    finally:
        admission.close()


# -- authenticated HTTP surface --------------------------------------------

class _Service:
    """Fixed admission answers plus a record of what the route asked for."""

    def __init__(self, *, describe=("ready", []), request_state="pending", refusal="",
                 lease_hit=None):
        self.describe_answer = describe
        self.request_state = request_state
        self.refusal_text = refusal
        self.lease_hit = lease_hit
        self.calls = []
        self.leases = []
        self.created = 0

    def get(self, *, create=False):
        self.created += int(bool(create))
        return self

    def describe(self, path, generation, kind):
        self.calls.append(("describe", kind))
        state, rows = self.describe_answer
        return state, list(rows)

    def request(self, path, generation, kind, *, retry=False, audio=None, route=None):
        self.calls.append(("request", kind, retry, audio))
        return self.request_state

    def refusal(self, path, generation, kind):
        self.calls.append(("refusal",))
        return self.refusal_text

    def lease(self, path, generation, kind, *, audio=None, route=None):
        return _Lease(self, kind, audio)


class _Lease:
    def __init__(self, service, kind, audio):
        self.service = service
        self.kind, self.audio = kind, audio

    def __enter__(self):
        self.service.leases.append((self.kind, self.audio))
        return self.service.lease_hit

    def __exit__(self, *_exc):
        return False


class _Handler:
    """The minimum surface the prepared-local route uses, with no sockets."""

    class _Server:
        def __init__(self, service):
            self.local_renditions = service

        @staticmethod
        def session_csrf(token):
            return "session"

    def __init__(self, service, *, csrf="session"):
        self.server = self._Server(service)
        self.headers = {"X-CSRF-Token": csrf} if csrf is not None else {}
        self.sent = []

    def _cookie_token(self):
        return "token"

    def _send(self, status, payload, *_args, **_kwargs):
        self.sent.append((status, payload))


def http_source(tmp_path, name="dual.mkv", data=b"source"):
    path = tmp_path / name
    path.write_bytes(data)
    return path, _generation(path)


def _generation(path):
    from portal_local_rendition import _generation as generation
    return generation(path)


def call(handler, path, query, *, head=False):
    import portal_local_preview_http as preview_http
    return preview_http.serve(handler, {"path": str(path)}, query, head=head,
                              write_headers=lambda *_a, **_kw: None)


def test_track_listing_is_authenticated_generation_bound_and_read_only(tmp_path):
    path, generation = http_source(tmp_path)
    rows = [{"index": 1, "label": "eng · AAC 2ch", "codec": "aac", "channels": 2,
             "default": True, "available": True, "reason": ""}]
    service = _Service(describe=("ready", rows))
    handler = _Handler(service)
    call(handler, path, {"preview": ["1"], "tracks": ["1"], "generation": [generation]})
    assert handler.sent == [(200, {"ok": True, "generation": generation, "audio_tracks": rows})]
    assert service.calls == [("describe", "video")]

    service = _Service(describe=("verifying", []))
    handler = _Handler(service)
    call(handler, path, {"preview": ["1"], "tracks": ["1"], "generation": [generation]})
    assert handler.sent == [(202, {"ok": True, "state": "verifying", "generation": generation})]


def test_track_listing_refuses_unconfirmed_stale_or_wrong_requests(tmp_path):
    path, generation = http_source(tmp_path)
    handler = _Handler(_Service(describe=("ready", [])), csrf=None)
    _expect_error(handler, path, {"preview": ["1"], "tracks": ["1"], "generation": [generation]}, 403)
    handler = _Handler(_Service(describe=("ready", [])))
    _expect_error(handler, path, {"preview": ["1"], "tracks": ["1"], "generation": ["0" * 64]}, 409)
    _expect_error(handler, path, {"preview": ["1"], "tracks": ["1"], "generation": [generation]},
                  400, head=True)
    handler = _Handler(_Service(describe=("failed", [])))
    _expect_error(handler, path, {"preview": ["1"], "tracks": ["1"], "generation": [generation]}, 422)
    handler = _Handler(_Service(describe=("stale", [])))
    _expect_error(handler, path, {"preview": ["1"], "tracks": ["1"], "generation": [generation]}, 409)


@pytest.mark.parametrize("query", [
    {"preview": ["1"], "tracks": ["1"]},                                    # no generation
    {"preview": ["1"], "tracks": ["1"], "generation": ["a" * 64], "prepare": ["1"]},
    {"preview": ["1"], "tracks": ["1"], "generation": ["a" * 64], "audio": ["1"]},
    {"preview": ["1"], "tracks": ["1"], "generation": ["a" * 64], "retry": ["1"]},
    {"preview": ["1"], "audio": ["1"]},                                     # no prepare/rendition
    {"preview": ["1"], "prepare": ["1"], "audio": ["abc"]},
    {"preview": ["1"], "prepare": ["1"], "audio": ["99999"]},
    {"preview": ["1"], "prepare": ["1"], "audio": ["1", "2"]},
    {"preview": ["1"], "prepare": ["1"], "audio": ["1"], "tracks": ["1"]},
    {"preview": ["1"], "prepare": ["1"], "soundtrack": ["1"]},
])
def test_malformed_track_or_soundtrack_queries_are_rejected(tmp_path, query):
    path, _generation_ignored = http_source(tmp_path)
    handler = _Handler(_Service())
    _expect_error(handler, path, query, 400)
    assert handler.server.local_renditions.calls == []


def test_prepare_with_a_soundtrack_passes_only_the_index_and_echoes_it(tmp_path):
    path, generation = http_source(tmp_path)
    service = _Service(request_state="ready", lease_hit=(path, "b" * 64))
    handler = _Handler(service)
    call(handler, path, {"preview": ["1"], "prepare": ["1"], "generation": [generation],
                         "audio": ["2"], "retry": ["1"]})
    assert service.calls == [("request", "video", True, 2)]
    assert service.leases == [("video", 2)]
    assert handler.sent == [(200, {"ok": True, "generation": generation, "rendition": "b" * 64,
                                   "mime": "video/mp4", "audio": 2,
                                   "delivery": {"chip": "Unknown", "reason": ""}})]


@pytest.mark.parametrize("state,status", [("pending", 202), ("verifying", 202), ("stale", 409)])
def test_pending_soundtrack_work_is_polled_honestly(tmp_path, state, status):
    path, generation = http_source(tmp_path)
    service = _Service(request_state=state)
    handler = _Handler(service)
    if status == 409:
        _expect_error(handler, path, {"preview": ["1"], "prepare": ["1"], "generation": [generation],
                                      "audio": ["3"]}, 409)
    else:
        call(handler, path, {"preview": ["1"], "prepare": ["1"], "generation": [generation],
                             "audio": ["3"]})
        assert handler.sent == [(202, {"ok": True, "state": state, "generation": generation,
                                       "audio": 3})]


def test_refused_soundtrack_is_explained_not_substituted(tmp_path):
    from portal_media import MediaError
    path, generation = http_source(tmp_path)
    service = _Service(request_state="unsupported", refusal=REFUSED_UNPLAYABLE)
    handler = _Handler(service)
    exc = _expect_error(handler, path, {"preview": ["1"], "prepare": ["1"],
                                        "generation": [generation], "audio": ["2"]}, 422)
    assert exc.message == REFUSED_UNPLAYABLE
    assert service.calls[-1] == ("refusal",)
    assert MediaError is type(exc)


def test_a_read_lease_carries_the_same_soundtrack_choice(tmp_path):
    path, generation = http_source(tmp_path)
    handler = _Handler(_Service())
    _expect_error(handler, path, {"preview": ["1"], "generation": [generation],
                                  "rendition": ["a" * 64], "audio": ["2"]}, 409)
    assert handler.server.local_renditions.leases == [("video", 2)]


def _expect_error(handler, path, query, status, *, head=False):
    from portal_media import MediaError
    with pytest.raises(MediaError) as exc:
        call(handler, path, query, head=head)
    assert exc.value.status == status
    assert handler.sent == []
    return exc.value


# -- browser-side rules (no browser, no receiver) --------------------------

JS_HARNESS = r"""
const assert=require("node:assert/strict");
const nodes={};
function node(id){return nodes[id]??(nodes[id]={id,value:"",textContent:"",disabled:false,
  dataset:{},children:[],append(child){this.children.push(child)},
  replaceChildren(){this.children.length=0},listeners:{},
  addEventListener(k,fn){this.listeners[k]=fn}})}
const document={getElementById:id=>node(id),
  createElement:()=>({value:"",textContent:"",disabled:false,dataset:{}})};
const audioPick=node("localPreviewAudio"),audioRow=node("localPreviewAudioRow");
const root=node("localPreview"),queueViewSwitch=node("localPreviewViewSwitch");
let running=true,source={id:"sample",kind:"video"},session="csrf",epoch=1,playlist=[],
    metadataReady=false,startAt=3,video={currentTime:0},preparedAttempted=false,
    nativeGeneration=null;
const notes=[],prepares=[],urls=[],roomActions=[];
let replies=[];
function note(text){notes.push(text)}
function syncControls(){}
function prepareLocal(generation,position,audio){
  prepares.push([generation,position,audio]);return Promise.resolve()}
async function descriptor(url){urls.push(url);return replies.shift()||{status:202,data:{ok:true}}}
const setTimeout=(fn)=>{Promise.resolve().then(fn);return 1}; // asynchronous like a real timer
const clearTimeout=()=>{};
"""

JS_SCENARIO = r"""
(async()=>{
  preparedGeneration="g".repeat(64);        // a prepared rendition is what plays here
  updateAudio([
    {index:1,label:"eng · AAC 2ch",codec:"aac",channels:2,default:true,available:true,reason:""},
    {index:2,label:"Commentary · AAC 2ch",codec:"aac",channels:2,default:false,available:false,
     reason:"That soundtrack cannot play on this device."},
    {index:"9",label:""}
  ]);
  // Only the default option and the real tracks survive; unavailable is explained.
  assert.equal(audioPick.children.length,3);
  assert.equal(audioPick.children[0].value,"");
  assert.equal(audioPick.children[1].value,"1");
  assert.equal(audioPick.children[2].value,"2");
  assert.equal(audioPick.children[2].disabled,true);
  assert.ok(audioPick.children[2].textContent.includes("cannot play on this device"));
  // Picking a track switches this device only, from where playback is now.
  audioPick.value="2";audioPick.listeners.change();
  assert.equal(prepares.length,1);
  assert.deepEqual(prepares[0],["g".repeat(64),3,2]);
  assert.ok(notes.some(text=>text.includes("Switching soundtrack")));
  assert.deepEqual(roomActions,[]);           // the room and the TV are never touched
  // Re-picking the soundtrack already in use changes nothing.
  audioPick.listeners.change();
  assert.equal(prepares.length,1);
  // Track evidence is generation-bound, CSRF-signed and polled, not guessed.
  replies=[{status:202,data:{ok:true,state:"verifying",generation:"a".repeat(64)}},
           {status:200,data:{ok:true,generation:"a".repeat(64),
             audio_tracks:[{index:4,label:"Late track",available:true,reason:""}]}}];
  await loadTracks("a".repeat(64),epoch);
  assert.equal(urls.length,2);
  assert.ok(urls[0].includes("&tracks=1&generation="+"a".repeat(64)));
  assert.equal(audioPick.children.length,2);
  assert.equal(audioPick.children[1].value,"4");
  // A refused source never fabricates a list.
  replies=[{status:409,data:{ok:false}}];
  await loadTracks("b".repeat(64),epoch);
  assert.equal(audioPick.children.length,2);
  console.log("ok");
})().catch(err=>{console.error(err);process.exit(1)});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_soundtrack_picker_rules_and_requests():
    import portal_local_preview as preview
    script = preview.SCRIPT
    block = script[script.index("let audioTracks="):script.index("function clear(){")]
    # loadTracks calls shared helpers declared elsewhere in the script.
    helpers = (script[script.index("const validGeneration="):].split("\n", 1)[0] + "\n"
               + script[script.index("function waitPoll("):script.index("function failLocal(")])
    block = helpers + "\n" + block
    result = subprocess.run(["node", "-"], input=JS_HARNESS + block + JS_SCENARIO,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr + result.stdout



def test_selected_audio_cache_cannot_reuse_legacy_optional_map():
    import hashlib
    from portal_local_rendition import rendition_key
    digest = "a" * 64
    old = hashlib.sha256(f"local-transcode-mp4-v1:0:2:video:{digest}".encode("ascii")).hexdigest()
    assert rendition_key(digest, "video", route=Route("transcode", 0, 2)) != old
    silent = hashlib.sha256(f"local-transcode-mp4-v1:0:None:video:{digest}".encode("ascii")).hexdigest()
    assert rendition_key(digest, "video", route=Route("transcode", 0, None)) == silent
