"""Deterministic pre-LOAD identity, without real receivers or sleeps."""
from types import SimpleNamespace

import pytest

import receiver_watch as rw
from headless_owner_status import ReceiverStatusMixin
from unittest.mock import Mock

URL = "http://127.0.0.1:5000/movie-new.m3u8"
OLD = "http://127.0.0.1:5000/movie-old.m3u8"


def test_independent_agent_service_refuses_non_exact_generation_before_manager(monkeypatch, tmp_path):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "setup"))
    import cast_agent_service as service

    verify = Mock()
    monkeypatch.setattr(service.ma, "read_active", verify)
    for commit in ("develop", "", "a" * 39, "A" * 40):
        with pytest.raises(ValueError, match="exact managed commit"):
            service.launch_command(tmp_path, commit)
    verify.assert_not_called()


def row(state, content=URL, **extra):
    return {"player_state": state, "content_id": content, **extra}


def armed():
    events = []
    watch = rw.ReceiverWatch(events.append)
    watch.arm("film", generation=7, require_content_identity=True)
    return watch, events


def test_real_worker_stale_or_unfenced_stop_never_dispatches():
    import cast_agent
    from cast_real_worker import RealWorker

    port = Mock()
    worker = RealWorker(port, "12345678123442348234123456789abc")
    worker.row.update(state="playing", generation=2, stream_url=URL)
    agent = cast_agent.Agent(real_worker=worker)
    for n, extra in enumerate(({}, {"expected_generation": 1})):
        result = agent.handle("stop", {"session": "s1", "op_id": f"stop-{n}",
                                       "send_stop": True, **extra})
        assert result["error"]["code"] == "bad_arguments"
    port.stop.assert_not_called()
    port.external_info.assert_not_called()
    assert agent.live_count() == 1
    assert not agent.handle("prepare", {"op_id": "prepare"})["ok"]


@pytest.mark.parametrize("stale", [OLD, ""])
def test_unidentified_active_status_cannot_own_or_retire_a_preparing_load(stale):
    watch, events = armed()
    watch.feed(row("BUFFERING", stale))
    watch.feed(row("IDLE", stale, idle_reason="ERROR"))
    assert events == []
    assert watch.bind_content(URL, generation=7)
    watch.feed(row("PLAYING", stale))
    watch.feed(row("IDLE", stale, idle_reason="FINISHED"))
    assert events == []
    watch.feed(row("BUFFERING"))
    watch.feed(row("PLAYING"))
    assert watch.feed(row("IDLE", idle_reason="FINISHED")) == rw.WatchEvent(
        rw.FINISHED, "film", generation=7)
    assert len(events) == 1


def test_stale_terminal_for_previous_url_cannot_retire_owned_hls():
    watch, events = armed()
    assert watch.bind_content(URL, generation=7)
    watch.feed(row("BUFFERING"))
    assert watch.feed(row("IDLE", OLD, idle_reason="ERROR")) is None
    assert watch.feed(row("IDLE", OLD, idle_reason="FINISHED")) is None
    assert events == []
    assert watch.feed(row("IDLE", idle_reason="ERROR")).kind == rw.FAILED


@pytest.mark.parametrize("terminal,expected", [
    (row("PLAYING", OLD), rw.LOST),
    (row("IDLE", idle_reason="CANCELLED"), rw.LOST),
    (row("IDLE", idle_reason="FINISHED"), rw.FINISHED),
    (row("IDLE", idle_reason="ERROR"), rw.FAILED),
])
def test_owned_load_still_reports_genuine_outcomes(terminal, expected):
    watch, events = armed()
    assert watch.bind_content(URL, generation=7)
    watch.feed(row("BUFFERING"))
    assert watch.feed(terminal).kind == expected
    assert len(events) == 1


def test_old_load_callback_cannot_rebind_new_generation():
    watch, _ = armed()
    watch.arm("film", generation=8, require_content_identity=True)
    assert not watch.bind_content(OLD, generation=7)
    assert watch.bind_content(URL, generation=8)
    assert not watch.bind_content(OLD, generation=8)
    watch.disarm()
    assert not watch.bind_content(URL, generation=8)


def test_offline_before_confirmation_belongs_to_load_not_status_watcher():
    watch, events = armed()
    for _ in range(4):
        watch.feed(None)
    assert watch.bind_content(URL, generation=7)
    for _ in range(4):
        watch.feed(None)
    assert events == []
    watch.feed(row("BUFFERING"))
    for _ in range(3):
        watch.feed(None)
    assert [event.kind for event in events] == [rw.LOST]


def test_owner_binds_generation_before_load_and_clears_for_native_youtube():
    events, callbacks = [], []
    status = rw.ReceiverStatus(events.append)
    owner = SimpleNamespace(recovery=Mock(), _status=status, _load_generation=7)
    port = SimpleNamespace(bind_hls_identity=callbacks.append)
    ReceiverStatusMixin._arm(owner, "film", port)
    first = callbacks[-1]
    owner._load_generation = 8
    ReceiverStatusMixin._arm(owner, "film", port)
    assert not first(OLD)
    assert callbacks[-1](URL)
    status.watch.feed(row("BUFFERING"))
    assert status.watch.feed(row("IDLE", idle_reason="FINISHED")).generation == 8
    owner._load_generation = 9
    ReceiverStatusMixin._arm(owner, "sc-youtube:abcdefghijk", port)
    assert callbacks[-1] is None


@pytest.mark.parametrize("port,token,accepted", [
    (49152, "a" * 64, True), (0, "a" * 64, False),
    (65536, "a" * 64, False), (True, "a" * 64, False),
    (49152, "not-a-token", False), (49152, "A" * 64, False),
])
def test_cast_agent_windows_observation_is_private_loopback_only(tmp_path, monkeypatch,
                                                             port, token, accepted):
    import json
    import cast_agent_client as client

    # Exercise the Windows transport on every OS without opening a socket.
    # An endpoint-supplied hostname must never override the literal loopback.
    endpoint = tmp_path / "agent.sock"
    endpoint.write_text(json.dumps({"port": port, "token": token,
                                    "host": "not-loopback.invalid"}), encoding="utf-8")
    monkeypatch.setattr(client.ipc_platform, "is_windows", lambda: True)
    conn = Mock()
    conn.__enter__ = Mock(return_value=conn)
    conn.__exit__ = Mock(return_value=False)
    connect = Mock(return_value=conn)
    monkeypatch.setattr(client.socket, "create_connection", connect)
    version = client.proto.PROTO_VERSION
    hello = {"proto": version, "min": version, "max": version, "build": "fixture",
             "agent_pid": 123, "started_at": 1.0, "seq": 3}
    commands = []

    def exchange(sock, command, args, request_id, deadline):
        assert sock is conn
        conn.sendall.assert_called_once_with((token + "\n").encode("ascii"))
        commands.append(command)
        return hello if command == "hello" else {"seq": 4, "sessions": []}

    monkeypatch.setattr(client, "_exchange", exchange)
    if not accepted:
        with pytest.raises(client.AgentUnavailable):
            client.observe_sessions(endpoint)
        connect.assert_not_called()
        conn.sendall.assert_not_called()
        assert commands == []
    else:
        observed = client.observe_sessions(endpoint)
        connect.assert_called_once()
        assert connect.call_args.args == (("127.0.0.1", port),)
        assert 0 < connect.call_args.kwargs["timeout"] <= 5
        assert commands == ["hello", "sessions"]
        assert observed["seq"] == 4 and observed["sessions"] == []


