"""The headless cast helper must ride out a reconnect, not fail the LOAD (#7584, #7480)."""
import pytest

import cast_connect_retry as helper


class Down(Exception):
    pass


def fake_pychromecast(build):
    """The parts of PyChromecast the helper's connection uses (14 layout)."""
    from types import SimpleNamespace

    return SimpleNamespace(get_chromecast_from_cast_info=build, models=SimpleNamespace(
        HostServiceInfo=lambda *a: a, CastInfo=lambda *a: a))


def app_ready():
    """A cast whose default media receiver is already running (#9746)."""
    from types import SimpleNamespace

    import headless_cast_helper as h

    return {"status": SimpleNamespace(app_id=h.DEFAULT_APP),
            "socket_client": SimpleNamespace(app_namespaces=[h.MEDIA_NAMESPACE])}


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _flaky(failures):
    state = {"calls": 0}

    def call():
        state["calls"] += 1
        if state["calls"] <= failures:
            raise Down("Chromecast is connecting...")
        return "ok"
    return call, state


def test_retries_until_the_receiver_finishes_connecting():
    clock, (call, state) = Clock(), _flaky(2)
    assert helper.retry_while_connecting(call, not_connected=Down, clock=clock,
                                         sleep=clock.sleep) == "ok"
    assert state["calls"] == 3


def test_gives_up_at_the_deadline_with_the_original_error():
    clock, (call, _state) = Clock(), _flaky(10 ** 6)
    with pytest.raises(Down):
        helper.retry_while_connecting(call, not_connected=Down, deadline_s=1.0,
                                      clock=clock, sleep=clock.sleep)
    assert len(clock.sleeps) * helper.CONNECT_POLL_S <= 1.0 + helper.CONNECT_POLL_S


def test_other_errors_are_not_retried():
    clock = Clock()

    def boom():
        raise ValueError("bad media")
    with pytest.raises(ValueError):
        helper.retry_while_connecting(boom, not_connected=Down, clock=clock, sleep=clock.sleep)
    assert clock.sleeps == []


def test_deadline_stays_under_the_streamer_confirmation():
    assert helper.CONNECT_DEADLINE_S < 30.0


# The conditional path must use raw pinned transport messages, not controllers
# which can implicitly launch the default receiver app.
def recovery_fixture(callback_version=14):
    from types import SimpleNamespace
    import headless_cast_helper as h

    guard = {"receiver_session_id": "app-session", "media_session_id": 7,
             "content_id": "http://host/movie-old.m3u8"}
    new_url = "http://host/movie-new.m3u8"
    app = SimpleNamespace(app_id=h.DEFAULT_APP, session_id="app-session",
                          is_stand_by=False, is_active_input=True)
    media = SimpleNamespace(media_session_id=7, content_id=guard["content_id"],
                            player_state="IDLE", idle_reason="ERROR")
    receiver = {"type": "RECEIVER_STATUS", "status": {
        "isStandBy": False, "isActiveInput": True, "applications": [{
            "appId": h.DEFAULT_APP, "sessionId": "app-session", "transportId": "transport-old"}]}}
    failed = {"type": "MEDIA_STATUS", "status": [{"mediaSessionId": 7,
              "playerState": "IDLE", "idleReason": "ERROR",
              "media": {"contentId": guard["content_id"]}}]}
    accepted = {"type": "MEDIA_STATUS", "status": [{"mediaSessionId": 8,
                "playerState": "BUFFERING", "media": {"contentId": new_url}}]}
    responses, calls = [receiver, failed, accepted], []
    socket = SimpleNamespace(destination_id="transport-old", session_id="app-session",
                             app_namespaces=[h.MEDIA_NAMESPACE])

    def send(destination, namespace, payload, *, callback_function):
        calls.append((destination, namespace, payload))
        reply = responses.pop(0)
        if callback_version == 13:
            callback_function(reply)
        else:
            callback_function(True, reply)

    socket.send_message = send
    cast = SimpleNamespace(socket_client=socket, status=app,
                           media_controller=SimpleNamespace(status=media))
    return SimpleNamespace(cast=cast, guard=guard, url=new_url, calls=calls,
                           responses=responses, send=send)


