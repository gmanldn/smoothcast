"""Real worker orchestration against a simulated port, never real hardware."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

import cast_agent
from cast_real_worker import RealWorker, create_worker, REAL_FLAG

TARGET = "12345678123442348234123456789abc"
URL = "http://127.0.0.1:8767/movie-123.m3u8"


class Port:
    def __init__(self):
        self.calls = []
        self.info = {}
        self._session = None

    def _require_reserved_target(self):
        return None

    def load(self, media, start):
        self.calls.append("load")
        self.info = {"content_id": URL, "receiver_session_id": "app",
                     "media_session_id": 7, "player_state": "PLAYING"}
        self._session = SimpleNamespace(state=SimpleNamespace(mode="transcode", stream_url=URL),
                                        receiver_ready_info=dict(self.info))
        return True

    def external_info(self):
        return dict(self.info)

    def observe(self, info, active):
        assert active

    def position(self):
        return 10.0

    def duration(self):
        return 120.0

    def pause(self):
        self.calls.append("pause")
        self.info["player_state"] = "PAUSED"
        return True

    def resume(self):
        self.calls.append("resume")
        self.info["player_state"] = "PLAYING"
        return True

    def stop(self):
        self.calls.append("stop")
        self.info["player_state"] = "IDLE"
        return True


def call(agent, command, operation, generation, **args):
    return agent.handle(command, {"session": "s1", "op_id": operation,
                                   "expected_generation": generation, **args})


def test_real_worker_load_controls_and_exact_receipt_replay(tmp_path):
    file = tmp_path / "film.mp4"
    file.write_bytes(b"fixture")
    port = Port()
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    load = call(agent, "load", "load", 0, media=str(file))
    assert load["result"] == {"generation": 1, "stream_url": URL}
    assert call(agent, "load", "load", 0, media=str(file)) == load
    assert call(agent, "pause", "pause", 1)["result"]["state"] == "paused"
    assert call(agent, "resume", "resume", 1)["result"]["state"] == "playing"
    assert not call(agent, "stop", "stale-stop", 0, send_stop=True)["ok"]
    assert call(agent, "stop", "stop", 1, send_stop=True)["result"]["state"] == "ended"
    assert port.calls == ["load", "pause", "resume", "stop"]


def test_real_worker_rejects_same_url_with_changed_media_session(tmp_path):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    assert call(agent, "load", "load", 0, media=str(file))["ok"]
    port.info["media_session_id"] = 8
    assert not call(agent, "stop", "stop", 1, send_stop=True)["ok"]
    assert not agent.handle("sessions", {})["ok"]
    assert port.calls == ["load"]


def test_real_worker_refuses_unknown_load_outcome_and_does_not_retry(tmp_path, monkeypatch):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    monkeypatch.setattr(port, "load", lambda *args: port.calls.append("load") or False)
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    assert not call(agent, "load", "load", 0, media=str(file))["ok"]
    assert not call(agent, "load", "retry", 0, media=str(file))["ok"]
    assert not agent.handle("sessions", {})["ok"]
    assert port.calls == ["load"]


@pytest.mark.parametrize("start", [-1, True, "5", None])
def test_real_worker_refuses_non_finite_or_non_numeric_start_without_effect(tmp_path, start):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    reply = call(agent, "load", "load", 0, media=str(file), start=start)
    assert reply["error"]["code"] in {"bad_arguments", "busy"} and not reply["ok"]
    assert port.calls == []
    assert call(agent, "load", "ok", 0, media=str(file))["ok"]


def test_real_worker_load_does_not_hold_agent_owner_lock(tmp_path, monkeypatch):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    entered, release = threading.Event(), threading.Event()
    load = port.load

    def blocked(*args):
        entered.set()
        assert release.wait(5)
        return load(*args)

    monkeypatch.setattr(port, "load", blocked)
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(call, agent, "load", "load", 0, media=str(file))
        try:
            assert entered.wait(2)
            assert agent.lock.acquire(timeout=1)
            try:
                assert agent.hello_result()["generation_fence"]
            finally:
                agent.lock.release()
            assert agent.handle("sessions", {})["error"]["code"] == "busy"
            assert agent.handle("events_since", {"seq": 0})["ok"]
        finally:
            release.set()
        assert pending.result(timeout=5)["ok"]


def test_real_worker_launch_refuses_unconsented_or_test_lan(monkeypatch):
    monkeypatch.delenv(REAL_FLAG, raising=False)
    with pytest.raises(PermissionError, match="explicit experimental"):
        create_worker(TARGET, "192.0.2.1:8009")
    monkeypatch.setenv(REAL_FLAG, "1")
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    with pytest.raises(PermissionError, match="Test context"):
        create_worker(TARGET, "192.0.2.1:8009")


FAKE_ENGINE = """
import json, os, paths
records = [json.loads(p.read_text()) for p in (paths.state_dir() / "media-reservations").glob("*")]
AT_IMPORT = {"env": os.environ.get(paths.MEDIA_WORKER_ENV), "records": records}
class CastReceiverPort:
    def __init__(self, address, *, reservation):
        self.address, self.reservation = address, reservation