@pytest.mark.parametrize("requested,effective,worker_group", [
    ("load", "loadgroup", True), ("worksteal", "loadgroup", True),
    ("loadgroup", "loadgroup", True), ("loadscope", "loadscope", False),
    ("loadfile", "loadfile", False), ("no", "no", False),
])
def test_ordered_journey_xdist_controller_and_worker_agree(requested, effective, worker_group):
    from journey_scheduling import configure_distribution, configure_worker

    controller = SimpleNamespace(option=SimpleNamespace(dist=requested))
    configure_distribution(controller)
    assert controller.option.dist == effective
    node = SimpleNamespace(config=controller, workerinput={})
    configure_worker(node)
    # xdist resets worker dist to no before its pytest_configure hook.
    worker = SimpleNamespace(option=SimpleNamespace(dist="no", loadgroup=False),
                             workerinput=node.workerinput)
    configure_distribution(worker)
    assert worker.option.dist == "no"
    assert worker.option.loadgroup is worker_group
    # No plugin / serial-only option objects must remain untouched.
    serial = SimpleNamespace(option=SimpleNamespace())
    configure_distribution(serial)
    assert vars(serial.option) == {}


@pytest.mark.parametrize("replacement", ["new", "same", "detach", "shutdown"])
def test_superseded_receiver_preparation_is_cancelled_before_next_load(monkeypatch, replacement):
    """Run the real serial owner with a cooperative, non-network receiver."""
    import headless_owner as ho

    work, events, metrics, failures = [], [], [], []
    monkeypatch.setattr(ho, "_record", metrics.append)

    class Port:
        name = "fixture-tv"

        def __init__(self):
            self.cancelled = False
            self.attempts = 0
            self.in_load = False

        def begin_load(self):
            assert not self.in_load
            self.cancelled = False
            events.append("begin")

        def cancel_load(self):
            self.cancelled = True
            events.append("cancel")

        def load(self, media):
            assert not self.in_load
            self.in_load = True
            self.attempts += 1
            events.append(("prepare", media))
            if self.attempts == 1:
                if replacement == "detach":
                    owner.detach()
                    assert not owner.attach(Port())
                elif replacement == "shutdown":
                    owner.begin_shutdown()
                else:
                    assert owner.handle("play", {"media": "obsolete"})["accepted"]
                    assert owner.handle("play", {"media": "first" if replacement == "same" else "latest"})["accepted"]
                assert self.cancelled, "obsolete preparation must be signalled"
                assert not work, "never spawn a second physical LOAD worker"
                self.in_load = False
                events.append("cleanup")
                return False
            assert not self.cancelled
            self.in_load = False
            events.append(("wire-load", media))
            return True

    port = Port()
    owner = ho.HeadlessOwner(port=port, spawn=work.append)
    owner.on_load_failed = failures.append
    assert owner.handle("play", {"media": "first"})["accepted"]
    work.pop()()
    assert owner._load_idle.is_set()
    assert not failures
    assert "cast_failed" not in metrics
    assert events[:2] == ["begin", ("prepare", "first")]
    if replacement in {"detach", "shutdown"}:
        assert events[2:] == ["cancel", "cleanup"]
        assert port.attempts == 1
        if replacement == "detach":
            assert owner.snapshot()["playback"]["owner"] is None
            assert owner.attach(Port())
    else:
        latest = "first" if replacement == "same" else "latest"
        assert events[2:] == ["cancel", "cancel", "cleanup", "begin",
                              ("prepare", latest), ("wire-load", latest)]
        assert owner.snapshot()["playback"]["item"] == latest
        assert owner.snapshot()["playback"]["owner"] == "core"
        assert owner.snapshot()["last_error"] == ""


def test_stale_load_worker_does_not_connect_after_receiver_detach(monkeypatch):
    import headless_owner as ho

    work, connected = [], []
    monkeypatch.setattr(ho, "_record", lambda event: None)
    port = SimpleNamespace(name="fixture-tv")
    owner = ho.HeadlessOwner(port=port, spawn=work.append)
    assert owner.handle("play", {"media": "old"})["accepted"]
    generation = owner._load_generation
    owner.detach()
    monkeypatch.setattr(owner, "_start_status", connected.append)
    owner._finish_load(port, "old", generation, 0)
    assert connected == []
    work.pop()()
    assert owner._load_idle.is_set()


@pytest.mark.parametrize("command,args", [
    ("stop", {}), ("pause", {}), ("resume", {}), ("seek", {"position": 12.0}),
    ("volume", {"level": 0.5}), ("mute", {"muted": True}),
])
@pytest.mark.parametrize("transition,expected", [
    ("detach", None),
    ("attach", None),
    ("replace_sync", None),
    ("replace_async", None),
    ("unbound_generation", None),
    ("unbound_busy", None),
    ("stable_bound", "bound"),
    ("stable_unbound", "external"),
])
def test_waiting_transport_never_crosses_receiver_or_load_generation(command, args, transition, expected):
    """Move the owner during its actual wait boundary, without timing or sockets."""
    import threading

    from headless_owner import HeadlessOwner

    port, observer = object(), object()
    calls = []
    initially_unbound = transition in {"attach", "unbound_generation", "unbound_busy", "stable_unbound"}
    owner = SimpleNamespace(
        _closing=False, _port=None if initially_unbound else port,
        _load_generation=7, _spawn=(lambda work: None) if transition == "replace_async" else None,
        _lock=threading.Lock(),
    )

    def wait(timeout):
        # Simulate the competing command settling exactly while the original
        # transport command is outside the owner lock.
        if transition == "detach":
            owner._port = None
        elif transition == "attach":
            owner._port = port
        if transition in {"detach", "attach", "replace_sync", "replace_async", "unbound_generation"}:
            owner._load_generation += 1
        return True

    owner._load_idle = SimpleNamespace(wait=wait, is_set=lambda: transition != "unbound_busy")
    owner._unbound_external_port = lambda: observer

    def dispatch(route, target, action, payload):
        calls.append((route, target, action, payload))
        return {"accepted": True, "command": action}

    owner._receiver_command = lambda *a: dispatch("bound", *a)
    owner._external_command = lambda *a: dispatch("external", *a)
    reply = HeadlessOwner.handle(owner, command, args)
    if expected is None:
        assert reply == {"accepted": False, "reason": "loading", "command": command}
        assert calls == []
    else:
        assert reply == {"accepted": True, "command": command}
        assert calls == [(expected, port if expected == "bound" else observer, command, args)]


