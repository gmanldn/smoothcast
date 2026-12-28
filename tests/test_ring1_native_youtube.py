"""Offline native YouTube queue, acknowledgement and finish contracts (#7789)."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

import cast_receiver_port
import headless_owner
import headless_portal
from headless_portal_youtube import HeadlessYouTubeMixin
import native_youtube as yt
import youtube_captions as captions
import portal_commands
import portal
from portal_errors import PortalRequestError
import receiver_watch as rw
import room_checkpoint
from queue_metadata import portal_queue_id
from test_headless_owner import FakeReceiver
from test_ring1_queue_actions import _run_client, _seed, room as _room

# Register the shared fixture under its original pytest name without import shadowing.
room = _room

VIDEO = "abcdefghijk"
OTHER = "ABCDEFGHIJK"
ITEM = "sc-youtube:" + VIDEO
URL = "https://www.youtube.com/watch?v=" + VIDEO


def status(state="PLAYING", video=VIDEO, receiver="receiver-1", media=1, **extra):
    return {"app_id": yt.APP, "content_id": video, "player_state": state,
            "receiver_session_id": receiver, "media_session_id": media,
            "current_time": 4.0, "duration": 25.0, **extra}


@pytest.mark.parametrize("value", ["https://youtu.be/abcdefghijk", "sc-youtube:../secret",
                                    "sc-youtube:abcdefghijk?x=1", "sc-youtube:short", None])
def test_only_canonical_internal_video_tokens_are_recognised(value):
    assert yt.video_id(value) is None
    assert yt.video_id(ITEM) == VIDEO and yt.watch_url(VIDEO) == URL


def test_native_launch_rejects_stale_wrong_or_app_only_evidence():
    now, sent = [0.0], []
    rows = iter([status(), status(), status(video=OTHER), status(app_id="CC1AD845"),
                 {"app_id": yt.APP, "player_state": "PLAYING"}, status(media=2)])
    def wait(seconds):
        now[0] += seconds
        return False
    info = yt.launch("tv", VIDEO, lambda: next(rows), threading.Event(),
                     send=lambda cast, video: sent.append((cast, video)),
                     clock=lambda: now[0], wait=wait)
    assert sent == [("tv", VIDEO)]
    assert yt.session(info) == (VIDEO, "receiver-1", "2")
    assert now[0] == 1.0


def test_native_launch_timeout_and_cancellation_never_claim_playback():
    now, sent = [0.0], []
    event = threading.Event()
    def wait(seconds):
        now[0] += seconds
        return False
    def send(cast, video):
        sent.append((cast, video))
    assert yt.launch("tv", VIDEO, lambda: status(video=OTHER), event,
                     send=send, clock=lambda: now[0], wait=wait) is None
    assert now[0] == yt.CONFIRM_SECONDS and sent == [("tv", VIDEO)]
    event.set()
    assert yt.launch("tv", VIDEO, lambda: pytest.fail("cancelled status read"), event,
                     send=send, clock=lambda: now[0], wait=wait) is None
    assert sent == [("tv", VIDEO)]


def test_native_watch_does_not_advance_on_an_ad_or_unrelated_finish():
    events = []
    watch = rw.ReceiverWatch(events.append)
    watch.feed(status(video=OTHER))
    watch.arm(ITEM, generation=7)
    watch.note_length(ITEM, 25.0)  # a short clip of unknown length could be an advert
    watch.feed(status(video=OTHER))
    watch.feed(status("IDLE", video=OTHER, idle_reason="FINISHED"))
    assert not events
    watch.feed(status(media=2))
    watch.feed({"app_id": yt.APP, "player_state": "BUFFERING"})
    assert not events
    event = watch.feed(status("IDLE", media=2, idle_reason="FINISHED"))
    assert (event.kind, event.item, event.generation) == (rw.FINISHED, ITEM, 7)
    assert watch.feed(status("IDLE", media=2, idle_reason="FINISHED")) is None
    assert events == [event]


@pytest.mark.parametrize("ending", [status("IDLE", media=99, idle_reason="FINISHED"),
                                     status("PLAYING", video=OTHER),
                                     {"app_id": yt.APP, "player_state": "IDLE", "idle_reason": "FINISHED"},
                                     {"app_id": "CC1AD845", "player_state": "UNKNOWN"}])
def test_native_watch_lost_session_cannot_advance(ending):
    events = []
    watch = rw.ReceiverWatch(events.append)
    watch.arm(ITEM)
    watch.feed(status())
    event = watch.feed(ending)
    assert event.kind == rw.LOST and events == [event]


class NativeReceiver(FakeReceiver):
    NATIVE_YOUTUBE = True


class Status:
    def __init__(self, callback):
        self.watch = rw.ReceiverWatch(callback)

    def arm(self, item, *, generation=None):
        self.watch.arm(item, generation=generation)

    def disarm(self):
        self.watch.disarm()


def test_exact_native_finish_advances_to_following_local_media():
    receiver, statuses = NativeReceiver(), []
    owner = headless_owner.HeadlessOwner(port=receiver, settings=lambda: {"autonext": True},
        status=lambda cb: statuses.append(Status(cb)) or statuses[-1])
    for item in (ITEM, "local.mkv"):
        assert owner.handle("queue.add", {"media": item})["accepted"]
    assert owner.handle("play", {"media": ITEM})["accepted"]
    watch = statuses[0].watch
    watch.note_length(ITEM, 25.0)  # as the room status does
    watch.feed(status(video=OTHER))
    watch.feed(status("IDLE", video=OTHER, idle_reason="FINISHED"))
    assert owner.snapshot()["playback"]["item"] == ITEM
    watch.feed(status())
    watch.feed(status("IDLE", idle_reason="FINISHED"))
    assert owner.snapshot()["playback"]["item"] == "local.mkv"
    assert receiver.calls == [("load", ITEM), ("load", "local.mkv")]


def test_unsupported_receiver_never_probes_youtube_as_file():
    receiver = FakeReceiver()
    owner = headless_owner.HeadlessOwner(port=receiver)
    reply = owner.handle("play", {"media": ITEM})
    assert not reply["accepted"] and receiver.calls == []
    assert owner.snapshot()["playback"]["owner"] is None


def test_cast_port_native_load_bypasses_encoder_and_fences_transport(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    current, sent = [status()], []
    port._device = "tv"
    monkeypatch.setattr(port, "_connect", lambda: "tv")
    monkeypatch.setattr(port, "_own_backend", lambda _: lambda *a, **k: current[0])
    monkeypatch.setattr(yt, "launch", lambda cast, video, read, cancel: read())
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe",
                        lambda *a, **k: pytest.fail("native video was treated as a file"))
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda device, *args, **kw: (sent.append((device, *args)) or True, ""))
    assert port.load(ITEM)
    assert port.duration_for(ITEM) == 25.0
    assert port.pause() and port.resume() and port.seek(5.0)
    current[0] = status(video=OTHER)
    assert not port.stop()
    assert sent == [("tv", "pause"), ("tv", "play"), ("tv", "seek", "5.0")]
    current[0] = status()
    assert port.stop() and sent[-1] == ("tv", "stop")
    assert port.duration_for(ITEM) == 0.0


@pytest.mark.parametrize("cfg, closing, authorised, native, expected", [
    ({"portal_link_youtube": True}, False, True, True, True),
    ({}, False, True, True, False),
    ({"portal_link_youtube": False}, False, True, True, False),
    ({"portal_link_youtube": 1}, False, True, True, False),
    ({"portal_link_youtube": "true"}, False, True, True, False),
    ({"portal_link_youtube": None}, False, True, True, False),
    ({"portal_link_youtube": True}, True, True, True, False),
    ({"portal_link_youtube": True}, False, False, True, False),
    ({"portal_link_youtube": True}, False, True, False, False),
    ({"portal_link_youtube": True}, False, True, 1, False),
])
def test_native_youtube_admission_requires_explicit_boolean_and_live_authority(
        cfg, closing, authorised, native, expected):
    host = SimpleNamespace(cfg=cfg, _closing=closing, queue_delivery_authorised=authorised,
                           owner=SimpleNamespace(bound_port=lambda: SimpleNamespace(NATIVE_YOUTUBE=native)))
    assert HeadlessYouTubeMixin.youtube_queue_enabled(host) is expected


def test_native_queue_real_owner_placement_dedup_and_checkpoint(tmp_path, monkeypatch):
    receiver = NativeReceiver()
    owner = headless_owner.HeadlessOwner(port=receiver)
    host = headless_portal.HeadlessPortalHost(owner, cfg={"portal_link_youtube": True}, save=lambda _: None)
    monkeypatch.setattr(host, "_publish_portal_status", lambda: None)
    host._portal = SimpleNamespace(server=SimpleNamespace(session_key_active=lambda key: key == "guest"))
    local = tmp_path / "playing.mkv"
    local.write_bytes(b"fixture")
    following = tmp_path / "following.mkv"
    following.write_bytes(b"fixture")
    for path in (local, following):
        assert owner.handle("queue.add", {"media": str(path)})["accepted"]
    assert owner.handle("play", {"media": str(local)})["accepted"]
    checkpoint = tmp_path / "private" / "queue.json"
    def save(item):
        room_checkpoint.write_checkpoint(checkpoint, host.queue,
            display_names=host._portal_queue_display_names)
        return item in host.queue
    host.on_queue_delivery = save
    payload = {"url": URL, "title": "Fixture video", "_portal_auth_key": "guest"}
    assert "Queued next" in host._portal_handle("queue_youtube", payload)
    assert host.queue == [str(local), ITEM, str(following)]
    assert "Queued next" in host._portal_handle("queue_youtube", payload)
    assert host.queue.count(ITEM) == 1
    assert owner.snapshot()["playback"]["item"] == str(local)
    restored = room_checkpoint.load_checkpoint(checkpoint)
    assert restored.items == tuple(host.queue) and dict(restored.display_names)[ITEM] == "Fixture video"
    row = next(r for r in host._portal_queue_status() if r["id"] == portal_queue_id(ITEM))
    assert row["source_kind"] == "youtube" and row["title"] == "Fixture video"
    assert VIDEO not in json.dumps(row)
    assert host._portal_handle("youtube_watch", {"id": row["id"], "_portal_auth_key": "guest"}) == URL
    with pytest.raises(portal.PortalRequestError) as denied:
        host._portal_handle("queue_youtube", {**payload, "_portal_auth_key": "revoked"})
    assert denied.value.status == 401
    host.cfg["portal_link_youtube"] = False
    with pytest.raises(portal.PortalRequestError) as disabled:
        host._portal_handle("queue_youtube", payload)
    assert disabled.value.status == 409


def test_native_http_admission_without_download_worker():
    calls, responses = [], []
    handler = SimpleNamespace(
        server=SimpleNamespace(youtube_queue_enabled=lambda: True, link_jobs=None,
                               _session_key=lambda _: "guest",
                               dispatch=lambda action, payload: calls.append((action, payload)) or "Queued"),
        _cookie_token=lambda: "cookie",
        _send=lambda status, body: responses.append((status, body)),
        _error=lambda status, message: responses.append((status, message)),
    )
    portal._Handler._queue_native_youtube(handler, {"url": URL, "request_id": "fixture"})
    assert calls == [("queue_youtube", {"url": URL, "title": None, "_portal_auth_key": "guest"})]
    assert responses == [(200, {"ok": True, "message": "Queued"})]
    handler.server.youtube_queue_enabled = lambda: False
    portal._Handler._queue_native_youtube(handler, {"url": URL, "request_id": "fixture"})
    assert len(calls) == 1 and responses[-1][0] == 409


def test_failed_youtube_row_offers_native_queue_without_reextracting(room):
    jobs, _, _ = room
    _seed(jobs, URL, "failed", "owner")
    row = jobs.snapshot("guest")[0]
    result = _run_client(r"""