"""

LAUNCH = """
import json, os, sys
from cast_real_worker import create_worker
from media_worker_reservation import TargetReserved
try:
    worker = create_worker(sys.argv[1], "127.0.0.1:8009")
except TargetReserved:
    print(json.dumps({"refused": True, "engine": "cast_receiver_port" in sys.modules}))
else:
    import cast_receiver_port as engine
    print(json.dumps({"import": engine.AT_IMPORT, "address": worker.port.address,
                      "claim": worker.port.reservation.receipt.worker, "row": worker.row,
                      "current": worker.port.reservation.is_current(), "pid": os.getpid()}))
"""


def test_create_worker_reserves_then_scopes_then_imports_the_engine(tmp_path):
    """The engine reads its namespace at import, so claim and scope must come first (#8269)."""
    import json
    import paths

    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "cast_receiver_port.py").write_text(FAKE_ENGINE, encoding="utf-8")
    src = Path(__file__).resolve().parents[1] / "src"
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    env = {**os.environ, REAL_FLAG: "1", "SMOOTHCAST_TEST_CONTEXT": "1", "HOME": str(home),
           "USERPROFILE": str(home), "XDG_STATE_HOME": str(home / "state"),
           "APPDATA": str(home),
           "PYTHONPATH": os.pathsep.join((str(fake), str(src)))}
    env.pop(paths.MEDIA_WORKER_ENV, None)

    def launch(target):
        done = subprocess.run([sys.executable, "-c", LAUNCH, target], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    first = launch(TARGET)
    assert first["import"]["records"] == [
        {"schema": 1, "pid": first["pid"], "target": TARGET, "worker": first["claim"]}]
    assert first["import"]["env"] == first["claim"]
    assert first["address"] == "127.0.0.1:8009" and first["current"] is True
    assert first["row"]["receiver"] == "cast:" + TARGET and first["row"]["generation"] == 0
    # The dead worker's record still owns the TV: a new worker never reaches the engine.
    assert launch(TARGET) == {"refused": True, "engine": False}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="real IPC owner proof is Linux-only")