@pytest.mark.parametrize("version", [13, 14])
def test_conditional_recovery_sends_one_load_to_existing_transport(version):
    import headless_cast_helper as h

    r = recovery_fixture(version)
    h.conditional_load(r.cast, r.guard, r.url, "Film", "BUFFERED")
    assert [(destination, message["type"]) for destination, _, message in r.calls] == [
        ("receiver-0", "GET_STATUS"), ("transport-old", "GET_STATUS"), ("transport-old", "LOAD")]
    assert r.calls[-1][2]["sessionId"] == r.guard["receiver_session_id"]
    assert r.calls[-1][2]["media"]["contentId"] == r.url


@pytest.mark.parametrize("change", ["standby", "input", "app", "session", "media", "content",
                                   "cancelled", "playing", "unknown", "retarget"])
def test_conditional_recovery_refuses_changed_or_uncertain_ownership(change):
    import headless_cast_helper as h

    r = recovery_fixture()
    state = r.responses[0]["status"]
    app = state["applications"][0]
    media = r.responses[1]["status"][0]
    if change == "standby":
        state["isStandBy"] = True
    elif change == "input":
        state.pop("isActiveInput")
    elif change == "app":
        app["appId"] = "OTHER"
    elif change == "session":
        app["sessionId"] = "replacement"
    elif change == "media":
        media["mediaSessionId"] = 8
    elif change == "content":
        media["media"]["contentId"] = "other"
    elif change == "cancelled":
        media["idleReason"] = "CANCELLED"
    elif change == "playing":
        media["playerState"] = "PLAYING"
    elif change == "unknown":
        r.responses[1]["status"] = []
    else:
        r.cast.socket_client.destination_id = "replacement"
    with pytest.raises(RuntimeError):
        h.conditional_load(r.cast, r.guard, r.url, "Film", "BUFFERED")
    assert all(payload["type"] != "LOAD" for _, _, payload in r.calls)


def test_conditional_recovery_never_retries_an_uncertain_load():
    import headless_cast_helper as h

    r = recovery_fixture()
    r.responses[-1] = {"type": "LOAD_FAILED"}
    with pytest.raises(RuntimeError):
        h.conditional_load(r.cast, r.guard, r.url, "Film", "BUFFERED")
    assert [p["type"] for _, _, p in r.calls].count("LOAD") == 1


def test_conditional_recovery_rechecks_latest_media_after_status_response():
    import headless_cast_helper as h

    r = recovery_fixture()

    def change(destination, namespace, payload, *, callback_function):
        r.send(destination, namespace, payload, callback_function=callback_function)
        if destination == "transport-old":
            r.cast.media_controller.status.content_id = "replacement"

    r.cast.socket_client.send_message = change
    with pytest.raises(RuntimeError):
        h.conditional_load(r.cast, r.guard, r.url, "Film", "BUFFERED")
    assert [p["type"] for _, _, p in r.calls] == ["GET_STATUS", "GET_STATUS"]


def test_conditional_recovery_refuses_invalid_identity_before_io():
    import headless_cast_helper as h

    r = recovery_fixture()
    r.guard["media_session_id"] = True
    with pytest.raises(ValueError):
        h.conditional_load(r.cast, r.guard, r.url, "Film", "BUFFERED")
    assert not r.calls


