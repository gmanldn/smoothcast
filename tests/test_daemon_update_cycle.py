"""Hermetic daemon quit -> apply helper -> supervised relaunch cycle (Refs #3429).

Real pieces: HeadlessOwner (the playback fence), portal_update_runner.attach_daemon and
IdleDaemonRunner, update_installed.InstalledRunner, and the helper's apply_staged
including its rollback. Faked pieces: the GitHub tip/stage (nothing is fetched), the helper
spawn (a thread, because systemd-run is never used), the old daemon (an in-process loopback
HTTP room that closes when the owner asks it to quit) and the successor, which is a real
subprocess of a stub ``sc.py --web-daemon`` inside a temp "installed" tree. Everything binds
127.0.0.1 only; no real install, GUI, systemd or receiver is touched.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import types
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("setup", "src"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
import auto_update as A  # noqa: E402
import headless_owner  # noqa: E402
from http_listener import ThreadingHTTPServer  # noqa: E402 - the old room binds like the product
import portal_update_runner  # noqa: E402
import update_installed  # noqa: E402

OLD = "b" * 40
NEW = "c" * 40

# Stub of the installed ``sc.py``: serves its generation on loopback, preferring the old port.
STUB_SC = r'''
import http.server, json, os, socket, socketserver, sys
gen = open(os.path.join(os.path.dirname(__file__), "src", ".smoothcast-build")).readline().strip()
if "--web-daemon" not in sys.argv:
    sys.exit(3)
if open(os.path.join(os.path.dirname(__file__), "src", "app.py")).read().startswith("broken"):
    sys.exit(1)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"gen": gen, "argv": sys.argv[1:]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a): pass
class S(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    def server_bind(self):  # like http_listener (#4052): the real daemon's bind never waits on DNS
        socketserver.TCPServer.server_bind(self)
try:
    srv = S(("127.0.0.1", int(os.environ["SC_TEST_PORT"])), H)
except OSError:
    srv = S(("127.0.0.1", 0), H)
with open(os.environ["SC_TEST_ENDPOINT"] + ".tmp", "w") as f:
    json.dump({"pid": os.getpid(), "port": srv.server_address[1], "gen": gen}, f)
os.replace(os.environ["SC_TEST_ENDPOINT"] + ".tmp", os.environ["SC_TEST_ENDPOINT"])
srv.serve_forever()
'''


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(port: int) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as reply:
        return json.loads(reply.read())


def _write_tree(root: Path, rev: str, app: str) -> Path:
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "setup").mkdir(exist_ok=True)
    (root / "src" / ".smoothcast-build").write_text(rev + "\n2026-01-01 1200\n", encoding="ascii")
    (root / "src" / "app.py").write_text(app, encoding="utf-8")
    (root / "setup" / "bootstrap.py").write_text("", encoding="utf-8")
    (root / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n', encoding="utf-8")
    (root / "sc.py").write_text(STUB_SC, encoding="utf-8")
    return root


class OldDaemon:
    """The running room: answers on loopback until the owner's quit_app sets ``stop``."""

    def __init__(self, port: int) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"gen": OLD}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_a):
                pass

        class Server(ThreadingHTTPServer):
            allow_reuse_address = True

        self.server = Server(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        self.stop, self.exited = threading.Event(), threading.Event()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self._quit_on_stop, daemon=True).start()

    def _quit_on_stop(self) -> None:
        self.stop.wait()
        self.server.shutdown()
        self.server.server_close()     # release the port before the helper may relaunch
        self.exited.set()

    def close(self) -> None:
        self.stop.set()
        self.exited.wait(5)