def test_real_worker_private_ipc_survives_controller_reattach():
    from test_cast_agent import Agent as Sandbox, _wait, _connect
    from cast_agent_client import observe_sessions, session_command, AgentCommandRefused
    import ipc_platform

    sandbox = Sandbox()
    media = sandbox.root / "film.mp4"
    media.touch()
    env = sandbox.env()
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = os.pathsep.join((str(root / "src"), str(root / "tests"),
                                         str(Path(pytest.__file__).parents[1])))
    script = ("import sys, threading; from test_real_cast_worker import Port, TARGET; "
              "from cast_agent import Agent, AgentServer; from cast_real_worker import RealWorker; "
              "s = AgentServer(sys.argv[1], Agent(real_worker=RealWorker(Port(), TARGET))); "
              "s.start(); threading.Event().wait(60)")
    locks = []
    try:
        sandbox.proc = subprocess.Popen([sys.executable, "-c", script, str(sandbox.socket)],
                                        cwd=root, env=env)
        assert _wait(sandbox.socket.is_socket)
        with pytest.raises(AgentCommandRefused):
            observe_sessions(sandbox.socket)
        import owner_arbitration
        for lock in (owner_arbitration.owner_lock_path(Path(env["XDG_CONFIG_HOME"]) / "cast-control"),
                     owner_arbitration.core_lock_path(owner_arbitration.socket_path(env))):
            lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = ipc_platform.acquire_lock(lock)
            assert fd is not None
            locks.append(fd)
        first = observe_sessions(sandbox.socket)
        sid = first["sessions"][0]["session"]
        receipt = session_command("load", {"session": sid, "op_id": "load",
                                  "expected_generation": 0, "media": str(media)},
                                  expected_agent=first["agent"], path=sandbox.socket)
        second = observe_sessions(sandbox.socket)
        assert second["agent"]["agent_pid"] == first["agent"]["agent_pid"]
        assert second["sessions"][0]["stream_url"] == receipt["stream_url"] == URL
        assert second["sessions"][0]["generation"] == 1
        assert session_command("pause", {"session": sid, "op_id": "pause",
                               "expected_generation": 1}, expected_agent=second["agent"],
                               path=sandbox.socket)["state"] == "paused"
        # A second connection from a different same-user process must not
        # inherit the current owner's permission.
        probe = ("import sys; from cast_agent_client import observe_sessions, AgentCommandRefused; "
                 "\ntry: observe_sessions(sys.argv[1])\n"
                 "except AgentCommandRefused: sys.exit(0)\n"
                 "sys.exit(1)")
        other = subprocess.run([sys.executable, "-c", probe, str(sandbox.socket)],
                               cwd=root, env=env, capture_output=True, timeout=10)
        assert other.returncode == 0, other.stderr
        persistent = _connect(sandbox)
        try:
            ipc_platform.release_lock(locks.pop())
            reply = persistent.call("stop", {"session": sid, "expected_generation": 1,
                                             "send_stop": True})
            assert not reply["ok"] and reply["error"]["code"] == "unauthorized"
            with pytest.raises(AgentCommandRefused):
                observe_sessions(sandbox.socket)
            core_lock = owner_arbitration.core_lock_path(owner_arbitration.socket_path(env))
            fd = ipc_platform.acquire_lock(core_lock)
            assert fd is not None
            locks.append(fd)
            resumed = observe_sessions(sandbox.socket)
            assert resumed["sessions"][0]["state"] == "paused"
            assert resumed["sessions"][0]["generation"] == 1
        finally:
            persistent.close()
    finally:
        for fd in locks:
            ipc_platform.release_lock(fd)
        sandbox.close()