def test_conditional_recovery_does_not_send_after_status_budget_expires(monkeypatch):
    import headless_cast_helper as h

    r = recovery_fixture()
    now = [100.0]
    monkeypatch.setattr(h.time, "monotonic", lambda: now[0])

    def expire(destination, namespace, payload, *, callback_function):
        r.send(destination, namespace, payload, callback_function=callback_function)
        now[0] += h.RECOVERY_TIMEOUT

    r.cast.socket_client.send_message = expire
    with pytest.raises(RuntimeError):
        h.conditional_load(r.cast, r.guard, r.url, "Film", "BUFFERED")
    assert [p["type"] for _, _, p in r.calls] == ["GET_STATUS"]


def test_recovery_command_is_pinned_immutable_and_single_use():
    import json
    import headless_cast_helper as h

    guard = recovery_fixture().guard
    expected = dict(guard)
    build = h.recovery_command("127.0.0.1:8009", "TV", guard)
    guard["receiver_session_id"] = "changed"
    args = ["-d", "TV", "cast", "http://host/new.m3u8"]
    with pytest.raises(RuntimeError):
        build(["-d", "Other TV", *args[2:]])
    command = build(args)
    assert command[2:4] == ["127.0.0.1:8009", "--sc-recovery-guard"]
    assert json.loads(command[4]) == expected
    assert command[5:] == args
    with pytest.raises(RuntimeError):
        build(args)


def test_session_dispatch_never_downgrades_refused_recovery(monkeypatch):
    import streamer
    import headless_cast_helper as h

    normal = []
    monkeypatch.setattr(streamer.castctl, "catt_command",
                        lambda args: normal.append(args) or ["normal", *args])
    guarded = streamer.Session.__new__(streamer.Session)
    guarded._receiver_load_command = h.recovery_command(
        "127.0.0.1:8009", "TV", recovery_fixture().guard)
    ordinary = streamer.Session.__new__(streamer.Session)
    args = ["-d", "TV", "cast", "http://host/new.m3u8"]
    assert "--sc-recovery-guard" in guarded._receiver_load_argv(args)
    with pytest.raises(RuntimeError):
        guarded._receiver_load_argv(args)
    assert not normal
    assert ordinary._receiver_load_argv(args) == ["normal", *args]
    assert normal == [args]


@pytest.mark.parametrize("identities,expected", [
    (["wrong"], []),
    (["right", "wrong"], []),
    (["right", "right", "wrong"], ["app"]),
    (["right", "right", "right"], ["app", "load", "active"]),
])
def test_scoped_real_helper_checks_target_at_dispatch(monkeypatch, identities, expected):
    from types import SimpleNamespace
    import sys
    import headless_cast_helper as h

    target = "12345678123442348234123456789abc"
    monkeypatch.setenv(h.paths.MEDIA_WORKER_ENV, "a" * 32)
    seen = []
    values = iter(identities)
    def verify(host, uuid):
        assert host == "127.0.0.1" and uuid == target
        if next(values) != "right":
            raise PermissionError("changed receiver")

    cast = SimpleNamespace(
        **app_ready(),
        wait=lambda **kw: None,
        start_app=lambda *a: seen.append("app"),
        media_controller=SimpleNamespace(
            play_media=lambda *a, **kw: (seen.append("load"),
                                         kw["callback_function"](True, {"type": "MEDIA_STATUS"})),
            block_until_active=lambda **kw: seen.append("active")))
    monkeypatch.setattr(h, "verify_target_uuid", verify)
    monkeypatch.setitem(sys.modules, "pychromecast", fake_pychromecast(
        lambda *a, **kw: cast))
    monkeypatch.setitem(sys.modules, "pychromecast.error", SimpleNamespace(NotConnected=Down))
    rc = h.main(["127.0.0.1:8009", "--sc-target-uuid", target, "-d", "TV", "cast",
                 "--stream-type", "BUFFERED", "-l", "Film", "http://host/movie.m3u8"])
    assert seen == expected
    assert rc == (0 if "active" in expected else 1)


RECOVERY_GUARD = ('{"receiver_session_id": "app-session", "media_session_id": 7, '
                  '"content_id": "http://host/movie-old.m3u8"}')


