"""Cast agent slice 2 (#4038, design #3989): the real agent process with fake receivers.

Every test talks to a spawned ``python -m cast_agent`` over its private Unix socket with
the slice-1 protocol, in a throwaway HOME/XDG sandbox. No real receiver, no daemon.
Pinned owner rulings: a client disconnect (even SIGKILL) never ends a cast; the agent
advances its own Up Next copy; drain refuses new work and never stops a live cast.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

import pytest

import cast_agent
import cast_agent_protocol as proto

psutil = pytest.importorskip("psutil")
pytestmark = pytest.mark.skipif(os.name == "nt", reason="Unix-socket client; Windows token "
                                "transport is UNVERIFIED in slice 2")

ROOT = Path(__file__).resolve().parents[1]
FLAG = {cast_agent.FLAG_ENV: "1"}


def _wait(predicate, timeout=5.0, step=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    return predicate()


class Agent:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="sca-", dir="/tmp"))
        for name in ("home", "run", "state"):
            (self.root / name).mkdir(mode=0o700)
        self.socket = self.root / "run" / "agent.sock"
        self.state = self.root / "state"
        self.proc: subprocess.Popen | None = None

    def env(self, flag: bool = True) -> dict[str, str]:
        keep = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL")}
        env = {**keep, "HOME": str(self.root / "home"), "XDG_RUNTIME_DIR": str(self.root / "run"),
               "XDG_STATE_HOME": str(self.root / "state"), "XDG_CONFIG_HOME": str(self.root / "home"),
               "XDG_CACHE_HOME": str(self.root / "home"), "PYTHONPATH": str(ROOT / "src")}
        return {**env, **FLAG} if flag else env

    def spawn(self, flag: bool = True) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-m", "cast_agent", "--socket", str(self.socket),
             "--state-dir", str(self.state)], cwd=str(ROOT), env=self.env(flag),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def start(self) -> "Agent":
        self.proc = self.spawn()
        assert _wait(self.socket.is_socket), self.proc.stderr.read() if self.proc.poll() else ""
        return self

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(5)
        shutil.rmtree(self.root, ignore_errors=True)


@pytest.fixture
def agent():
    sandbox = Agent().start()
    yield sandbox
    sandbox.close()


class Client:
    def __init__(self, path: Path) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(str(path))
        self.buf = b""
        self.rid = 0
        self.ops = 0

    def send_raw(self, data: bytes) -> None:
        self.sock.sendall(data)

    def read(self) -> dict | None:
        while b"\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                return None
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return proto.decode(line)

    def call(self, cmd: str, args: dict | None = None) -> dict:
        self.rid += 1
        args = dict(args or {})
        if cmd in proto.MUTATING and "op_id" not in args:
            self.ops += 1
            args["op_id"] = f"op-{id(self)}-{self.ops}"
        self.send_raw(proto.encode(proto.request(cmd, args, self.rid)))
        reply = proto.parse_reply(self.read())
        assert reply["id"] == self.rid
        return reply

    def result(self, cmd: str, args: dict | None = None):
        reply = self.call(cmd, args)
        assert reply["ok"], reply
        return reply["result"]

    def hello(self) -> dict:
        me = psutil.Process()
        return proto.parse_hello_result(self.result(
            "hello", {"proto_max": 1, "client_pid": me.pid, "client_start": me.create_time()}))

    def close(self) -> None:
        self.sock.close()


def _connect(agent: Agent) -> Client:
    client = Client(agent.socket)
    client.hello()
    return client


def _play(client: Client, name: str = "tv", duration: float = 600.0, rate: float = 1.0) -> str:
    sid = client.result("open", {"receiver": f"fake:{name}", "cfg": {"rate": rate}})["session"]
    client.result("load", {"session": sid, "media": "/media/a.mkv",
                           "options": {"duration": duration}})
    return sid


def test_flag_off_refuses_to_serve():
    sandbox = Agent()
    try:
        proc = sandbox.spawn(flag=False)
        assert proc.wait(10) == cast_agent.EXIT_FLAG_OFF
        assert not sandbox.socket.exists()
    finally:
        sandbox.close()


def test_hello_sessions_status_round_trip(agent):
    client = Client(agent.socket)
    hello = client.hello()
    assert hello["proto"] == 1 and hello["agent_pid"] == agent.proc.pid
    assert client.result("sessions") == {"sessions": [], "seq": hello["seq"]}
    sid = _play(client)
    status = proto.parse_session(client.result("status", {"session": sid}))
    assert status["state"] == "playing" and status["generation"] == 1
    assert status["stream_url"].startswith("fake://tv/")
    listed = client.result("sessions")["sessions"]
    assert [proto.parse_session(s)["session"] for s in listed] == [sid]
    assert client.call("status", {"session": "nope"})["error"]["code"] == "unknown_session"
    # A replayed op_id returns the first reply and does not load again.
    args = {"op_id": "same", "session": sid, "media": "/media/b.mkv"}
    first = client.result("load", args)
    assert client.result("load", args) == first
    assert client.result("status", {"session": sid})["receiver_calls"] == ["load", "load"]
    ready = proto.parse_ready(client.result("prepare", {"handoff": {
        "candidate_sha": "a" * 40, "operation": "op1", "service": "smoothcast-core",
        "media_epoch": "e1", "worker_instance": "w1"}}))
    assert ready["ready"] is True and ready["expires_at"] > ready["sampled_at"]
    assert client.result("handoff_done", {"operation": "op1"})["known"] is True
    client.close()


def test_daemon_sigkill_mid_cast_keeps_fake_playing(agent):
    daemon = subprocess.Popen([sys.executable, "-c", f"""