@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="real IPC owner proof is Linux-only")
def test_real_port_reattach_after_distinct_controller_process_releases_locks(tmp_path):
    from cast_agent_client import AgentCommandRefused, observe_sessions
    from cast_agent_port import RealAgentReceiverPort
    import json
    import ipc_platform
    import owner_arbitration

    sandbox, media = _real_agent(tmp_path)
    env = sandbox.env()
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = os.pathsep.join((str(root / "src"), str(root / "tests"),
                                         str(Path(pytest.__file__).parents[1])))
    locks = (owner_arbitration.owner_lock_path(Path(env["XDG_CONFIG_HOME"]) / "cast-control"),
             owner_arbitration.core_lock_path(owner_arbitration.socket_path(env)))
    # Controller A is a separate process: it takes both locks, loads, prints a
    # trusted checkpoint, then exits when stdin closes without stop or detach.
    first_controller = (
        "import json, sys, ipc_platform\n"
        "from pathlib import Path\n"
        "from cast_agent_client import observe_sessions, session_command\n"
        "sock, media = sys.argv[1], sys.argv[2]\n"
        "fds = []\n"
        "for lock in sys.argv[3:]:\n"
        "    Path(lock).parent.mkdir(mode=0o700, parents=True, exist_ok=True)\n"
        "    fds.append(ipc_platform.acquire_lock(Path(lock)))\n"
        "first = observe_sessions(sock)\n"
        "sid = first['sessions'][0]['session']\n"
        "session_command('load', {'session': sid, 'op_id': 'load', 'expected_generation': 0,\n"
        "                'media': media}, expected_agent=first['agent'], path=sock)\n"
        "seen = observe_sessions(sock)\n"
        "row = seen['sessions'][0]\n"
        "print(json.dumps({'agent': seen['agent'], 'seq': seen['seq'], 'receiver': row['receiver'],\n"
        "                  'session': sid, 'generation': 1, 'stream_url': row['stream_url']}), flush=True)\n"
        "sys.stdin.read()\n")
    controller = subprocess.Popen([sys.executable, "-c", first_controller, str(sandbox.socket),
                                   str(media), *map(str, locks)], cwd=root, env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    fds = []
    try:
        checkpoint = json.loads(controller.stdout.readline())
        assert checkpoint["stream_url"] == URL
        # While A lives, this process can neither take the locks nor observe.
        for lock in locks:
            with pytest.raises(ipc_platform.AlreadyRunning):
                ipc_platform.acquire_lock(lock)
        with pytest.raises(AgentCommandRefused):
            observe_sessions(sandbox.socket)
        controller.stdin.close()
        assert controller.wait(timeout=10) == 0
        for lock in locks:
            fds.append(ipc_platform.acquire_lock(lock))
            assert fds[-1] is not None
        row = observe_sessions(sandbox.socket)["sessions"][0]
        assert row["state"] == "playing" and row["generation"] == 1
        port = RealAgentReceiverPort(checkpoint, path=sandbox.socket)
        assert port.pause()
        assert observe_sessions(sandbox.socket)["sessions"][0]["state"] == "paused"
    finally:
        if controller.poll() is None:
            controller.kill()
            controller.wait()
        for fd in fds:
            if fd is not None:
                ipc_platform.release_lock(fd)
        sandbox.close()


def test_real_worker_new_generation_never_inherits_old_position_or_duration(tmp_path, monkeypatch):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    assert call(agent, "load", "load", 0, media=str(file))["ok"]
    assert call(agent, "stop", "stop", 1, send_stop=True)["ok"]
    monkeypatch.setattr(port, "position", lambda: None)
    monkeypatch.setattr(port, "duration", lambda: None)
    assert call(agent, "load", "replacement", 1, media=str(file))["ok"]
    row = agent.handle("sessions", {})["result"]["sessions"][0]
    assert row["generation"] == 2
    assert "position" not in row and "duration" not in row
    assert not call(agent, "stop", "old-stop", 1, send_stop=True)["ok"]
    assert port.calls == ["load", "stop", "load"]


def _loaded_agent(tmp_path):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    assert call(agent, "load", "first", 0, media=str(file))["ok"]
    return agent, port, str(file)


def _ended_reasons(agent):
    return [e["data"]["reason"] for e in agent.events_since(0)["events"] if e["event"] == "ended"]


@pytest.mark.parametrize("poll_first", [True, False])
def test_real_worker_confirmed_natural_finish_admits_the_next_load(tmp_path, poll_first):
    agent, port, media = _loaded_agent(tmp_path)
    port.info.update(player_state="IDLE", idle_reason="FINISHED")
    if poll_first:
        row = agent.handle("sessions", {})["result"]["sessions"][0]
        assert row["state"] == "ended" and row["generation"] == 1
        assert "position" not in row and "duration" not in row
    assert call(agent, "load", "next", 1, media=media)["result"]["generation"] == 2
    assert port.calls == ["load", "load"]
    assert _ended_reasons(agent) == ["finished"]


@pytest.mark.parametrize("command", ["pause", "resume", "stop"])
def test_real_worker_never_commands_a_finished_receiver(tmp_path, command):
    agent, port, _ = _loaded_agent(tmp_path)
    port.info.update(player_state="IDLE", idle_reason="FINISHED")
    reply = call(agent, command, "late", 1, send_stop=True)
    assert reply["error"]["code"] == "bad_arguments"
    assert port.calls == ["load"]
    assert call(agent, "status", "read", 1)["result"]["state"] == "ended"


@pytest.mark.parametrize("change", [
    {}, {"idle_reason": "CANCELLED"}, {"idle_reason": "INTERRUPTED"}, {"idle_reason": "ERROR"},
    {"idle_reason": "FINISHED", "content_id": URL + "x"},
    {"idle_reason": "FINISHED", "receiver_session_id": "other"},
    {"idle_reason": "FINISHED", "media_session_id": 8},
    {"idle_reason": "FINISHED", "is_stand_by": True},
    {"idle_reason": "FINISHED", "is_active_input": False},
])
def test_real_worker_ambiguous_or_taken_over_idle_refuses_the_next_load(tmp_path, change):
    agent, port, media = _loaded_agent(tmp_path)
    port.info.update(player_state="IDLE", **change)
    assert call(agent, "load", "next", 1, media=media)["error"]["code"] == "busy"
    assert not agent.handle("sessions", {})["ok"]
    assert port.calls == ["load"]
    assert _ended_reasons(agent) == []


@pytest.mark.parametrize("command", ["prepare", "drain", "exit_when_idle", "set_up_next"])
def test_experimental_worker_never_grants_update_or_unimplemented_queue_authority(command):
    agent = cast_agent.Agent(real_worker=RealWorker(Port(), TARGET))
    assert agent.live_count() == 1
    assert agent.handle(command, {"op_id": command})["error"]["code"] == "busy"


def _real_agent(tmp_path):
    from test_cast_agent import Agent as Sandbox, _wait
    sandbox = Sandbox()
    media = sandbox.root / "film.mp4"
    media.touch()
    env = sandbox.env()
    root = Path(__file__).resolve().parents[1]
    # The sandbox HOME hides user-site packages; keep this interpreter's pytest importable.
    env["PYTHONPATH"] = os.pathsep.join((str(root / "src"), str(root / "tests"),
                                         str(Path(pytest.__file__).parents[1])))
    script = ("import sys, threading; from test_real_cast_worker import Port, TARGET; "
              "from cast_agent import Agent, AgentServer; from cast_real_worker import RealWorker; "
              "s = AgentServer(sys.argv[1], Agent(real_worker=RealWorker(Port(), TARGET))); "
              "s.start(); threading.Event().wait(60)")
    sandbox.proc = subprocess.Popen([sys.executable, "-c", script, str(sandbox.socket)],
                                    cwd=root, env=env)
    assert _wait(sandbox.socket.is_socket)
    return sandbox, media


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="real IPC owner proof is Linux-only")
def test_real_port_reattaches_exact_worker_without_load_or_stop(tmp_path):
    from cast_agent_client import AgentUnavailable, observe_sessions, session_command
    from cast_agent_port import RealAgentReceiverPort, load_checkpoint, save_checkpoint
    import copy
    import ipc_platform
    import owner_arbitration

    sandbox, media = _real_agent(tmp_path)
    env = sandbox.env()
    fds = []
    try:
        for lock in (owner_arbitration.owner_lock_path(Path(env["XDG_CONFIG_HOME"]) / "cast-control"),
                     owner_arbitration.core_lock_path(owner_arbitration.socket_path(env))):
            lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fds.append(ipc_platform.acquire_lock(lock))
            assert fds[-1] is not None
        first = observe_sessions(sandbox.socket)
        sid = first["sessions"][0]["session"]
        session_command("load", {"session": sid, "op_id": "load", "expected_generation": 0,
                                 "media": str(media)}, expected_agent=first["agent"],
                        path=sandbox.socket)
        seen = observe_sessions(sandbox.socket)
        row = seen["sessions"][0]
        good = {"agent": seen["agent"], "seq": seen["seq"], "receiver": row["receiver"],
                "session": sid, "generation": 1, "stream_url": URL}
        # Negative controls: nothing below may reach the worker.
        for key, bad in (("generation", 2), ("generation", 0), ("stream_url", URL + "x"),
                         ("receiver", "cast:" + "0" * 32), ("session", "s9"),
                         ("seq", seen["seq"] + 100), ("receiver", "fake:tv")):
            changed = copy.deepcopy(good)
            changed[key] = bad
            with pytest.raises(AgentUnavailable):
                RealAgentReceiverPort(changed, path=sandbox.socket)
        foreign = copy.deepcopy(good)
        foreign["agent"]["agent_pid"] += 1
        with pytest.raises(AgentUnavailable):
            RealAgentReceiverPort(foreign, path=sandbox.socket)
        with pytest.raises(AgentUnavailable):
            RealAgentReceiverPort({**good, "extra": 1}, path=sandbox.socket)
        port = RealAgentReceiverPort(good, path=sandbox.socket)
        assert not port.load(str(media)) and not port.seek(1.0)
        assert not port.set_volume(0.5) and not port.set_muted(True)
        assert not port.has_volume_control() and not port.uncertain
        assert port.refresh()["state"] == "playing"
        assert port.pause() and port.resume()
        saved = tmp_path / "state" / "reattach.json"
        save_checkpoint(saved, port.checkpoint())
        replacement = RealAgentReceiverPort(load_checkpoint(saved), path=sandbox.socket)
        port.close()
        assert not port.pause()
        assert replacement.pause()
        assert observe_sessions(sandbox.socket)["sessions"][0]["state"] == "paused"
        assert replacement.stop()
        with pytest.raises(AgentUnavailable):
            RealAgentReceiverPort(replacement.checkpoint(), path=sandbox.socket)
    finally:
        for fd in fds:
            if fd is not None:
                ipc_platform.release_lock(fd)
        sandbox.close()