def _scoped_refusal(monkeypatch, capsys, scope):
    """Run a scoped helper against a fake receiver: (status, effects reached, stderr)."""
    from types import SimpleNamespace
    import sys
    import headless_cast_helper as h

    touched = []
    monkeypatch.setenv(h.paths.MEDIA_WORKER_ENV, "a" * 32)
    monkeypatch.setattr(h, "verify_target_uuid", lambda *a: touched.append("identity"))
    monkeypatch.setattr(h, "conditional_load", lambda *a: touched.append("recovery-load"))
    monkeypatch.setattr(h, "load_and_await", lambda *a, **kw: touched.append("load"))
    monkeypatch.setitem(sys.modules, "pychromecast", fake_pychromecast(
        lambda *a, **kw: touched.append("connect") or SimpleNamespace(
            **app_ready(), wait=lambda **kw: None, start_app=lambda *a: None,
            media_controller=SimpleNamespace())))
    monkeypatch.setitem(sys.modules, "pychromecast.error", SimpleNamespace(NotConnected=Down))
    rc = h.main(["127.0.0.1:8009", *scope, "-d", "TV", "cast", "http://host/movie.m3u8"])
    return rc, touched, capsys.readouterr().err


def test_scoped_helper_refuses_missing_target_before_connection(monkeypatch, capsys):
    rc, touched, err = _scoped_refusal(monkeypatch, capsys, [])
    assert touched == []
    assert rc == 1 and "scoped Cast helper requires target UUID" in err


@pytest.mark.parametrize("scope, reason", [
    (["--sc-recovery-guard", RECOVERY_GUARD], "scoped Cast helper requires target UUID"),
    (["--sc-target-uuid", "12345678123442348234123456789abc",
      "--sc-recovery-guard", RECOVERY_GUARD], "scoped recovery LOAD is not qualified"),
], ids=["guard-without-target", "target-with-guard"])
def test_scoped_helper_refuses_recovery_guard_before_connection(monkeypatch, capsys, scope, reason):
    rc, touched, err = _scoped_refusal(monkeypatch, capsys, scope)
    assert touched == []
    assert rc == 1 and reason in err


@pytest.mark.parametrize("observed", [None, "22345678123442348234123456789abc",
                                     "12345678-1234-4234-8234-123456789ABC"])
def test_target_uuid_uses_read_only_device_identity(monkeypatch, observed):
    from types import SimpleNamespace
    import sys
    import headless_cast_helper as h

    target = "12345678123442348234123456789abc"
    calls = []
    def read(host, *, timeout):
        calls.append((host, timeout))
        return SimpleNamespace(uuid=observed) if observed is not None else None

    monkeypatch.setitem(sys.modules, "pychromecast.dial", SimpleNamespace(get_device_info=read))
    if observed is None or observed.startswith("2"):
        with pytest.raises(PermissionError, match="identity changed"):
            h.verify_target_uuid("127.0.0.1", target)
    else:
        h.verify_target_uuid("127.0.0.1", target)
    assert calls == [("127.0.0.1", 2.0)]