@pytest.mark.parametrize("entrypoint", ["stop", "generic"])
@pytest.mark.parametrize("outcome", ["lost_ack", "ack", "rejected"])
def test_stop_never_retargets_replacement_after_ambiguous_ack(monkeypatch, entrypoint, outcome):
    """An unscoped STOP must not be replayed onto a replacement media session."""
    import castctl

    active = ["original"]
    sent = []
    timeout = (False, castctl.COMMAND_TIMEOUT_MESSAGE)
    result = {"lost_ack": timeout, "ack": (True, ""), "rejected": (False, "busy")}[outcome]

    def command(device, *args):
        assert (device, args) == ("TV", ("stop",))
        sent.append(active[0])
        if len(sent) == 1:
            # The receiver may have applied STOP without delivering its ACK;
            # another sender establishes a replacement before the call returns.
            active[0] = "replacement"
            return result
        active[0] = None
        return True, ""

    monkeypatch.setattr(castctl, "command", command)
    reply = (castctl.stop("TV") if entrypoint == "stop"
             else castctl.idempotent_command("TV", "stop"))
    assert reply == result
    assert sent == ["original"]
    assert active == ["replacement"]


@pytest.mark.parametrize("status,owner_id,external,position,expected", [
    ("idle", "core", False, 12.0, "not_playing"),
    ("idle", "core", False, -1.0, "not_playing"),
    ("idle", None, False, 12.0, "not_playing"),
    ("playing", "other", False, 12.0, "not_playing"),
    ("idle", "core", True, 12.0, "external"),
    ("idle", None, True, 12.0, "external"),
    ("playing", "core", False, -1.0, "bad_arguments"),
    ("playing", "core", False, 12.0, "owned"),
    ("paused", "core", False, 12.0, "owned"),
])
@pytest.mark.parametrize("requires_reload", [False, True])
def test_seek_cannot_restart_finished_owned_playback(status, owner_id, external, position,
                                                expected, requires_reload):
    from headless_owner import HeadlessOwner

    calls = []
    state = {"owner": owner_id, "status": status,
             "item": "film" if status != "idle" else None}
    args = {"position": position}

    def reload_at_seek(value):
        calls.append(("check", value))
        return requires_reload

    def seek(value):
        calls.append(("seek", value))
        return True

    port = SimpleNamespace(name="TV", reload_at_seek=reload_at_seek, seek=seek)
    accepted = {"accepted": True, "command": "seek"}
    owner = SimpleNamespace(
        room=SimpleNamespace(snapshot=lambda: {"playback": state}),
        external=SimpleNamespace(active=lambda name: external),
        _external_command=lambda target, action, payload:
            calls.append(("external", target, action, payload)) or accepted,
        _play=lambda target, media, *, start:
            calls.append(("load", target, media, start)) or {"accepted": True, "command": "play"},
    )
    owner._keep_paused = lambda target, playback: HeadlessOwner._keep_paused(owner, target, playback)
    owner._restart_play = lambda target, media, start: HeadlessOwner._restart_play(owner, target, media, start)
    reply = HeadlessOwner._receiver_command(owner, port, "seek", args)
    if expected == "external":
        assert reply == accepted
        assert calls == [("external", port, "seek", args)]
    elif expected == "owned":
        assert reply == accepted
        assert calls == [("check", position),
                         ("load", port, "film", position) if requires_reload else ("seek", position)]
        if requires_reload:  # a reload of a paused film must stay paused
            assert owner._stay_paused is (status == "paused")
    else:
        assert reply == {"accepted": False, "reason": expected, "command": "seek"}
        assert calls == []


@pytest.mark.parametrize("case,expected_reads,expected_stops,accepted", [
    ("owned", 1, 1, True),
    ("paused", 1, 1, True),
    ("foreign", 1, 0, False),
    ("unknown", 1, 0, False),
    ("idle", 1, 0, False),
    ("no_content_id", 1, 0, False),
    ("info_raises", 1, 0, False),
    ("missing_url", 0, 0, False),
    ("wrong_device", 0, 0, False),
    ("lost_ack", 1, 1, False),
    ("local_only", 0, 0, False),
])
def test_normal_hls_stop_revalidates_ownership_and_always_cleans_locally(
        monkeypatch, tmp_path, case, expected_reads, expected_stops, accepted):
    import streamer

    url = "http://127.0.0.1:1234/owned.m3u8"
    events = []
    status = {"player_state": "PLAYING", "content_id": url}
    if case == "paused":
        status["player_state"] = "PAUSED"
    elif case == "foreign":
        status["content_id"] = "http://127.0.0.1:1234/replacement.m3u8"
    elif case == "idle":
        status["player_state"] = "IDLE"
    elif case == "unknown":
        status = None
    elif case == "no_content_id":
        status = {"player_state": "PLAYING"}

    def info(device, timeout):
        assert device == "TV" and timeout == 2.0
        events.append("read")
        if case == "info_raises":
            raise OSError("receiver unreachable")
        return status

    def command(device, action, timeout):
        assert (device, action, timeout) == ("TV", "stop", 2.0)
        events.append("stop")
        return (case != "lost_ack", "")

    monkeypatch.setattr(streamer.castctl, "info", info)
    monkeypatch.setattr(streamer.castctl, "command", command)
    monkeypatch.setattr(streamer.castctl, "stop",
                        lambda *a: pytest.fail("unscoped HLS STOP"))
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer, "clear_session", lambda: events.append("clear"))
    monkeypatch.setattr(streamer, "_record_transcode_event", lambda *a, **k: None)
    monkeypatch.setattr(streamer, "_terminate", lambda proc: events.append("caster"))
    monkeypatch.setattr(streamer, "_terminate_all", lambda *a: events.append("cleanup"))
    session = streamer.Session(port=1234)
    session._stop_sampler = lambda: None
    session._playlist_name = "unmanaged.m3u8"
    session._segment_pattern = "unused-*.ts"
    session.state = streamer.SessionState(
        file="movie.mkv", mode="transcode", offset=0, duration=60,
        device="Other" if case == "wrong_device" else "TV", title="Film",
        stream_url="" if case == "missing_url" else url,
    )
    assert session.stop("TV", send_stop=case != "local_only") is accepted
    assert events.count("read") == expected_reads
    assert events.count("stop") == expected_stops
    assert events == (["caster"] + ["read"] * expected_reads
                      + ["stop"] * expected_stops + ["cleanup", "clear"])
    assert session.state is None