SAVED = {"agent": {"agent_pid": 42}, "seq": 3, "receiver": "cast:" + TARGET,
         "session": "s1", "generation": 1, "stream_url": URL}


def test_reattach_checkpoint_file_round_trips_privately(tmp_path):
    from cast_agent_port import load_checkpoint, save_checkpoint

    path = tmp_path / "state" / "reattach.json"
    save_checkpoint(path, SAVED)
    assert load_checkpoint(path) == SAVED
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    for bad in ({**SAVED, "extra": 1}, {"seq": 1}, {**SAVED, "session": "s" * 20000}):
        with pytest.raises(ValueError):
            save_checkpoint(path, bad)
    assert load_checkpoint(path) == SAVED


@pytest.mark.parametrize("content", [None, b"", b"{", b"\xff", b"[]", b'{"seq": 1}',
                                     b"[" * 10000, b" " * 20000])
def test_reattach_checkpoint_file_refuses_missing_or_damaged(tmp_path, content):
    from cast_agent_client import AgentUnavailable
    from cast_agent_port import load_checkpoint

    path = tmp_path / "reattach.json"
    if content is not None:
        path.write_bytes(content)
        path.chmod(0o600)
    with pytest.raises(AgentUnavailable):
        load_checkpoint(path)


def test_reattach_checkpoint_file_refuses_exposed_or_linked(tmp_path):
    from cast_agent_client import AgentUnavailable
    from cast_agent_port import load_checkpoint, save_checkpoint

    path = tmp_path / "reattach.json"
    save_checkpoint(path, SAVED)
    if os.name == "nt":  # POSIX modes and O_NOFOLLOW do not exist there
        assert load_checkpoint(path) == SAVED
        return
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(AgentUnavailable):
        load_checkpoint(link)
    path.chmod(0o644)
    with pytest.raises(AgentUnavailable):
        load_checkpoint(path)