@pytest.mark.parametrize("replies,expected", [
    ([(True, {"type": "LOAD_FAILED"})], 1),
    ([(True, {"type": "INVALID_REQUEST"})], 1),
    ([(True, {"type": "ERROR", "reason": "refused"})], 1),
    ([({"type": "LOAD_FAILED"},)], 1),  # PyChromecast 13 callback shape
    ([(True, {"type": "MEDIA_STATUS"})], 0),
    ([(True, {"type": "LOAD_CANCELLED"})], 0),  # superseded, not refused
    ([(False, None), (True, {"type": "LOAD_FAILED"})], 1),  # unsent report is not an answer
    ([(False, None)], 0),
    ([], 0),  # silence is left to the streamer's confirmation window
])
def test_helper_fails_at_once_only_on_an_explicit_load_refusal(monkeypatch, replies, expected):
    from types import SimpleNamespace
    import sys
    import cast_connect_retry
    import headless_cast_helper as h

    def play_media(*_args, callback_function, **_kwargs):
        for reply in replies:
            callback_function(*reply)

    cast = SimpleNamespace(
        **app_ready(),
        wait=lambda **kw: None,
        start_app=lambda *a: None,
        media_controller=SimpleNamespace(play_media=play_media,
                                         block_until_active=lambda **kw: None))
    monkeypatch.delenv(h.paths.MEDIA_WORKER_ENV, raising=False)
    monkeypatch.setattr(cast_connect_retry, "LOAD_REPLY_TIMEOUT", 0.01)
    monkeypatch.setitem(sys.modules, "pychromecast", fake_pychromecast(
        lambda *a, **kw: cast))
    monkeypatch.setitem(sys.modules, "pychromecast.error", SimpleNamespace(NotConnected=Down))
    assert h.main(["127.0.0.1:8009", "-d", "TV", "cast", "http://host/movie.m3u8"]) == expected


@pytest.mark.parametrize("refused,expected", [(True, 1), (False, 0)])
def test_real_library_reply_from_fake_receiver_decides_exit_status(monkeypatch, capsys, refused, expected):
    """The refusal reaches the helper through PyChromecast's own request correlation (#4858)."""
    import headless_cast_helper as h
    from fakecast import FakeCastReceiver

    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    monkeypatch.delenv(h.paths.MEDIA_WORKER_ENV, raising=False)
    receiver = FakeCastReceiver().start()
    try:
        if refused:
            receiver.error_command("LOAD", "fake refusal")
        rc = h.main([f"127.0.0.1:{receiver.port}", "-d", "TV", "cast",
                     "http://127.0.0.1:9/movie.mp4"])
    finally:
        receiver.stop()
    assert rc == expected
    assert ("receiver refused the LOAD" in capsys.readouterr().err) is refused


def test_load_survives_a_connection_drop_at_send(monkeypatch):
    """#9746: a LOAD deferred to the socket thread was lost and the helper still exited 0."""
    socket_client = pytest.importorskip("pychromecast.socket_client")
    from pychromecast.error import NotConnected

    import headless_cast_helper as h
    from fakecast import FakeCastReceiver

    send = socket_client.SocketClient.send_message
    dropped = []

    def drop_first_load(self, destination, namespace, data, *args, **kwargs):
        if data.get("type") == "LOAD" and not dropped:
            dropped.append(True)
            raise NotConnected("Chromecast is connecting...")
        return send(self, destination, namespace, data, *args, **kwargs)

    monkeypatch.setattr(socket_client.SocketClient, "send_message", drop_first_load)
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    monkeypatch.delenv(h.paths.MEDIA_WORKER_ENV, raising=False)
    receiver = FakeCastReceiver().start()
    try:
        rc = h.main([f"127.0.0.1:{receiver.port}", "-d", "TV", "cast",
                     "http://127.0.0.1:9/movie.mp4"])
        loads = [payload for _, payload in receiver.calls if payload.get("type") == "LOAD"]
    finally:
        receiver.stop()
    assert dropped and rc == 0 and len(loads) == 1


@pytest.mark.parametrize("port,cast_type", [(8009, "cast"), (8010, "group")])
def test_connecting_never_probes_the_device_type_over_http(monkeypatch, port, cast_type):
    """#9013: the real constructor, with every HTTP route recording instead of connecting."""
    pychromecast = pytest.importorskip("pychromecast")
    dial = pytest.importorskip("pychromecast.dial")
    import headless_cast_helper as h

    probes = []

    def probe(*args, **_kwargs):
        probes.append(args)
        raise OSError("no HTTP in tests")

    monkeypatch.setattr(dial, "_get_status", probe)
    cast = h.cast_from_host(pychromecast, "127.0.0.1", port, "TV")  # not started: no socket
    assert probes == []
    assert cast.cast_info.cast_type == cast_type
    assert (cast.cast_info.host, cast.cast_info.port, cast.name) == ("127.0.0.1", port, "TV")
    assert cast.socket_client.timeout == h.CONNECT_WAIT_S