import sys, time, psutil
sys.path.insert(0, {str(ROOT / 'tests')!r})
from test_cast_agent import Client, _play
from pathlib import Path
c = Client(Path({str(agent.socket)!r})); c.hello()
sid = _play(c)
c.result("subscribe")
print(sid, flush=True)
time.sleep(60)
"""], cwd=str(ROOT), env={**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(ROOT / "src"), *(p for p in sys.path if p)])},  # the helper imports this module, so it needs pytest too
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        sid = daemon.stdout.readline().strip()
        assert sid, daemon.stderr.read()
        before = Client(agent.socket)
        before.hello()
        url = before.result("status", {"session": sid})["stream_url"]
        before.close()
        time.sleep(0.3)
        daemon.send_signal(signal.SIGKILL)
        daemon.wait(5)
        time.sleep(1.0)
        after = _connect(agent)  # the "new daemon" reattaches
        status = after.result("status", {"session": sid})
        assert status["state"] == "playing" and status["position"] >= 1.0
        assert status["generation"] == 1 and status["stream_url"] == url
        assert status["receiver_calls"] == ["load"]  # no STOP and no new LOAD reached it
        names = [e["event"] for e in after.result("events_since", {"seq": 0})["events"]]
        assert "ended" not in names
        after.close()
    finally:
        if daemon.poll() is None:
            daemon.kill()
        daemon.wait(5)


def test_up_next_advances_alone_while_no_client_is_connected(agent):
    client = _connect(agent)
    sid = _play(client, duration=0.3)
    up_next = {"revision": 7, "items": [
        {"item_id": "a", "media": "/media/a2.mkv", "options": {"duration": 0.3}},
        {"item_id": "b", "media": "/media/b.mkv", "options": {"duration": 0.3}}]}
    assert client.result("set_up_next", {"session": sid, "up_next": up_next})["applied"]
    stale = {"revision": 6, "items": []}
    assert not client.result("set_up_next", {"session": sid, "up_next": stale})["applied"]
    client.close()
    journal = agent.state / "cast-agent.journal"  # watched from disk: no client is connected meanwhile
    # Wait for the cast to play out, not a fixed 1.5 s: two 0.3 s casts overran that on a loaded host.
    assert _wait(lambda: journal.exists() and "up_next_empty" in journal.read_text(),
                 timeout=30.0, step=0.05), "the queued casts never played out"
    client = _connect(agent)
    status = client.result("status", {"session": sid})
    assert status["state"] == "ended" and status["ended_reason"] == "up_next_empty"
    assert status["generation"] == 3 and status["media"] == "/media/b.mkv"
    assert status["item_id"] == "b" and status["up_next"]["items"] == []
    assert "stop" not in status["receiver_calls"]
    events = [proto.parse_event(e) for e in client.result("events_since", {"seq": 0})["events"]]
    advanced = [e["data"] for e in events if e["event"] == "advanced"]
    assert advanced == [{"session": sid, "item_id": "a", "revision": 7, "generation": 2},
                        {"session": sid, "item_id": "b", "revision": 7, "generation": 3}]
    assert [e["event"] for e in events][-2:] == ["finished", "ended"]
    client.close()


def test_subscriber_sees_advanced_live_and_resumes_with_since(agent):
    client = _connect(agent)
    sid = _play(client, duration=0.4)
    client.result("set_up_next", {"session": sid, "up_next": {"revision": 1, "items": [
        {"item_id": "x", "media": "/media/x.mkv", "options": {"duration": 60}}]}})
    sub = _connect(agent)
    assert "seq" in sub.result("subscribe", {"since": 0})
    seen = []
    while "advanced" not in seen:
        seen.append(proto.parse_event(sub.read())["event"])
    assert "loaded" in seen and "finished" in seen
    sub.close()
    client.close()


def test_drain_refuses_new_work_and_never_stops_a_live_cast(agent):
    client = _connect(agent)
    sid = _play(client, name="one")
    assert client.result("drain", {"deadline": 0.0})["live"] == 1
    assert client.call("open", {"receiver": "fake:two"})["error"]["code"] == "draining"
    assert client.call("load", {"session": sid, "media": "/m"})["error"]["code"] == "draining"
    client.result("pause", {"session": sid})
    client.result("resume", {"session": sid})
    assert client.result("exit_when_idle")["draining"] is True
    time.sleep(0.6)  # past the deadline and the exit grace: still casting, still alive
    assert agent.proc.poll() is None
    assert client.result("status", {"session": sid})["state"] == "playing"
    client.result("stop", {"session": sid, "send_stop": True})
    client.close()
    assert agent.proc.wait(5) == 0
    journal = (agent.state / "cast-agent.journal").read_text().splitlines()
    reasons = [json.loads(line)["data"].get("reason") for line in journal]
    assert reasons.count("stopped") == 1 and "agent_stopped" not in reasons


def test_sigterm_ends_live_cast_as_agent_stopped(agent):
    client = _connect(agent)
    _play(client)
    client.close()
    agent.proc.send_signal(signal.SIGTERM)
    assert agent.proc.wait(5) == 0
    journal = (agent.state / "cast-agent.journal").read_text()
    assert '"reason":"agent_stopped"' in journal
    beat = json.loads((agent.state / "cast-agent.heartbeat").read_text())
    assert beat["pid"] == agent.proc.pid


def test_exit_when_idle_lets_the_cast_play_out_then_exits_zero_without_a_stop(agent):
    client = _connect(agent)
    # A long cast and an explicit seek to its last instant replace a short cast raced
    # against a sleep: the cast cannot end by itself on a slow host, so "still alive
    # mid-cast" is a state check, not a timing bet. Seeking is playback, not a stop.
    sid = _play(client, duration=600.0)
    assert client.result("exit_when_idle") == {"draining": True, "live": 1}
    assert agent.proc.poll() is None  # mid-cast: the update waits, playback is untouched
    status = client.result("status", {"session": sid})
    assert status["state"] == "playing" and status["receiver_calls"] == ["load"]
    client.result("seek", {"session": sid, "position": 599.7})  # the cast now plays out on its own
    client.close()
    assert agent.proc.wait(10) == 0
    events = [json.loads(line) for line in (agent.state / "cast-agent.journal").read_text().splitlines()]
    assert [e["event"] for e in events] == ["loaded", "draining", "finished", "ended"]
    assert events[-1]["data"]["reason"] == "finished"  # never "stopped" or "agent_stopped"


def test_heartbeat_reports_live_and_draining_state_in_a_private_file(agent):
    path = agent.state / "cast-agent.heartbeat"

    def beat():
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    assert _wait(lambda: (beat() or {}).get("live") == 0)
    assert (path.stat().st_mode & 0o777) == 0o600
    client = _connect(agent)
    _play(client)
    client.result("drain")
    seen = _wait(lambda: (b := beat()) and b["live"] == 1 and b["draining"] and b)
    assert seen and seen["pid"] == agent.proc.pid and abs(seen["beat"] - time.time()) < 5
    client.close()


def test_second_agent_on_the_same_socket_refuses(agent):
    second = agent.spawn()
    assert second.wait(10) == cast_agent.EXIT_ALREADY_RUNNING
    assert _connect(agent).hello()["agent_pid"] == agent.proc.pid


def _first_error(agent: Agent, payload: bytes, *, hello: bool = True) -> tuple[str, bool]:
    client = Client(agent.socket)
    if hello:
        client.hello()
    client.send_raw(payload)
    reply = proto.parse_reply(client.read())
    try:
        closed = client.read() is None
    except socket.timeout:
        closed = False
    client.close()
    return reply["error"]["code"], closed


def test_malformed_messages_are_rejected_and_the_agent_keeps_serving(agent):
    assert _first_error(agent, b"not json\n") == ("bad_request", True)
    assert _first_error(agent, b"[1]\n") == ("bad_request", True)
    assert _first_error(agent, b"x" * (proto.MAX_MESSAGE_BYTES + 10) + b"\n") == ("bad_request", True)
    assert _first_error(agent, b'{"v":2,"id":1,"cmd":"sessions","args":{}}\n')[0] == "unsupported_version"
    assert _first_error(agent, b'{"v":1,"id":1,"cmd":"sessions","args":{}}\n',
                        hello=False) == ("unauthorized", True)
    me = psutil.Process()
    forged = proto.encode(proto.request("hello", {"proto_max": 1, "client_pid": me.pid,
                                                  "client_start": me.create_time() - 100}))
    assert _first_error(agent, forged, hello=False) == ("unauthorized", True)
    client = _connect(agent)
    client.send_raw(b'{"v":1,"id":5,"cmd":"teleport","args":{}}\n')
    assert proto.parse_reply(client.read())["error"]["code"] == "unknown_command"
    assert client.call("open", {"receiver": "cast:Living Room"})["error"]["code"] == "bad_arguments"
    sid = client.result("open", {"receiver": "fake:tv"})["session"]
    bad = {"revision": 1, "items": [{"item_id": "a", "media": "m"}] * 2}
    for cmd, args in (("seek", {"op_id": "s", "session": sid, "position": "x"}),
                      ("set_up_next", {"op_id": "dup", "session": sid, "up_next": bad})):
        client.send_raw(json.dumps({"v": 1, "id": 99, "cmd": cmd, "args": args}).encode() + b"\n")
        assert proto.parse_reply(client.read())["error"]["code"] == "bad_arguments"
    assert client.result("sessions")["sessions"][0]["session"] == sid  # still serving
    client.close()


def test_bounded_clients_ring_and_memory(agent):
    idle = [_connect(agent) for _ in range(cast_agent.MAX_CLIENTS)]
    extra = Client(agent.socket)
    assert proto.parse_reply(extra.read())["error"]["code"] == "busy"
    extra.close()
    for client in idle[1:]:
        client.close()
    client = idle[0]
    sid = _play(client)
    for _ in range(proto.EVENT_RING // 2 + 10):
        client.result("pause", {"session": sid})
        client.result("resume", {"session": sid})
    page = client.result("events_since", {"seq": 0})
    assert page["resync"] is True and len(page["events"]) <= proto.EVENT_RING
    assert len(proto.encode(proto.ok(page, 1))) <= proto.MAX_MESSAGE_BYTES
    assert client.call("open", {"receiver": "fake:b"})["ok"]
    assert client.call("open", {"receiver": "fake:c"})["error"]["code"] == "busy"
    rss = psutil.Process(agent.proc.pid).memory_info().rss
    assert rss < 120 * 1024 * 1024, rss  # docs/CAST_AGENT.md section 4 target
    client.close()


def test_in_process_bounds_subscriber_ops_and_journal(tmp_path):
    sub = cast_agent.Subscriber()
    for seq in range(1, proto.EVENT_RING + 2):
        sub.push(proto.event("paused", seq, {"session": "s"}))
    for seq in range(1, 50):
        sub.push(proto.event("sample", seq, {"session": "s", "position": float(seq)}))
    batch, overflow = sub.take(0)
    assert overflow and [m["data"]["position"] for m in batch] == [49.0]  # latest wins
    journal = cast_agent.Journal(tmp_path / "j", max_bytes=2000)
    engine = cast_agent.Agent(journal=journal)
    sid = engine.handle("open", {"op_id": "o", "receiver": "fake:tv"})["result"]["session"]
    for n in range(cast_agent.OP_CACHE + 50):
        assert engine.handle("set_muted", {"op_id": f"m{n}", "session": sid, "muted": True})["ok"]
    assert len(engine.ops) == cast_agent.OP_CACHE
    for _ in range(100):
        engine.emit("paused", {"session": sid})
    assert (tmp_path / "j").stat().st_size <= 2000
    assert (tmp_path / "j.1").stat().st_size <= 2000


def test_journal_rotation_goes_through_store_and_a_failed_rename_loses_nothing(tmp_path, monkeypatch):
    path = tmp_path / "j"
    journal = cast_agent.Journal(path, max_bytes=20)
    journal.append(b"0123456789\n")
    journal.append(b"abcdefghi\n")
    rotated_to = []

    def refuse(src, dst):
        rotated_to.append((Path(src), Path(dst)))
        raise OSError("rename refused")

    monkeypatch.setattr(cast_agent.store, "move_file", refuse)
    before = path.read_bytes()
    journal.append(b"xxxxxxxxxxxxxxxxxxxx\n")           # forces a rotation attempt
    assert rotated_to == [(path, tmp_path / "j.1")]
    assert path.read_bytes() == before                    # the live journal is untouched
    assert journal.errors == 1                            # counted, never fatal


def test_production_observer_reattaches_without_mutating_agent_sessions(agent):
    from cast_agent_client import observe_sessions

    client = _connect(agent)
    sid = _play(client)
    before = client.result("status", {"session": sid})
    client.close()
    first = observe_sessions(agent.socket)
    second = observe_sessions(agent.socket)
    assert first["agent"]["agent_pid"] == second["agent"]["agent_pid"] == agent.proc.pid
    assert first["agent"]["started_at"] == second["agent"]["started_at"]
    assert second["seq"] >= first["seq"]
    for observed in (first, second):
        row, = observed["sessions"]
        assert row["session"] == sid and row["state"] == "playing"
        assert row["generation"] == before["generation"] and row["stream_url"] == before["stream_url"]
        assert row["position"] >= before["position"]
    client = _connect(agent)
    assert client.result("status", {"session": sid})["receiver_calls"] == ["load"]
    client.result("pause", {"session": sid})
    paused = observe_sessions(agent.socket)["sessions"][0]
    assert paused["state"] == "paused" and paused["generation"] == before["generation"]
    assert observe_sessions(agent.socket)["sessions"][0]["position"] == paused["position"]
    assert client.result("status", {"session": sid})["receiver_calls"] == ["load", "pause"]
    client.close()


def test_instance_bound_command_transport_survives_client_reconnect(agent):
    from cast_agent_client import AgentCommandRefused, AgentUnavailable, observe_sessions, session_command

    observed = observe_sessions(agent.socket)["agent"]

    def call(command, **args):
        return session_command(command, args, expected_agent=observed, path=agent.socket)

    sid = call("open", receiver="fake:transport", op_id="transport-open")["session"]
    first = call("load", session=sid, media="/media/fixture.mp4", op_id="transport-load")
    assert call("load", session=sid, media="/media/fixture.mp4", op_id="transport-load") == first
    with pytest.raises(AgentCommandRefused) as rejected:
        call("load", session=sid, media="/media/other.mp4", op_id="transport-load")
    assert rejected.value.code == "bad_arguments"
    for stale in ({**observed, "started_at": observed["started_at"] + 1},
                  {**observed, "agent_pid": observed["agent_pid"] + 1},
                  {**observed, "seq": (1 << 63) - 1}):
        with pytest.raises(AgentUnavailable, match="instance changed"):
            session_command("stop", {"session": sid, "send_stop": True, "op_id": "stale-stop"},
                            expected_agent=stale, path=agent.socket)
    inspector = _connect(agent)
    try:
        status = inspector.result("status", {"session": sid})
        assert status["state"] == "playing"
        assert status["generation"] == first["generation"]
        assert status["stream_url"] == first["stream_url"]
        assert status["receiver_calls"] == ["load"]
        assert call("pause", session=sid, op_id="transport-pause")["state"] == "paused"
        assert call("resume", session=sid, op_id="transport-resume")["state"] == "playing"
    finally:
        inspector.close()

def test_generation_fenced_transport_rejects_stale_stop_after_new_load(agent):
    from cast_agent_client import AgentCommandRefused, observe_sessions, session_command

    observed = observe_sessions(agent.socket)["agent"]
    assert observed["generation_fence"] is True
    def call(command, **args):
        return session_command(command, args, expected_agent=observed, path=agent.socket)

    sid = call("open", receiver="fake:generation", op_id="generation-open")["session"]
    call("load", session=sid, media="/media/first.mkv", expected_generation=0, op_id="first")
    current = call("load", session=sid, media="/media/second.mkv", expected_generation=1, op_id="second")
    with pytest.raises(AgentCommandRefused) as rejected:
        call("stop", session=sid, send_stop=True, expected_generation=1, op_id="old-stop")
    assert rejected.value.code == "bad_arguments"
    inspector = _connect(agent)
    try:
        status = inspector.result("status", {"session": sid})
        assert status["generation"] == 2 and status["stream_url"] == current["stream_url"]
        assert status["state"] == "playing" and status["receiver_calls"] == ["load", "load"]
        assert call("pause", session=sid, expected_generation=2, op_id="current-pause")["state"] == "paused"
    finally:
        inspector.close()


def test_receiver_port_adapter_keeps_independent_session_across_reattach(agent):
    from cast_agent_client import observe_sessions, session_command
    from cast_agent_port import AgentReceiverPort

    observed = observe_sessions(agent.socket)
    sid = session_command("open", {"receiver": "fake:adapter", "op_id": "adapter-open"},
                          expected_agent=observed["agent"], path=agent.socket)["session"]
    port = AgentReceiverPort(observe_sessions(agent.socket), sid, path=agent.socket)
    assert port.load("/media/adapter.mkv", start=10.0)
    assert port.pause()
    assert port.seek(30.0)
    assert port.position() == 30.0
    port.close()
    assert not port.resume()
    after = observe_sessions(agent.socket)
    row, = after["sessions"]
    assert row["state"] == "paused" and row["generation"] == 1
    replacement = AgentReceiverPort(after, sid, path=agent.socket)
    assert replacement.resume()
    assert replacement.set_muted(True)
    assert replacement.audio()["muted"] is True
    inspector = _connect(agent)
    try:
        status = inspector.result("status", {"session": sid})
        assert status["stream_url"] == row["stream_url"]
        assert status["receiver_calls"] == ["load", "pause", "seek", "resume", "set_muted"]
        assert replacement.stop()
        assert inspector.result("status", {"session": sid})["receiver_calls"][-1] == "stop"
    finally:
        inspector.close()


def test_receiver_port_refuses_delayed_stop_after_external_generation_change(agent):
    from cast_agent_client import observe_sessions, session_command
    from cast_agent_port import AgentReceiverPort

    inspector = _connect(agent)
    try:
        sid = _play(inspector)
        observed = observe_sessions(agent.socket)
        port = AgentReceiverPort(observed, sid, path=agent.socket)
        session_command("load", {"session": sid, "media": "/media/new.mkv", "op_id": "new-load",
                                 "expected_generation": 1},
                        expected_agent=observed["agent"], path=agent.socket)
        assert not port.stop() and port.uncertain
        assert not port.pause()
        status = inspector.result("status", {"session": sid})
        assert status["generation"] == 2 and status["state"] == "playing"
        assert status["receiver_calls"] == ["load", "load"]
    finally:
        inspector.close()


def test_receiver_port_does_not_adopt_replacement_agent_instance(agent):
    from cast_agent_client import AgentUnavailable, observe_sessions, session_command
    from cast_agent_port import AgentReceiverPort

    observed = observe_sessions(agent.socket)
    sid = session_command("open", {"receiver": "fake:replace", "op_id": "replace-open"},
                          expected_agent=observed["agent"], path=agent.socket)["session"]
    port = AgentReceiverPort(observe_sessions(agent.socket), sid, path=agent.socket)
    assert port.load("/media/before.mkv")
    agent.proc.kill()
    agent.proc.wait(5)
    agent.socket.unlink(missing_ok=True)
    agent.proc = agent.spawn()
    assert _wait(agent.socket.is_socket)
    # A new agent instance may reuse the socket path and even a session id;
    # the old binding must freeze rather than adopt it.
    assert not port.pause() and port.uncertain
    assert not port.resume()
    fresh = observe_sessions(agent.socket)
    assert all(row["generation"] == 0 for row in fresh["sessions"])
    with pytest.raises(AgentUnavailable):
        AgentReceiverPort(fresh, sid, path=agent.socket)


def test_cast_worker_reservation_survives_abrupt_process_exit(tmp_path):
    import media_worker_reservation as reservations

    target = "12345678123442348234123456789abc"
    root = tmp_path / "reservations"
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    code = (
        "import os, sys; from pathlib import Path; "
        "from media_worker_reservation import reserve_cast_target; "
        "claim = reserve_cast_target(sys.argv[1], root=Path(sys.argv[2])); "
        "print(claim.receipt.worker, flush=True); os._exit(0)"
    )
    result = subprocess.run([sys.executable, "-c", code, target, str(root)],
                            env=env, check=True, capture_output=True, text=True, timeout=15)
    worker = result.stdout.strip().splitlines()[-1]
    assert len(worker) == 32
    record = root / ("cast-" + target + ".json")
    before = record.read_bytes()
    assert json.loads(before)["worker"] == worker
    with pytest.raises(reservations.TargetReserved):
        reservations.reserve_cast_target(target, root=root)
    assert record.read_bytes() == before
    other = reservations.reserve_cast_target("22345678123442348234123456789abc", root=root)
    assert other.retire_after_verified_idle(lambda _: True)


def test_concurrent_cast_reservations_have_one_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import media_worker_reservation as reservations

    root = tmp_path / "reservations"
    target = "12345678123442348234123456789abc"
    barrier = Barrier(8)

    def claim(_):
        barrier.wait(timeout=5)
        try:
            return reservations.reserve_cast_target(target, root=root)
        except reservations.TargetReserved:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        winners = [result for result in pool.map(claim, range(8)) if result is not None]
    assert len(winners) == 1
    assert winners[0].retire_after_verified_idle(lambda _: True)


def test_reconcile_orphan_requires_verified_foreign_receipt(tmp_path):
    import media_worker_reservation as reservations

    root = tmp_path / "reservations"
    target = "12345678123442348234123456789abc"
    record = root / ("cast-" + target + ".json")
    claim = reservations.reserve_cast_target(target, root=root)
    assert not reservations.reconcile_orphan(target, lambda _: True, root=root)  # own pid
    receipt = reservations.Receipt(target, "a" * 32, os.getpid() + 1)
    record.write_bytes(receipt.encode())
    seen = []
    assert not reservations.reconcile_orphan(target, lambda r: seen.append(r) or False, root=root)
    assert not reservations.reconcile_orphan(target, lambda _: None, root=root)
    assert seen == [receipt] and record.exists()
    assert reservations.reconcile_orphan(target.upper(), lambda _: True, root=root)
    assert not record.exists()
    record.write_bytes(b"junk")
    assert not reservations.reconcile_orphan(target, lambda _: True, root=root)
    assert claim is not None
