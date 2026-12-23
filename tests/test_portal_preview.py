"""Behavioural preview publication and HTTP boundary tests; no GTK or FFmpeg."""
from pathlib import Path
from types import SimpleNamespace

from portal_preview import PreviewBridge, eligible_source, publish_room_source, route
from web_scrub_preview import Source

JPEG = b"\xff\xd8fixture\xff\xd9"


def owner():
    path = Path.cwd() / "fixture.mkv"
    media = SimpleNamespace(path=path, has_video=True, video_stream_index=1,
                            browser_source=None)
    session = SimpleNamespace(state=SimpleNamespace(file=str(path)))
    window = SimpleNamespace(external=False, media=media, session=session)
    state = {"active": True, "can_seek": True, "state": "PLAYING",
             "session_id": "a", "duration": 1800.0}
    return window, state


def test_only_complete_owned_probed_video_is_eligible():
    w, state = owner()
    assert eligible_source(w, state, is_arriving=lambda _: False) == Source(
        "a", w.media.path, 1800.0, 1)
    assert eligible_source(w, state, is_arriving=lambda _: True) is None
    w.external = True
    assert eligible_source(w, state, is_arriving=lambda _: False) is None
    w.external = False
    w.media.browser_source = object()
    assert eligible_source(w, state, is_arriving=lambda _: False) is None
    w.media.browser_source = None
    w.session.state.file = str(w.media.path.with_name("different.mkv"))
    assert eligible_source(w, state, is_arriving=lambda _: False) is None


def test_publication_is_lazy_and_retires_token_on_external_playback():
    w, state = owner()
    jobs = []
    server = SimpleNamespace()
    def submit(work, **_kwargs):
        jobs.append(work)
        return True
    publish_room_source(server, w, state, submit=submit, is_arriving=lambda _: False)
    token = state["preview_id"]
    assert state["can_preview"] and len(token) == 32 and not jobs
    assert str(w.media.path) not in str(state)
    publish_room_source(server, w, state, submit=submit, is_arriving=lambda _: False)
    assert state["preview_id"] == token
    w.external = True
    publish_room_source(server, w, state, submit=submit, is_arriving=lambda _: False)
    assert not state["can_preview"] and state["preview_id"] is None
    assert not server.preview_bridge.current(token)
    assert server.preview_bridge.request(token, 12) is None and not jobs


def test_preview_bridge_fences_generation_and_honours_congestion():
    w, state = owner()
    source = eligible_source(w, state, is_arriving=lambda _: False)
    jobs = []
    bridge = PreviewBridge(jobs.append, decoder=lambda *_: JPEG)
    token = bridge.publish(source, allow_decode=False)
    assert bridge.request(token, 12) is None and not jobs
    assert bridge.publish(source, allow_decode=True) == token
    assert bridge.request(token, 12) is None and len(jobs) == 1
    new = bridge.publish(Source("b", source.path, source.duration, 1), allow_decode=True)
    jobs.pop()()
    assert new != token and not bridge.current(token)
    assert bridge.request(new, 12) is None
    jobs.pop()()
    assert bridge.request(new, 12).jpeg == JPEG


class Handler:
    def __init__(self, bridge, body, *, authorized=True):
        self.server = SimpleNamespace(preview_bridge=bridge)
        self.body = body
        self.authorized = authorized
        self.responses = []
        self.auth = []
        self.reads = 0

    def _client_compatible(self):
        return True

    def _authorized(self, path, method, *, csrf=False):
        self.auth.append((path, method, csrf))
        return self.authorized

    def _throttle(self, kind):
        assert kind == "read"
        return False

    def _body(self):
        self.reads += 1
        return self.body

    def _error(self, status, message):
        self.responses.append((status, message, {}))

    def _send(self, status, body, **kwargs):
        self.responses.append((status, body, kwargs))


def test_preview_route_requires_authorisation_and_rejects_client_paths():
    w, state = owner()
    jobs = []
    bridge = PreviewBridge(jobs.append, decoder=lambda *_: JPEG)
    token = bridge.publish(eligible_source(w, state, is_arriving=lambda _: False),
                           allow_decode=True)
    body = {"preview_id": token, "position": 12.0}
    blocked = Handler(bridge, body, authorized=False)
    assert route(blocked, "POST", "/api/preview")
    assert blocked.auth == [("/api/preview", "POST", True)] and blocked.reads == 0
    invalid = Handler(bridge, {**body, "path": "/secret"})
    route(invalid, "POST", "/api/preview")
    assert invalid.responses[0][0] == 400 and not jobs
    allowed = Handler(bridge, body)
    route(allowed, "POST", "/api/preview")
    assert allowed.responses[0][0] == 202
    jobs.pop()()
    route(allowed, "POST", "/api/preview")
    status, data, headers = allowed.responses[-1]
    assert status == 200 and data == JPEG
    assert headers["content_type"] == "image/jpeg"
    assert float(headers["extra_headers"]["X-Preview-Position"]) == 12
    bridge.publish(None, allow_decode=False)
    route(allowed, "POST", "/api/preview")
    assert allowed.responses[-1][0] == 409


def _routed(body, *, decode=True):
    w, state = owner()
    jobs = []
    bridge = PreviewBridge(jobs.append, decoder=lambda *_: JPEG)
    token = bridge.publish(eligible_source(w, state, is_arriving=lambda _: False),
                           allow_decode=decode)
    handler = Handler(bridge, {"preview_id": token, **body})
    route(handler, "POST", "/api/preview")
    return handler.responses[-1][0], jobs


def test_non_finite_or_out_of_range_times_are_rejected_without_decoding():
    for bad in (float("nan"), float("inf"), float("-inf"), -1, 86401, True, "5",
                None, 1801.0, 1e300):
        status, jobs = _routed({"position": bad})
        assert status == 400 and not jobs, bad
    for good in (0, 1800.0):
        status, _ = _routed({"position": good})
        assert status in (200, 202)