def test_direct_mode_stop_still_uses_unscoped_castctl_stop(monkeypatch, tmp_path):
    import streamer

    events = []
    monkeypatch.setattr(streamer.castctl, "info",
                        lambda *a, **k: pytest.fail("direct stop must not revalidate"))
    monkeypatch.setattr(streamer.castctl, "command",
                        lambda *a, **k: pytest.fail("direct stop must use castctl.stop"))
    monkeypatch.setattr(streamer.castctl, "stop",
                        lambda device: events.append(("stop", device)) or (True, ""))
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer, "clear_session", lambda: events.append("clear"))
    monkeypatch.setattr(streamer, "_record_transcode_event", lambda *a, **k: None)
    monkeypatch.setattr(streamer, "_terminate", lambda proc: None)
    monkeypatch.setattr(streamer, "_terminate_all", lambda *a: None)
    session = streamer.Session(port=1234)
    session._stop_sampler = lambda: None
    session.state = streamer.SessionState(
        file="movie.mkv", mode="direct", offset=0, duration=60,
        device="TV", title="Film", stream_url="http://127.0.0.1:1234/movie.mkv",
    )
    assert session.stop("TV") is True
    assert events == [("stop", "TV"), "clear"]
    assert session.state is None


def test_mesh_source_transition_validates_inflight_bytes_before_delivery(monkeypatch):
    """A decoder's current generation must not mix a stale block with a new peer."""
    from browser_range_source import BLOCK_BYTES
    from growing_file import Cancelled, Superseded
    from test_mesh_playback_source import inflight_churn_source

    source = inflight_churn_source(monkeypatch)
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1)
    with pytest.raises(Cancelled):
        source.read(0, 1)


@pytest.mark.parametrize("legacy", [False, True])
def test_obsolete_hls_cleanup_preserves_new_generation_assets(monkeypatch, tmp_path, legacy):
    from test_streamer_server_adoption import cleanup_fixture

    session, killed, shared, replacement, retired = cleanup_fixture(
        monkeypatch, tmp_path, legacy=legacy)
    server = session.server
    session.stop("TV", send_stop=False)
    assert server not in killed
    assert all(path.read_bytes() == b"fixture" for path in shared + replacement)
    assert all(not path.exists() for path in retired)



def test_receiver_startup_metric_includes_source_preparation(monkeypatch):
    from test_cast_receiver_port_metrics import preparation_timing_fixture

    rig = preparation_timing_fixture(monkeypatch)
    assert rig.port.load("film.mp4")
    rig.sample("PLAYING", 0.5)
    rig.port.stop()
    assert len(rig.records) == 1
    assert rig.records[0]["first_playing_ms"] == 3000


def test_mesh_recovery_does_not_reset_the_decoder_read_deadline(monkeypatch):
    from browser_range_source import BLOCK_BYTES
    from growing_file import Stalled
    from test_mesh_playback_source import deadline_swarm

    swarm, source, calls, original = deadline_swarm(monkeypatch)
    with pytest.raises(Stalled):
        source.read(BLOCK_BYTES, 1, wait=1.0)
    assert calls == [(True, 0.75), (False, 0.5)]
    monkeypatch.setattr(swarm, "_open", original)
    assert source.read(BLOCK_BYTES, 1) == b"x"


def test_mesh_cache_fallback_only_before_receiver_load(monkeypatch):
    from test_mesh_receiver_lifetime import make_source, fail_mesh_probe
    from pathlib import Path
    import streamer
    import cast_receiver_port

    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    source = make_source()
    monkeypatch.setattr(source, "input_url", lambda: "http://127.0.0.1:12345/token")
    monkeypatch.setattr(streamer, "ffprobe_mesh", fail_mesh_probe)
    probes = []
    monkeypatch.setattr(streamer, "ffprobe",
                        lambda path, **kwargs: probes.append(path) or streamer.MediaInfo(path=path))
    port.bind_mesh_cache(lambda media: True)
    info, adopted = port._probe_mesh_or_cache(source, "film.mp4", None, {})
    assert adopted is None and info.path == Path("film.mp4")
    assert probes == [Path("film.mp4")]


def test_recovery_is_fenced_by_receiver_attachment_even_at_same_address():
    import web_recovery
    from test_headless_owner import FakeReceiver, failed_owner

    owner, original = failed_owner()
    token = owner.recovery_offer()["token"]
    owner.detach()
    replacement = FakeReceiver()
    assert replacement.name == original.name
    assert owner.attach(replacement)
    assert owner.recover(token) == web_recovery.RECEIVER_CHANGED
    assert not replacement.calls


def test_conditional_recovery_never_redirects_to_replacement_app():
    import headless_cast_helper as helper
    from test_headless_cast_helper_connect import recovery_fixture

    rig = recovery_fixture()
    rig.cast.socket_client.destination_id = "replacement"
    with pytest.raises(RuntimeError):
        helper.conditional_load(rig.cast, rig.guard, rig.url, "Film", "BUFFERED")
    assert [payload["type"] for _, _, payload in rig.calls] == ["GET_STATUS", "GET_STATUS"]


def test_recovery_evidence_rejects_changed_media_session_at_failure():
    from test_receiver_watch import recovery_watch_fixture

    watch, _, playing, failed = recovery_watch_fixture()
    watch.feed(playing)
    failed["media_session_id"] = 8
    event = watch.feed(failed)
    assert event is None or event.recovery is None


def test_guarded_receiver_dispatch_never_falls_back_to_global_cast(monkeypatch):
    import streamer
    import headless_cast_helper as helper
    from test_headless_cast_helper_connect import recovery_fixture

    monkeypatch.setattr(streamer.castctl, "catt_command",
                        lambda args: pytest.fail("guarded recovery used ordinary dispatch"))
    session = streamer.Session.__new__(streamer.Session)
    session._receiver_load_command = helper.recovery_command(
        "127.0.0.1:8009", "TV", recovery_fixture().guard)
    args = ["-d", "TV", "cast", "http://host/new.m3u8"]
    assert "--sc-recovery-guard" in session._receiver_load_argv(args)
    with pytest.raises(RuntimeError):
        session._receiver_load_argv(args)