(async()=>{
  renderLinkJobs({link_jobs:CASES,youtube_playback_available:true});
  paintIncoming();
  const native=queue.children[0].children[1].children[4];
  await native.click();
  console.log(JSON.stringify({visible:!native.hidden,caption:native.textContent,posts}));
})().catch(error=>{console.error(error);process.exitCode=1});
""", [row])
    assert result == {"visible": True, "caption": "Queue for TV",
                      "posts": [["/api/link-jobs/playback", {"id": row["id"],
                                                           "request_id": "native-" + row["id"]}]]}


def test_queue_watch_url_reveal_requires_exact_authenticated_queue_identity():
    responses, calls = [], []
    identity = portal_queue_id(ITEM)
    path = "/api/link-jobs/watch"
    handler = SimpleNamespace(
        path=path + "?queue_id=" + identity + "&format=url",
        server=SimpleNamespace(_session_key=lambda _: "guest",
                               dispatch=lambda action, payload: calls.append((action, payload)) or URL),
        _cookie_token=lambda: "cookie",
        _authorized=lambda p, m: (p, m) == (path, "GET"),
        _throttle=lambda _: False,
        _send=lambda status, payload, **kw: responses.append((status, payload, kw)),
        _error=lambda status, message: responses.append((status, message)),
        _exception_error=lambda exc: responses.append((exc.status, exc.message)),
    )
    portal._Handler._watch_link(handler, path)
    assert responses == [(200, {"url": URL}, {})]
    assert calls == [("youtube_watch", {"id": identity, "_portal_auth_key": "guest"})]
    handler.path = path + "?queue_id=" + identity
    portal._Handler._watch_link(handler, path)
    assert responses[-1] == (303, b"", {"extra_headers": {"Location": URL}})
    for query in ("id=" + "a"*24 + "&format=url",
                  "queue_id=" + identity + "&format=url&format=url",
                  "queue_id=" + identity + "&format=invalid",
                  "queue_id=invalid&format=url",
                  "queue_id=" + identity + "&format=url&extra=1"):
        handler.path = path + "?" + query
        portal._Handler._watch_link(handler, path)
        assert responses[-1][0] == 400
    assert len(calls) == 2
    handler.path = path + "?queue_id=" + identity + "&format=url"
    handler._authorized = lambda *_: False
    before = list(responses)
    portal._Handler._watch_link(handler, path)
    assert responses == before and len(calls) == 2
    handler._authorized = lambda *_: True
    handler._throttle = lambda _: True
    portal._Handler._watch_link(handler, path)
    assert responses == before and len(calls) == 2
    handler._throttle = lambda _: False
    def removed(*_):
        raise portal.PortalRequestError(404, "Removed")
    handler.server.dispatch = removed
    portal._Handler._watch_link(handler, path)
    assert responses[-1][0] == 404
    handler.server.dispatch = lambda *_: "https://untrusted.example/private"
    portal._Handler._watch_link(handler, path)
    assert responses[-1][0] >= 400


CAPTIONS = "/api/action"


@pytest.mark.parametrize("preferred,code", [([], "en"), (["fre"], "fr"), (["pt-BR"], "pt"), (["klingon"], "en")])
def test_caption_language_is_the_rooms_first_preference_or_english(preferred, code):
    assert captions.caption_language(preferred) == code


def test_captions_request_reports_failure_and_never_reaches_a_real_tv_in_tests():
    sent = []
    assert captions.set_captions("tv", VIDEO, "en", send=lambda *args: sent.append(args)) == captions.CAPTIONS_SENT
    assert sent == [("tv", VIDEO, "en")]
    def refuse(*args):
        raise OSError("lounge refused")
    assert captions.set_captions("tv", VIDEO, "en", send=refuse) == captions.CAPTIONS_FAILED
    assert captions.set_captions("tv", VIDEO, "en") == captions.CAPTIONS_FAILED  # no injected sender in a test


def test_a_captions_request_still_running_is_unconfirmed_and_blocks_a_second_one():
    release, finished, sent = threading.Event(), threading.Event(), []

    def slow(*args):
        release.wait(5)
        finished.set()

    try:
        assert captions.set_captions("tv", VIDEO, "en", send=slow, timeout=0.01) == captions.CAPTIONS_UNCONFIRMED
        # Another video is refused; the same video's press waits its turn instead of being dropped.
        assert captions.set_captions("tv", OTHER, "", send=lambda *args: sent.append(args)) == captions.CAPTIONS_BUSY
        assert captions.set_captions("tv", VIDEO, "", send=lambda *args: sent.append(args)) == captions.CAPTIONS_UNCONFIRMED
        assert not sent
    finally:
        release.set()
    assert finished.wait(5)
    assert captions._captions_in_flight.acquire(timeout=5)
    captions._captions_in_flight.release()
    assert sent == [("tv", VIDEO, "")]


def test_no_screen_id_is_a_failure_and_posts_nothing():
    class Cast:
        def register_handler(self, handler):
            handler.start_session_if_none = lambda: None  # PyChromecast's silent 10 s timeout

        def unregister_handler(self, handler):
            pass

    # The first pychromecast import can outlast the default wait on a loaded host.
    assert captions.set_captions(Cast(), VIDEO, "en", send=captions._send_captions,
                           timeout=30) == captions.CAPTIONS_FAILED


def test_caption_command_wire_format_leaves_the_playing_queue_alone():
    from casttube import YouTubeSession  # PyChromecast 13 has no session class of its own
    posts = []

    class Session(YouTubeSession):
        def _start_session(self):
            self._lounge_token, self._sid, self._gsession_id = "token", "sid", "gsid"

        def _do_post(self, url, data=None, params=None, headers=None, session_request=False):
            posts.append((data, params))

    class Cast:
        handlers = set()

        def register_handler(self, handler):
            self.handlers.add(handler)
            handler._screen_id = "screen"
            handler.start_session_if_none = lambda: setattr(handler, "_session", Session("screen"))

        def unregister_handler(self, handler):
            self.handlers.discard(handler)

    cast = Cast()
    captions._send_captions(cast, VIDEO, "en")
    (data, params), = posts
    assert data == {"req0__sc": "setSubtitlesTrack", "req0_videoId": VIDEO,
                    "req0_languageCode": "en", "count": 1}
    assert params["SID"] == "sid" and params["gsessionid"] == "gsid"
    assert not cast.handlers


def test_receiver_toggles_captions_only_on_its_own_playing_video(monkeypatch):
    # Name kept for test retention; captions are now set explicitly (#9530).
    requests, live, outcome = [], [status()], [captions.CAPTIONS_SENT]
    def fake(cast, video, language, on_sent):
        requests.append((video, language))
        if outcome[0] == captions.CAPTIONS_SENT:
            on_sent()
        return outcome[0]

    monkeypatch.setattr(captions, "set_captions", fake)
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    port._own_backend = lambda name: lambda *args, **kw: live[0]
    assert port.youtube_captions() is None and port.set_youtube_captions(True) is None
    port._youtube_session = yt.session(status())
    # "Off" first is sent as off: the TV may already be showing captions.
    assert port.set_youtube_captions(False) == captions.CAPTIONS_SENT
    assert port.set_youtube_captions(True) == captions.CAPTIONS_SENT and port.youtube_captions() is True
    outcome[0] = captions.CAPTIONS_UNCONFIRMED
    assert port.set_youtube_captions(False) == captions.CAPTIONS_UNCONFIRMED
    assert port.youtube_captions() is True  # nothing confirmed, nothing recorded
    assert requests == [(VIDEO, ""), (VIDEO, "en"), (VIDEO, "")]
    live[0] = status(video=OTHER)
    assert port.set_youtube_captions(True) is None and len(requests) == 3


def test_the_room_page_can_switch_youtube_captions_on_and_off(monkeypatch):
    receiver = NativeReceiver()
    receiver.shown, asked, outcome = None, [], ["sent"]
    receiver.youtube_captions = lambda: receiver.shown
    receiver.set_youtube_captions = lambda on: asked.append(on) or outcome[0]
    owner = headless_owner.HeadlessOwner(port=receiver)
    host = headless_portal.HeadlessPortalHost(owner, cfg={}, save=lambda _: None)
    monkeypatch.setattr(host, "_publish_portal_status", lambda: None)
    assert owner.handle("play", {"media": ITEM})["accepted"]
    assert host.status()["can_set_captions"] is False

    def press(**value):
        return host._portal_handle("subtitle_toggle", {"action": "subtitle_toggle", **value})

    with pytest.raises(PortalRequestError) as refused:
        press(value=True)
    assert refused.value.status == 409
    receiver.shown = False
    assert host.status()["can_set_captions"] is True
    with pytest.raises(PortalRequestError, match="Captions on or Captions off"):
        press()
    assert "captions on" in press(value=True) and "captions off" in press(value=False)
    assert asked == [True, False]
    outcome[0] = "unconfirmed"
    assert "not confirmed" in press(value=True)
    outcome[0] = "busy"
    with pytest.raises(PortalRequestError, match="still being sent"):
        press(value=False)
    outcome[0] = "failed"
    with pytest.raises(PortalRequestError, match="did not accept"):
        press(value=False)
    parsed = portal_commands.parse_envelope({"action": "subtitle_toggle", "payload": {"value": False},
                                             "client_id": "c", "command_id": "d",
                                             "expected_session_id": "a" * 32, "expected_revision": 0})
    assert parsed.payload == {"value": False}
    with pytest.raises(portal_commands.CommandError):
        portal_commands.parse_envelope({"action": "subtitle_toggle", "payload": {"value": "on"},
                                        "client_id": "c", "command_id": "e",
                                        "expected_session_id": "a" * 32, "expected_revision": 0})


def test_captions_refused_runtime_sends_nothing_and_frees_the_slot(monkeypatch):
    import task_runtime

    monkeypatch.setattr(task_runtime.shared(), "spawn_daemon", lambda *a, **k: None)
    sent = []
    assert captions.set_captions("tv", VIDEO, "en", send=lambda *args: sent.append(args)) == captions.CAPTIONS_FAILED
    assert not sent
    assert captions._captions_in_flight.acquire(blocking=False)
    captions._captions_in_flight.release()


def test_caption_track_choice_and_missing_captions(monkeypatch):
    monkeypatch.setattr(captions, "_tracks", {})
    assert captions.choose_captions(VIDEO, ["en"]) is None
    captions.remember_captions(VIDEO, {"subtitles": {}})
    assert captions.choose_captions(VIDEO, ["en"]) is None  # half a record is not "none"
    captions.remember_captions(VIDEO, {"language": "ja", "subtitles": {"ja": [], "de-DE": [], "live_chat": []},
                                 "automatic_captions": {"ja-orig": [], "fr": [], "de": []}})
    assert captions.choose_captions(VIDEO, ["de"]) == "de-DE"  # creator beats automatic
    assert captions.choose_captions(VIDEO, ["pt", "de"]) == "de-DE"
    assert captions.choose_captions(VIDEO, ["pt"]) == "ja"  # original
    assert captions.choose_captions(VIDEO, ["fre"]) != "fr"  # a translation of the Japanese original

    requests = []
    monkeypatch.setattr(captions, "set_captions", lambda cast, video, language, on_sent: requests.append(language)
                        or on_sent() or captions.CAPTIONS_SENT)
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    port._own_backend = lambda name: lambda *args, **kw: status()
    port._youtube_session = yt.session(status())
    monkeypatch.setattr(captions, "_tracks", {})
    for empty in ({}, {"live_chat": []}):  # unknown, never "no captions": On is still sent
        captions.remember_captions(VIDEO, {"subtitles": empty, "automatic_captions": {}})
        assert not captions.known(VIDEO)
        assert port.set_youtube_captions(True) == captions.CAPTIONS_SENT
    assert requests == ["en", "en"] and port.youtube_captions() is True
    assert port.set_youtube_captions(False) == captions.CAPTIONS_SENT and requests[-1] == ""
    assert port.youtube_captions() is False


def test_named_creator_track_beats_translation_and_is_sent_without_its_id(monkeypatch):
    monkeypatch.setattr(captions, "_tracks", {})
    captions.remember_captions(VIDEO, {"language": "en", "subtitles": {"en-eEY6OEpapPo": []},
                                       "automatic_captions": {"en-orig": [], "de": []}})
    assert captions.choose_captions(VIDEO, ["de"]) == "en"
    captions.remember_captions(VIDEO, {"subtitles": {}, "automatic_captions": {"de": [], "fr": []}})
    assert captions.choose_captions(VIDEO, ["de"]) is None  # original unknown: could all be translated


def test_off_pressed_while_on_is_in_flight_is_sent_after_it():
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    sent, taken = [], []

    def send(cast, video, language):
        sent.append(language)
        if language == "en":
            started.set()
            assert release.wait(10)

    assert captions.set_captions("tv", VIDEO, "en", send=send, timeout=0.01,
                                 on_sent=lambda: taken.append(True)) == captions.CAPTIONS_UNCONFIRMED
    assert started.wait(5)
    assert captions.set_captions("tv", OTHER, "", send=send) == captions.CAPTIONS_BUSY
    for language in ("de", ""):  # newest only
        assert captions.set_captions("tv", VIDEO, language, send=send,
                                     on_sent=lambda: (taken.append(False), finished.set())
                                     ) == captions.CAPTIONS_UNCONFIRMED
    release.set()
    assert finished.wait(5)
    assert sent == ["en", ""] and taken == [True, False]
    assert captions._captions_in_flight.acquire(timeout=5)
    captions._captions_in_flight.release()


def test_exact_lookup_keeps_caption_tags_from_a_large_record(monkeypatch):
    import link_acquisition as acquisition

    record = json.dumps({"id": VIDEO, "title": "Big", "duration": 9, "language": "en", "subtitles": {},
                         "automatic_captions": {"en": [{"url": "x" * acquisition.SEARCH_OUTPUT_LIMIT}]}})

    def launch(command, **kwargs):
        kwargs["stdout"].write(record.encode())
        kwargs["stdout"].flush()
        return SimpleNamespace(poll=lambda: 0, returncode=0)

    monkeypatch.setattr(captions, "_tracks", {})
    monkeypatch.setattr(acquisition.subprocess, "Popen", launch)
    rows = acquisition._youtube_search_command("launch", "yt-dlp", VIDEO, lambda: False, exact_video=True)
    assert rows[0]["duration"] == 9
    assert captions.choose_captions(VIDEO, []) == "en"