class World:
    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.tmp = tmp_path
        self.installed = _write_tree(tmp_path / "app", OLD, "old\n")
        self.stage = tmp_path / "cache" / "staged-develop"
        self.endpoint = tmp_path / "endpoint.json"
        self.port = _free_port()
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache-home"))
        monkeypatch.setenv("SC_TEST_PORT", str(self.port))
        monkeypatch.setenv("SC_TEST_ENDPOINT", str(self.endpoint))
        monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
        monkeypatch.delenv("SMOOTHCAST_NO_BROWSER", raising=False)
        monkeypatch.setitem(sys.modules, "launch", self._launch_stub())
        self.spawned: list[list[str]] = []
        self.children: list[subprocess.Popen] = []
        real_popen = subprocess.Popen

        def popen(command, *a, **kw):    # the supervised relaunch: real child, recorded argv
            self.spawned.append(list(command))
            child = real_popen(command, *a, **kw)
            self.children.append(child)
            return child
        monkeypatch.setattr(A.subprocess, "Popen", popen)
        monkeypatch.setattr(A, "await_live_build", self._await_live_build)
        self.owner = headless_owner.HeadlessOwner()
        self.daemon = OldDaemon(self.port)
        self.helper_result: list[bool] = []
        self.helper: threading.Thread | None = None
        self.cancelled = 0
        self.spawn_calls = 0
        self.new_app = "new\n"
        self.hosted = SimpleNamespace(host=SimpleNamespace(cfg={}), server=SimpleNamespace())
        # root must not be a checkout or a portable cache; the platform check wants Linux.
        monkeypatch.setattr(sys, "platform", "linux")
        portal_update_runner.attach_daemon(self.hosted, self.owner, self.daemon.stop, {},
                                           root=tmp_path / "run", build=self._build)
        self.runner = self.hosted.server.update_runner

    @staticmethod
    def _launch_stub():
        stub = types.ModuleType("launch")
        stub.gui_instances = lambda **_k: []
        stub.desktop_command = lambda command: command
        return stub

    def _await_live_build(self, installed, tip, **_k) -> bool:
        """Stand-in for the first-paint receipt: the room must answer with this generation."""
        for _ in range(100):
            try:
                if self.endpoint.is_file() and _get(json.loads(self.endpoint.read_text())["port"])["gen"] == tip:
                    return True
            except (OSError, ValueError, KeyError):
                pass
            threading.Event().wait(0.05)
        return False

    def _install(self, installed, stage, tip) -> bool:
        _write_tree(Path(installed), tip, self.new_app)
        return True

    def _helper(self, tip: str) -> None:
        self.endpoint.unlink(missing_ok=True)
        self.helper_result.append(A.apply_staged(
            self.installed, tip, wait_pid=4242, stage_root=self.stage, wait_s=10,
            alive=lambda _pid: not self.daemon.exited.is_set(), sleep=lambda _s: threading.Event().wait(0.01),
            install=self._install, verdict_fn=lambda _tip: True, probe_fn=lambda _stage: True,
            log=lambda _m: None))

    def _spawn_apply(self, tip, pid):
        self.spawn_calls += 1
        (self.stage / tip[:12]).mkdir(parents=True, exist_ok=True)
        self.helper = threading.Thread(target=self._helper, args=(tip,), daemon=True)
        self.helper.start()
        world = self
        return SimpleNamespace(cancel=lambda: setattr(world, "cancelled", world.cancelled + 1))

    def _build(self, cfg, *, root, busy, quit_app, idle_only, page_open=None):
        assert idle_only is True
        return update_installed.InstalledRunner(
            self.installed, stage_root=self.stage, installed_rev=lambda _r: OLD,
            latest=lambda: NEW, stage=lambda *_a, **_k: True, busy=busy, quit_app=quit_app,
            preserve=lambda: False, spawn_apply=self._spawn_apply,
            outcome_path=self.tmp / "outcome.json",
            intent=(lambda: None, lambda: None))

    def start_playback(self) -> None:
        assert self.owner.room.command({"kind": "claim", "key": "c", "owner": "core"})["ok"]
        assert self.owner.room.command({"kind": "play", "key": "p", "owner": "core", "item": "/a"})["ok"]

    def available(self) -> None:
        self.owner._load_idle.set()
        assert self.runner.check()["state"] == "available"

    def installed_text(self, name: str) -> str:
        """Text of a file in the fixture's installed tree (not production source)."""
        return (self.installed / "src" / name).read_text()

    def close(self) -> None:
        self.daemon.close()
        if self.helper is not None:
            self.helper.join(30)
        for child in self.children:
            child.terminate()
            child.wait(10)


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    yield w
    w.close()


def test_update_never_applies_while_a_cast_is_playing(world):
    world.available()
    world.start_playback()
    assert world.owner.update_busy()
    for confirmed in (False, True):
        result = world.runner.apply(confirmed=confirmed)
        assert not result["ok"] and "Playback is active" in result["message"]
    assert world.spawn_calls == 0 and world.helper is None
    assert not world.daemon.stop.is_set()
    assert _get(world.port)["gen"] == OLD          # the room still answers, untouched
    assert world.owner.handle("queue.add", {"media": "/m/a.wav"}).get("reason") != "closing"


def test_playback_that_starts_while_the_helper_is_arming_cancels_the_update(world):
    world.available()
    real = world._spawn_apply

    def spawn_then_play(tip, pid):
        handle = real(tip, pid)
        world.start_playback()                      # a guest presses play mid-handoff
        return handle
    world.runner.runner._spawn = spawn_then_play
    result = world.runner.apply()
    assert not result["ok"]
    assert world.cancelled == 1
    assert not world.daemon.stop.is_set()
    assert _get(world.port)["gen"] == OLD


def test_idle_update_quits_applies_and_the_room_answers_again(world):
    world.available()
    assert world.runner.apply()["ok"]
    world.helper.join(30)
    assert world.daemon.exited.is_set()             # the old daemon released its port first
    assert world.helper_result == [True]
    # the successor is the supervised daemon, started from the installed tree
    [argv] = world.spawned
    assert Path(argv[1]) == world.installed / "sc.py" and "--web-daemon" in argv
    info = json.loads(world.endpoint.read_text())
    assert info["gen"] == NEW and info["pid"] == world.children[0].pid
    assert info["port"] == world.port               # same port; a new one would be reported here
    assert _get(info["port"])["gen"] == NEW
    assert world.installed_text(".smoothcast-build").startswith(NEW)


def test_port_taken_by_a_stranger_is_reported_not_hidden(world):
    """If the old port cannot be reclaimed the successor reports the one it really holds."""
    world.available()
    squatter = socket.socket()
    squatter.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    world.runner.runner._quit = lambda: (world.daemon.stop.set(), world.daemon.exited.wait(5),
                                         squatter.bind(("127.0.0.1", world.port)), squatter.listen())
    try:
        assert world.runner.apply()["ok"]
        world.helper.join(30)
        info = json.loads(world.endpoint.read_text())
        assert info["port"] != world.port
        assert _get(info["port"])["gen"] == NEW
    finally:
        squatter.close()


def test_failed_relaunch_rolls_back_and_the_room_answers_on_the_old_build(world):
    world.new_app = "broken\n"                      # the new generation's daemon exits at once
    world.available()
    assert world.runner.apply()["ok"]               # quit was granted; the helper owns the outcome
    world.helper.join(60)
    assert world.helper_result == [False]
    assert len(world.spawned) == 2                  # new (died) then the restored previous build
    assert all("--web-daemon" in argv for argv in world.spawned)
    assert world.installed_text(".smoothcast-build").startswith(OLD)
    assert world.installed_text("app.py") == "old\n"
    info = json.loads(world.endpoint.read_text())
    assert info["gen"] == OLD and _get(info["port"])["gen"] == OLD