@pytest.mark.parametrize("ready_state", ["PLAYING", "PAUSED"])
def test_direct_load_waits_for_readiness_before_seek_and_save(monkeypatch, tmp_path, ready_state):
    """The actual startup loop must ignore provisional and foreign samples."""
    import streamer

    session = streamer.Session(port=5000)
    media = streamer.MediaInfo(path=tmp_path / "film.mp4", duration=90.0)
    samples = [
        {"player_state": "BUFFERING", "title": "Film", "content_id": OLD},
        {"player_state": "PLAYING", "title": "Other", "content_id": OLD},
        {"player_state": ready_state, "title": "Film", "content_id": URL},
    ]
    seen = []
    effects = []

    def info(device, timeout=None):
        assert device == "TV"
        assert session.state is None
        assert not effects
        sample = samples[len(seen)]
        seen.append(sample)
        return sample

    def seek(device, offset):
        assert seen == samples
        effects.append(("seek", device, offset))
        return True, ""

    def save(state):
        assert seen == samples
        effects.append(("save", state.direct_content_id))

    proc = Mock(pid=12345, returncode=0)
    proc.poll.return_value = 0
    monkeypatch.setattr(streamer.subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr(streamer.process_identity, "start_time", lambda pid: 1.0)
    monkeypatch.setattr(streamer.castctl, "catt_command", lambda args: args)
    monkeypatch.setattr(streamer.castctl, "reset_status_route", lambda device: None)
    monkeypatch.setattr(streamer.castctl, "supports_push_status", lambda: False)
    monkeypatch.setattr(streamer.castctl, "info", info)
    monkeypatch.setattr(streamer.castctl, "seek", seek)
    monkeypatch.setattr(streamer.time, "sleep", lambda delay: None)
    monkeypatch.setattr(streamer, "_save_session", save)

    session.start_direct(media, device="TV", title="Film", offset=12.0,
                         subs_file=None, subs_disabled=True)
    assert effects == [("seek", "TV", 12.0), ("save", URL)]
    assert session.state.direct_content_id == URL
    assert session.state.offset == 12.0


def test_command_trace_stage_partition_is_complete_without_wire_expansion():
    """Every newly recorded stage must have a deliberate privacy disposition."""
    import command_trace
    import developer_command_telemetry as telemetry

    assert command_trace._STAGE_NAMES == telemetry.STAGES | telemetry.LOCAL_ONLY_STAGES
    assert not telemetry.STAGES & telemetry.LOCAL_ONLY_STAGES
    assert {"upload_cast_lane", "upload_queue_requested", "upload_lane_busy",
            "early_cast_declined"} <= telemetry.LOCAL_ONLY_STAGES


def test_cast_agent_operation_id_cannot_replay_ready_for_changed_candidate():
    import cast_agent

    agent = cast_agent.Agent(clock=lambda: 100.0)
    handoff = {"candidate_sha": "a" * 40, "operation": "update-a",
               "service": "core", "media_epoch": "epoch-a", "worker_instance": "worker-a"}
    first = agent.handle("prepare", {"op_id": "prepare", "handoff": handoff})
    assert first["ok"] and first["result"]["ready"]
    conflict = agent.handle("prepare", {"op_id": "prepare", "handoff": {
        **handoff, "candidate_sha": "b" * 40, "operation": "update-b"}})
    assert not conflict["ok"] and conflict["error"]["code"] == "bad_arguments"
    assert set(agent.handoffs) == {"update-a"}
    assert agent.handle("prepare", {"op_id": "prepare", "handoff": handoff}) == first


def test_service_restart_scope_requires_both_generation_inventories(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "setup"))
    import service_restart_scope as scope

    old = {"src/cast_agent.py": {"size": 1, "sha256": "a" * 64}}
    new = {"src/cast_agent.py": {"size": 1, "sha256": "b" * 64}}
    result = scope.plan(old, new, old_view=None, new_view=None,
                        read_old=lambda _: None, read_new=lambda _: None)
    assert result.affected == scope.SERVICES
    assert not result.selective


@pytest.mark.parametrize("field,value", [
    ("agent_pid", 999), ("started_at", 2.0), ("build", "other"),
    ("proto", 2), ("seq", 2),
])
def test_cast_agent_mutation_is_not_sent_to_a_changed_instance(monkeypatch, field, value):
    import cast_agent_client as client

    expected = {"proto": 1, "min": 1, "max": 1, "build": "fixture",
                "agent_pid": 123, "started_at": 1.0, "seq": 3}
    hello = {**expected, field: value}
    exchange = Mock()
    monkeypatch.setattr(client, "_exchange", exchange)
    with pytest.raises(client.AgentUnavailable, match="instance changed"):
        client._bound_command(Mock(), hello, 10.0, expected, "stop",
                              {"session": "s1", "op_id": "stop-a", "send_stop": True})
    exchange.assert_not_called()


def test_equal_up_next_revision_never_reinserts_consumed_prefix():
    import cast_agent

    now = [100.0]
    agent = cast_agent.Agent(clock=lambda: now[0])
    sid = agent.handle("open", {"receiver": "fake:tv", "op_id": "open"})["result"]["session"]
    assert agent.handle("load", {"session": sid, "media": "/media/a.mkv",
                                 "options": {"duration": 1}, "op_id": "load"})["ok"]
    queue = {"revision": 7, "items": [{"item_id": "b", "media": "/media/b.mkv"}]}
    assert agent.handle("set_up_next", {"session": sid, "up_next": queue,
                                        "op_id": "queue"})["result"]["applied"]
    now[0] += 2
    agent.tick()
    before = agent.handle("status", {"session": sid})["result"]
    assert before["generation"] == 2 and before["up_next"]["items"] == []
    reply = agent.handle("set_up_next", {"session": sid, "up_next": queue,
                         "expected_generation": 2, "op_id": "reattach"})
    assert reply["result"] == {"revision": 7, "applied": False}
    assert agent.handle("status", {"session": sid})["result"]["up_next"]["items"] == []
    assert len(queue["items"]) == 1

    newer = {"revision": 8, "items": [{"item_id": "c", "media": "/media/c.mkv"}]}
    accepted = agent.handle("set_up_next", {"session": sid, "up_next": newer,
                            "expected_generation": 2, "op_id": "newer"})
    assert accepted["result"] == {"revision": 8, "applied": True}

    stale = agent.handle("set_up_next", {"session": sid, "up_next": queue,
                         "expected_generation": 2, "op_id": "older-replay"})
    assert stale["result"] == {"revision": 8, "applied": False}
    assert agent.handle("status", {"session": sid})["result"]["up_next"] == newer



def test_cast_agent_command_does_not_retry_ambiguous_delivery(monkeypatch):
    import cast_agent_client as client

    expected = {"proto": 1, "min": 1, "max": 1, "build": "fixture",
                "agent_pid": 123, "started_at": 1.0, "seq": 3}
    conn = Mock()
    exchange = Mock(side_effect=client.AgentUnavailable("lost reply"))
    monkeypatch.setattr(client, "_exchange", exchange)
    conversation = Mock(side_effect=lambda path, timeout, action: action(conn, expected, 123, 10.0))
    monkeypatch.setattr(client, "_conversation", conversation)
    args = {"session": "s1", "op_id": "load-a", "media": "/media/fixture.mp4"}
    with pytest.raises(client.AgentUnavailable, match="lost reply"):
        client.session_command("load", args, expected_agent=expected)
    conversation.assert_called_once()
    exchange.assert_called_once_with(conn, "load", args, 2, 10.0)
    with pytest.raises(ValueError, match="not a session command"):
        client.session_command("exit_when_idle", {"op_id": "exit"}, expected_agent=expected)
    assert conversation.call_count == 1

