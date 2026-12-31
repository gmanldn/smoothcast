"""TV apps beside the room: off unless asked for, and never able to stop the room."""
import socket
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

import paths
import task_runtime
import tv_apps


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path)
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    room = SimpleNamespace(server_address=("127.0.0.1", 0), pin_required=True, pin_allowed=lambda _c, pin: pin == "1")
    yield SimpleNamespace(host=SimpleNamespace(cfg={}, _library_indexer=None), server=room)
    runtime.shutdown()


def answers(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/nothing-here", timeout=5) as page:
            return page.status
    except urllib.error.HTTPError as refusal:
        return refusal.code
    except OSError:
        return None


@pytest.mark.parametrize(("cfg", "env"), [({}, {}), ({"tv_apps": "yes"}, {}),
                                          ({"tv_apps": True}, {"SMOOTHCAST_TV_APPS": "0"})])
def test_nothing_listens_and_nothing_is_saved_until_the_host_turns_it_on(hosted, tmp_path, cfg, env):
    hosted.host.cfg.update(cfg)
    assert tv_apps.attach(hosted, env) is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("cfg", "env"), [({"tv_apps": True}, {}), ({}, {"SMOOTHCAST_TV_APPS": "1"})])
def test_it_answers_when_on_and_stops_with_the_room(hosted, cfg, env):
    hosted.host.cfg.update(cfg)
    service = tv_apps.attach(hosted, env | {"SMOOTHCAST_TV_APPS_PORT": "0"})
    assert answers(service.port) == 404
    service.close()
    assert answers(service.port) is None


def test_a_busy_port_leaves_the_room_alone(hosted):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        env = {"SMOOTHCAST_TV_APPS": "1", "SMOOTHCAST_TV_APPS_PORT": str(taken.getsockname()[1])}
        assert tv_apps.attach(hosted, env) is None