def test_pychromecast_13_gets_its_own_host_service_shape():
    from types import SimpleNamespace
    import headless_cast_helper as h

    built = []
    library = SimpleNamespace(
        const=SimpleNamespace(SERVICE_TYPE_HOST="host"),
        models=SimpleNamespace(ServiceInfo=lambda *a: a, CastInfo=lambda *a: a),
        get_chromecast_from_cast_info=lambda *a, **kw: built.append((a, kw)))
    h.cast_from_host(library, "127.0.0.1", 8009, "TV")
    (info, zconf), options = built[0]
    assert info[0] == [("host", ("127.0.0.1", 8009))] and info[6] == "cast" and zconf is None
    assert options == {"tries": 1, "retry_wait": 0.2, "timeout": h.CONNECT_WAIT_S}


class DeferringCast:
    """PyChromecast 13.1.0 as the helper sees it, whatever version is installed (#9746).

    ``start_app`` returns before the app is up. A LOAD sent in that window is deferred
    to the socket thread, where the reconnect's NotConnected is only logged.
    """

    def __init__(self):
        from types import SimpleNamespace

        import headless_cast_helper as h

        self.app_id, self.namespace = h.DEFAULT_APP, h.MEDIA_NAMESPACE
        self.socket_client = SimpleNamespace(app_namespaces=[])
        self.media_controller = SimpleNamespace(play_media=self._play_media,
                                                block_until_active=lambda **kw: None)
        self.polls, self.sent, self.lost = 0, [], []
        self.dropped = False

    def wait(self, **_kwargs):
        pass

    def start_app(self, *_args):
        pass  # asynchronous: nothing is ready yet

    @property
    def status(self):
        from types import SimpleNamespace

        self.polls += 1
        if self.polls > 1:
            self._app_up()
        return SimpleNamespace(app_id=self.app_id if self._ready() else None)

    def _ready(self):
        return self.namespace in self.socket_client.app_namespaces

    def _app_up(self):
        if not self._ready():
            self.socket_client.app_namespaces.append(self.namespace)

    def _send(self, url, callback_function):
        if not self.dropped:  # the connection drops once, at the first send
            self.dropped = True
            raise Down("Chromecast is connecting...")
        self.sent.append(url)
        callback_function(True, {"type": "MEDIA_STATUS"})

    def _play_media(self, url, *_args, callback_function, **_kwargs):
        if self._ready():
            self._send(url, callback_function)  # caller's thread: the error reaches it
            return
        self._app_up()  # socket thread, once the launch is answered
        try:
            self._send(url, callback_function)
        except Down:
            self.lost.append(url)  # logged there; no callback, no exception


def test_load_is_not_deferred_to_the_socket_thread(monkeypatch):
    """#9746: library-independent, so it fails without the fix on 13.1.0 and 14.x alike."""
    from types import SimpleNamespace
    import sys
    import cast_connect_retry
    import headless_cast_helper as h

    cast = DeferringCast()
    monkeypatch.delenv(h.paths.MEDIA_WORKER_ENV, raising=False)
    monkeypatch.setattr(cast_connect_retry, "LOAD_REPLY_TIMEOUT", 0.01)
    monkeypatch.setitem(sys.modules, "pychromecast", fake_pychromecast(
        lambda *a, **kw: cast))
    monkeypatch.setitem(sys.modules, "pychromecast.error", SimpleNamespace(NotConnected=Down))
    url = "http://host/movie.mp4"
    rc = h.main(["127.0.0.1:8009", "-d", "TV", "cast", url])
    assert (rc, cast.sent, cast.lost) == (0, [url], [])