def test_generation_fenced_command_refuses_old_agent_before_dispatch(monkeypatch):
    import cast_agent_client as client

    expected = {"proto": 1, "min": 1, "max": 1, "build": "fixture",
                "agent_pid": 123, "started_at": 1.0, "seq": 3}
    args = {"session": "s1", "op_id": "stop-a", "send_stop": True, "expected_generation": 1}
    conversation = Mock()
    monkeypatch.setattr(client, "_conversation", conversation)
    with pytest.raises(client.AgentUnavailable, match="generation fencing"):
        client.session_command("stop", args, expected_agent=expected)
    conversation.assert_not_called()
    exchange = Mock()
    monkeypatch.setattr(client, "_exchange", exchange)
    with pytest.raises(client.AgentUnavailable, match="generation fencing"):
        client._bound_command(Mock(), expected, 10.0, {**expected, "generation_fence": True}, "stop", args)
    exchange.assert_not_called()


def test_agent_same_process_stale_stop_cannot_touch_new_media():
    import cast_agent

    agent = cast_agent.Agent(clock=lambda: 100.0)
    sid = agent.handle("open", {"op_id": "open", "receiver": "fake:tv"})["result"]["session"]
    for generation in (0, 1):
        reply = agent.handle("load", {"op_id": f"load-{generation}", "session": sid,
                                      "media": f"/media/{generation}.mp4", "expected_generation": generation})
        assert reply["ok"]
    refused = agent.handle("stop", {"op_id": "old-stop", "session": sid,
                                    "send_stop": True, "expected_generation": 1})
    assert not refused["ok"] and refused["error"]["code"] == "bad_arguments"
    status = agent.handle("status", {"session": sid})["result"]
    assert status["state"] == "playing" and status["generation"] == 2
    assert status["receiver_calls"] == ["load", "load"]

@pytest.mark.parametrize("generation", [None, True, -1, 1.0, 1 << 63])
def test_generation_fence_cannot_be_silently_dropped_by_client(monkeypatch, generation):
    import cast_agent_client as client

    expected = {"proto": 1, "min": 1, "max": 1, "build": "fixture",
                "agent_pid": 123, "started_at": 1.0, "seq": 3, "generation_fence": True}
    conversation = Mock()
    monkeypatch.setattr(client, "_conversation", conversation)
    with pytest.raises(ValueError, match="invalid playback generation"):
        client.session_command("stop", {"session": "s1", "op_id": "stop-a", "send_stop": True,
                                       "expected_generation": generation}, expected_agent=expected)
    conversation.assert_not_called()


def test_agent_receiver_port_freezes_mutations_after_ambiguous_delivery(monkeypatch):
    import cast_agent_client as client
    from cast_agent_port import AgentReceiverPort

    agent = {"proto": 1, "min": 1, "max": 1, "build": "fixture", "agent_pid": 123,
             "started_at": 1.0, "seq": 3, "generation_fence": True}
    row = {"session": "s1", "receiver": "fake:tv", "state": "playing",
           "generation": 1, "stream_url": "fake://tv/g1", "position": 12.0}
    observed = {"agent": agent, "seq": 3, "sessions": [row]}
    port = AgentReceiverPort(observed, "s1")
    dispatch = Mock(side_effect=client.AgentUnavailable("lost reply"))
    monkeypatch.setattr(client, "session_command", dispatch)
    assert not port.stop() and port.uncertain
    assert not port.resume()
    port.close()
    dispatch.assert_called_once()
    assert dispatch.call_args.args[1]["expected_generation"] == 1
    assert port.position() is None


def test_agent_receiver_port_never_binds_production_receiver_without_migration():
    import cast_agent_client as client
    from cast_agent_port import AgentReceiverPort

    agent = {"proto": 1, "min": 1, "max": 1, "build": "fixture", "agent_pid": 123,
             "started_at": 1.0, "seq": 3, "generation_fence": True}
    row = {"session": "s1", "receiver": "192.0.2.1:8009", "state": "open", "generation": 0}
    with pytest.raises(client.AgentUnavailable, match="explicit session binding"):
        AgentReceiverPort({"agent": agent, "seq": 3, "sessions": [row]}, "s1")

def test_scoped_hls_worker_refuses_unidentified_legacy_listener(monkeypatch):
    import streamer

    monkeypatch.setattr(streamer, "_MEDIA_WORKER", "a" * 32)
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = 200
    response.read.return_value = streamer.hls_server.HEALTH_BODY
    headers = {"X-SmoothCast-Pid": "123", "X-SmoothCast-Bind": "127.0.0.1"}
    response.getheader.side_effect = lambda key, default=None: headers.get(key, default)
    monkeypatch.setattr(streamer, "HTTPConnection", Mock(return_value=connection))
    assert streamer._server_probe(8767) == (True, None, None)
    headers["X-SmoothCast-Root"] = "foreign"
    assert streamer._server_probe(8767) == (True, None, None)
    headers["X-SmoothCast-Root"] = streamer.hls_server.root_fingerprint(streamer.ROOT)
    assert streamer._server_probe(8767) == (True, "127.0.0.1", 123)


def test_scoped_hls_worker_cannot_fall_back_to_shared_live_server_script(monkeypatch):
    import streamer

    monkeypatch.setattr(streamer, "_MEDIA_WORKER", "a" * 32)
    monkeypatch.setattr(streamer, "_frozen_server_script", None)
    monkeypatch.setattr(streamer.frozen_runtime, "is_frozen", lambda: False)
    monkeypatch.setattr(streamer.streamer_generation, "freeze_worker", lambda script, root: script)
    with pytest.raises(streamer.StreamPreparationError, match="Cannot freeze scoped media worker"):
        streamer._hls_server_script()
    assert streamer._frozen_server_script is None
    monkeypatch.setattr(streamer, "_MEDIA_WORKER", None)
    assert streamer._hls_server_script() == str(streamer.SERVER_SCRIPT)

def test_agent_hello_reply_does_not_hold_playback_lock(monkeypatch):
    import cast_agent
    import cast_agent_protocol as proto

    agent = cast_agent.Agent(clock=lambda: 100.0)
    conn = Mock()
    request = proto.request("hello", {"proto_max": 1, "client_pid": 123,
                                     "client_start": 1.0}, request_id=5)
    conn.recv.side_effect = [proto.encode(request), b""]
    stop = Mock()
    stop.is_set.return_value = False
    monkeypatch.setattr(cast_agent, "peer_uid", lambda _: 42)
    monkeypatch.setattr(cast_agent, "_authorised", lambda *_: True)

    def send(sock, reply):
        assert sock is conn
        assert not agent.lock._is_owned()
        assert reply["ok"] and reply["id"] == 5
        assert reply["result"]["agent_pid"] == agent.hello_result()["agent_pid"]

    server = SimpleNamespace(agent=agent, _stop=stop, _uid=42, _token=None,
                             _send=Mock(side_effect=send))
    cast_agent.AgentServer._converse(server, conn)
    server._send.assert_called_once()


def test_agent_failed_subscription_ack_releases_owner_and_registration():
    import cast_agent

    agent = cast_agent.Agent(clock=lambda: 100.0)
    conn = Mock()

    def broken_send(sock, reply):
        assert sock is conn and reply["ok"]
        assert not agent.lock._is_owned()
        assert len(agent.subscribers) == 1
        raise OSError("disconnected")

    server = SimpleNamespace(agent=agent, _send=Mock(side_effect=broken_send))
    with pytest.raises(OSError, match="disconnected"):
        cast_agent.AgentServer._subscribe(server, conn, None, 5)
    assert not agent.subscribers
    server._send.assert_called_once()