def test_real_worker_fenced_after_reservation_loss_never_acts_again(tmp_path):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    assert call(agent, "load", "load", 0, media=str(file))["ok"]

    def lost():
        raise PermissionError("receiver reservation changed")

    port._require_reserved_target = lost
    assert not call(agent, "pause", "pause", 1)["ok"]
    port._require_reserved_target = lambda: None  # even a restored check never re-arms it
    for command, extra in (("pause", {}), ("resume", {}), ("stop", {"send_stop": True}),
                           ("load", {"media": str(file)})):
        assert not call(agent, command, command + "-after", 1, **extra)["ok"]
    assert not agent.handle("sessions", {})["ok"]
    assert port.calls == ["load"]


def test_real_worker_load_checks_reservation_before_any_receiver_effect(tmp_path):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()

    def lost():
        raise PermissionError("receiver reservation changed")

    port._require_reserved_target = lost
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    assert not call(agent, "load", "load", 0, media=str(file))["ok"]
    assert port.calls == []


@pytest.mark.parametrize("command", ["load", "pause", "resume", "stop"])
def test_real_worker_cannot_confirm_command_after_reservation_loss(tmp_path, command):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    worker = RealWorker(port, TARGET)
    agent = cast_agent.Agent(real_worker=worker)
    generation = 0
    if command != "load":
        assert call(agent, "load", "setup-load", 0, media=str(file))["ok"]
        generation = 1
    if command == "resume":
        assert call(agent, "pause", "setup-pause", 1)["ok"]
    original = getattr(port, command)
    owned = True

    def require():
        if not owned:
            raise PermissionError("lost reservation")

    def effect(*args):
        nonlocal owned
        result = original(*args)
        owned = False
        return result

    port._require_reserved_target = require
    setattr(port, command, effect)
    args = {"media": str(file)} if command == "load" else (
        {"send_stop": True} if command == "stop" else {})
    seq = agent.seq
    reply = call(agent, command, "lost-during-confirmation", generation, **args)
    assert not reply["ok"]
    assert worker.fenced and worker.uncertain
    assert agent.seq == seq
    effects = port.calls[:]
    owned = True
    assert call(agent, command, "lost-during-confirmation", generation, **args) == reply
    assert not call(agent, command, "new-operation", generation, **args)["ok"]
    assert not agent.handle("sessions", {})["ok"]
    assert port.calls == effects