def test_cast_worker_reservation_normalises_uuid_and_refuses_competing_owner(tmp_path):
    import media_worker_reservation as reservations

    target = "12345678-1234-4234-8234-123456789abc"
    root = tmp_path / "reservations"
    first = reservations.reserve_cast_target(target, root=root)
    with pytest.raises(reservations.TargetReserved):
        reservations.reserve_cast_target(target.replace("-", "").upper(), root=root)
    assert not first.retire_after_verified_idle(lambda _: False)
    with pytest.raises(reservations.TargetReserved):
        reservations.reserve_cast_target(target, root=root)
    assert first.retire_after_verified_idle(lambda receipt: receipt == first.receipt)
    second = reservations.reserve_cast_target(target, root=root)
    assert first.receipt.worker != second.receipt.worker
    assert not first.retire_after_verified_idle(lambda _: True)
    with pytest.raises(reservations.TargetReserved):
        reservations.reserve_cast_target(target, root=root)
    assert second.retire_after_verified_idle(lambda _: True)


@pytest.mark.parametrize("target", ["", "TV", "192.0.2.1:8009", "../escape",
                                    "00000000-0000-0000-0000-000000000000"])
def test_cast_reservation_rejects_non_identity_target(tmp_path, target):
    import media_worker_reservation as reservations

    root = tmp_path / "reservations"
    with pytest.raises(ValueError):
        reservations.reserve_cast_target(target, root=root)
    assert not root.exists()


def test_cast_reservation_never_retires_corrupt_or_replaced_receipt(tmp_path):
    import media_worker_reservation as reservations

    root = tmp_path / "reservations"
    target = "12345678123442348234123456789abc"
    claim = reservations.reserve_cast_target(target, root=root)
    record = root / ("cast-" + target + ".json")
    verify = Mock(return_value=True)
    record.write_bytes(b"corrupt")
    assert not claim.retire_after_verified_idle(verify)
    verify.assert_not_called()
    with pytest.raises(reservations.TargetReserved):
        reservations.reserve_cast_target(target, root=root)
    assert record.read_bytes() == b"corrupt"


def test_real_scoped_port_requires_exact_reservation_and_only_one_port(tmp_path, monkeypatch):
    import cast_receiver_port as engine
    import media_worker_reservation as reservations
    import paths

    claim = reservations.reserve_cast_target("12345678123442348234123456789abc",
                                             root=tmp_path / "reservations")
    monkeypatch.setenv(paths.MEDIA_WORKER_ENV, claim.receipt.worker)
    monkeypatch.setattr(engine.streamer, "_MEDIA_WORKER", claim.receipt.worker)
    monkeypatch.setattr(engine.streamer, "ROOT", paths.hls_cache_dir())
    monkeypatch.setattr(engine, "_scoped_port_created", False)
    with pytest.raises(PermissionError, match="exact current reservation"):
        engine.CastReceiverPort("127.0.0.1:8009")
    monkeypatch.setattr(engine.streamer, "_MEDIA_WORKER", "b" * 32)
    with pytest.raises(PermissionError, match="exact current reservation"):
        engine.CastReceiverPort("127.0.0.1:8009", reservation=claim)
    monkeypatch.setattr(engine.streamer, "_MEDIA_WORKER", claim.receipt.worker)
    port = engine.CastReceiverPort("127.0.0.1:8009", reservation=claim)
    with pytest.raises(PermissionError, match="already owns"):
        engine.CastReceiverPort("127.0.0.1:8009", reservation=claim)
    assert claim.retire_after_verified_idle(lambda _: True)
    with pytest.raises(PermissionError, match="reservation changed"):
        port._require_reserved_target()

def test_real_worker_kernel_lock_owner_proof(tmp_path, monkeypatch):
    import os
    import sys
    import cast_owner_auth as auth
    import ipc_platform

    if not sys.platform.startswith("linux"):
        pytest.skip("Linux kernel flock evidence")
    profile, core = tmp_path / "owner.lock", tmp_path / "core.sock.lock"
    monkeypatch.setattr(auth.owner_arbitration, "owner_lock_path", lambda: profile)
    monkeypatch.setattr(auth.owner_arbitration, "core_lock_path", lambda: core)
    import psutil

    pid = os.getpid()
    # snapshot() refuses the caller's own pid by design; the locks are held
    # in-process here, so read the birth time directly.
    monkeypatch.setattr(
        auth.process_identity, "start_time",
        lambda candidate: psutil.Process(candidate).create_time())
    started = auth.process_identity.start_time(pid)
    assert started > 0
    assert auth.process_identity.snapshot(pid) is None  # never a cleanup candidate
    assert not auth.is_profile_core_owner(pid, started)
    first = ipc_platform.acquire_lock(profile)
    second = None
    try:
        assert not auth.is_profile_core_owner(pid, started)
        second = ipc_platform.acquire_lock(core)
        assert auth.is_profile_core_owner(pid, started)
        assert not auth.is_profile_core_owner(pid, started + 1)
        assert not auth.is_profile_core_owner(pid, float("nan"))
        ipc_platform.release_lock(second)
        second = None
        assert not auth.is_profile_core_owner(pid, started)
    finally:
        ipc_platform.release_lock(second)
        ipc_platform.release_lock(first)


def test_real_worker_owner_parser_rejects_waiters_shared_and_foreign_pid():
    import cast_owner_auth as auth

    raw = (b"1: FLOCK ADVISORY WRITE 42 08:01:123 0 EOF\n"
           b"2: -> FLOCK ADVISORY WRITE 42 08:01:456 0 EOF\n"
           b"3: FLOCK ADVISORY READ 42 08:01:789 0 EOF\n"
           b"4: FLOCK ADVISORY WRITE 43 08:01:111 0 EOF\n"
           b"5: POSIX ADVISORY WRITE 42 08:01:222 0 EOF\n")
    assert auth._owned_inodes(raw, 42) == {123}


def test_superblock_dev_uses_mountinfo_when_stat_dev_is_anonymous(tmp_path):
    """btrfs: stat() device != /proc device. Proof must not depend on either."""
    import os
    import sys

    import cast_owner_auth as auth
    import ipc_platform

    if not sys.platform.startswith("linux"):
        pytest.skip("Linux fdinfo evidence")
    lock = tmp_path / "x.lock"
    held = ipc_platform.acquire_lock(lock)
    try:
        ident = auth._lock_identity(lock)
        assert auth._holds_exclusive_locks(os.getpid(), {ident})
        # Same inode on a different (fake) device is not our file.
        assert not auth._holds_exclusive_locks(os.getpid(), {(ident[0] + 1, ident[1])})
        assert not auth._holds_exclusive_locks(os.getpid(), {(ident[0], ident[1] + 1)})
        # One held lock plus one not held: all-or-nothing, single pass.
        assert not auth._holds_exclusive_locks(
            os.getpid(), {ident, (ident[0], ident[1] + 1)})
        assert auth._holds_exclusive_locks(os.getpid(), {ident})
    finally:
        ipc_platform.release_lock(held)
    assert not auth._holds_exclusive_locks(os.getpid(), {ident})


@pytest.mark.parametrize("app_id,session_id,changed", [
    ("app-a", "session-a", False),
    ("app-b", "session-a", True),
    ("app-a", "session-b", True),
    ("app-b", "session-b", True),
])
def test_kept_observer_fences_receiver_session_before_using_cached_media(app_id, session_id, changed):
    import time
    from castctl import _StatusMirror, _MEDIA_NAMESPACE

    media = SimpleNamespace(player_state="PLAYING", media_session_id=1,
                            current_time=42.0, duration=600.0, content_id="old",
                            media_metadata={"title": "Old film"}, supported_media_commands=3)
    cc = SimpleNamespace(wait=lambda **kwargs: None,
                         status=SimpleNamespace(app_id="app-a", session_id="session-a"),
                         media_controller=SimpleNamespace(status=media))
    calls = []

    def update_status(*, callback_function):
        calls.append("status")
        cc.status = SimpleNamespace(app_id=app_id, session_id=session_id)
        callback_function()

    cc.socket_client = SimpleNamespace(
        app_namespaces=[_MEDIA_NAMESPACE],
        receiver_controller=SimpleNamespace(update_status=update_status))
    first = _StatusMirror._observe(cc, time.monotonic() + 1, reused=False)
    assert first["content_id"] == "old"
    result = _StatusMirror._observe(cc, time.monotonic() + 1, reused=True)
    assert calls == ["status"]
    if changed:
        # None is the existing signal for bounded connection replacement.
        assert result is None
        fresh = SimpleNamespace(wait=cc.wait, status=cc.status,
                                media_controller=SimpleNamespace(status=SimpleNamespace(
                                    player_state="PAUSED", media_session_id=2, content_id="new",
                                    media_metadata={"title": "New film"})),
                                socket_client=cc.socket_client)
        result = _StatusMirror._observe(fresh, time.monotonic() + 1, reused=False)
        assert result["content_id"] == "new" and result["title"] == "New film"
        assert result["receiver_session_id"] == session_id
    else:
        assert result["content_id"] == "old" and result["title"] == "Old film"
        assert result["current_time"] == 42.0

def test_mixed_restart_scope_does_not_forget_deferred_cast(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "setup"))
    import service_restart_scope as scope

    roots = {service: (f"src/{service}.py",) for service in scope.SERVICES}
    edges = {root[0]: () for root in roots.values()}
    a = {path: {"size": 1, "sha256": "a" * 64} for path in edges}
    b = {**a, "src/cast-agent.py": {"size": 1, "sha256": "b" * 64}}
    c = {**b, "src/portal.py": {"size": 1, "sha256": "c" * 64}}

    def view(files):
        signatures = {p: (e["size"], e["sha256"]) for p, e in files.items()}
        return scope.DependencyView(scope.manifest_digest(signatures), roots, edges)

    loaded = {service: scope.LoadedBaseline(b, view(b), lambda _: None)
              for service in scope.SERVICES}
    loaded["cast-agent"] = scope.LoadedBaseline(a, view(a), lambda _: None)
    result = scope.plan_loaded(loaded, c, new_view=view(c), read_new=lambda _: None)
    assert result == scope.MixedServicePlan(("portal", "cast-agent"), ())
    loaded["portal"] = scope.LoadedBaseline(c, view(c), lambda _: None)
    result = scope.plan_loaded(loaded, c, new_view=view(c), read_new=lambda _: None)
    assert result == scope.MixedServicePlan(("cast-agent",), ())


def test_mixed_restart_plan_keeps_busy_cast_pinned_without_stalling_portal(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "setup"))
    import restart_plan as planner
    import service_restart_scope as scope

    gens = {"portal": 7, "cast-agent": 3}
    pending = scope.MixedServicePlan(("portal", "cast-agent"), ("mesh",))
    for idle in (False, None):
        result = planner.build_mixed(pending, gens, casting_idle=idle)
        assert result.steps == (planner.RestartStep("portal", 7, 8),)
        assert result.deferred == (planner.DeferredStep("mesh", "scope_unproven"),
                                   planner.DeferredStep("cast-agent", "casting_not_idle"))
        assert gens == {"portal": 7, "cast-agent": 3}
    after = planner.build_mixed(scope.MixedServicePlan(("cast-agent",), ()),
                                {"portal": 8, "cast-agent": 3}, casting_idle=True)
    assert after.steps == (planner.RestartStep("cast-agent", 3, 4),)
    assert after.deferred == ()



def test_prepared_restart_is_bound_to_exact_service_and_cast_role(monkeypatch):
    from dataclasses import replace
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "setup"))
    import service_restart_scope as scope
    import upgrade_service_plan as upgrade

    assert upgrade.RESTART_SERVICES == set(scope.SERVICES)
    sha = "a" * 40
    handoff = upgrade.MediaHandoff(sha, "1", "mesh", "epoch", "worker")
    ready = upgrade.MediaReady(handoff, True, 10, 30, 20)
    step = upgrade.ServiceStep(sha, "control", True, True, True, False, True,
                               True, service="mesh")

    def admit(candidate, request=handoff, receipt=ready):
        return upgrade.admit_prepared_service(candidate, expected=request,
                                               ack=receipt, now=11, handoff_budget_s=5)

    assert admit(step).allowed
    assert not admit(replace(step, service="portal")).allowed
    assert not admit(replace(step, service=None)).allowed
    cast = replace(handoff, service="cast-agent")
    cast_ready = replace(ready, handoff=cast)
    assert not admit(replace(step, service="cast-agent"), cast, cast_ready).allowed
    assert not admit(replace(step, service="cast-agent", role="casting"),
                     cast, cast_ready).allowed



def test_core_cleanup_never_signals_helper_with_unknown_namespace(monkeypatch, tmp_path):
    import startup_cleanup as cleanup

    monkeypatch.setattr(cleanup.platform, "system", lambda: "Linux")
    worker = cleanup.Process(400, "encoder", 1, ("ffmpeg",), scope_known=False)
    monkeypatch.setattr(cleanup, "discover", lambda _: [worker])
    monkeypatch.setattr(cleanup, "_stop_orphans", lambda *a: pytest.fail("unknown worker signalled"))
    monkeypatch.setattr(cleanup.streamer, "load_session", lambda: pytest.fail("unknown media touched"))
    report = cleanup.cleanup_before_window(keep_streaming=False, temp_root=tmp_path)
    assert report.preserved == report.unresolved == [400]
    assert report.stopped == [] and report.files_removed == 0