@pytest.mark.parametrize("answer", [False, None, 1])
def test_real_dispatch_rejects_nonpositive_authenticated_owner(tmp_path, answer):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    worker = RealWorker(port, TARGET)
    agent = cast_agent.Agent(real_worker=worker)
    args = {"session": "s1", "op_id": "load", "expected_generation": 0, "media": str(file)}

    def authorize():
        assert worker._dispatch.locked()
        return answer

    assert agent.handle("load", args, authorize=authorize)["error"]["code"] == "unauthorized"
    assert port.calls == []
    assert agent.handle("load", args, authorize=lambda: True)["ok"]
    assert agent.handle("load", args, authorize=lambda: False)["error"]["code"] == "unauthorized"
    assert port.calls == ["load"]


def test_owner_lost_during_load_preflight_never_reaches_receiver(tmp_path):
    file = tmp_path / "film.mp4"
    file.touch()
    port = Port()
    agent = cast_agent.Agent(real_worker=RealWorker(port, TARGET))
    observations = iter([True, False])
    args = {"session": "s1", "op_id": "load", "expected_generation": 0, "media": str(file)}
    assert agent.handle("load", args, authorize=lambda: next(observations))["error"]["code"] == "unauthorized"
    assert port.calls == [] and not agent.real_worker.uncertain


def test_owner_lost_during_receiver_observation_never_sends_stop(tmp_path, monkeypatch):
    agent, port, _ = _loaded_agent(tmp_path)
    active = [True]
    original = port.external_info

    def observe():
        active[0] = False
        return original()

    monkeypatch.setattr(port, "external_info", observe)
    args = {"session": "s1", "op_id": "stop", "expected_generation": 1, "send_stop": True}
    assert agent.handle("stop", args, authorize=lambda: active[0])["error"]["code"] == "unauthorized"
    assert port.calls == ["load"] and not agent.real_worker.uncertain


def test_unavailable_owner_proof_cannot_read_cached_events():
    agent = cast_agent.Agent(real_worker=RealWorker(Port(), TARGET))

    def unavailable():
        raise OSError("kernel proof unavailable")

    assert agent.handle("events_since", {"seq": 0}, authorize=unavailable)["error"]["code"] == "unauthorized"
    assert agent.handle("events_since", {"seq": 0}, authorize=lambda: True)["ok"]
