"""TV apps beside the room: off unless asked for, and never able to stop the room."""
import socket
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

import headless_owner
import headless_portal
import paths
import portal_screens
import settings
import task_runtime
import tv_apps
from media_servers_fake import until


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path)
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    room = SimpleNamespace(server_address=("127.0.0.1", 0), pin_required=True, pin_allowed=lambda _c, pin: pin == "1",
                           screens=portal_screens.ScreenRegistry())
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


@pytest.mark.parametrize(("cfg", "env", "wanted"), [
    ({}, {}, False), ({"tv_apps": "yes"}, {}, False), ({"tv_apps": True}, {}, True),
    ({"tv_apps": True}, {"SMOOTHCAST_TV_APPS": "0"}, False), ({}, {"SMOOTHCAST_TV_APPS": "1"}, True)])
def test_off_until_the_host_turns_it_on(cfg, env, wanted):
    assert settings.tv_apps_wanted(cfg, env) is wanted


def test_it_answers_when_on_and_stops_with_the_room(hosted):
    service = tv_apps.attach(hosted, {"SMOOTHCAST_TV_APPS_PORT": "0"})
    assert answers(service.port) == 404 and hosted.server.tv_apps is service
    service.close()
    assert answers(service.port) is None


def test_a_busy_port_leaves_the_room_alone(hosted):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        env = {"SMOOTHCAST_TV_APPS_PORT": str(taken.getsockname()[1])}
        assert tv_apps.attach(hosted, env) is None


def test_a_busy_port_is_said_in_the_room(hosted):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = str(taken.getsockname()[1])
        tv_apps.attach(hosted, {"SMOOTHCAST_TV_APPS_PORT": port})
        assert f"already uses port {port}" in hosted.server.tv_apps_trouble
    service = tv_apps.attach(hosted, {"SMOOTHCAST_TV_APPS_PORT": port})
    assert hosted.server.tv_apps_trouble == "" and service is not None
    service.close()


def test_the_switch_in_settings_works_without_a_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path)
    monkeypatch.setenv("SMOOTHCAST_TV_APPS_PORT", "0")
    monkeypatch.delenv("SMOOTHCAST_TV_APPS", raising=False)
    host = headless_portal.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={}, save=lambda cfg: None)
    room = headless_portal.HostedPortal(host, ("127.0.0.1", 0), "246810")
    monkeypatch.setattr(room.server, "session_key_is_host", lambda _key: True)
    monkeypatch.setattr(room.server, "session_key_active", lambda _key: True)

    def switch(on):
        host._portal_handle("settings_update", {"key": "tv_apps", "value": on, "_portal_auth_key": "host"})

    def started():
        switch(True)
        return until(lambda: room.server.tv_apps).port

    try:
        assert room.server.tv_apps is None
        port = started()
        assert answers(port) == 404 and room.server.tv_apps_trouble == ""
        switch(False)
        until(lambda: room.server.tv_apps is None and answers(port) is None)
        with monkeypatch.context() as busy:             # other work holds the lane: the room says it is coming
            waiting = []
            busy.setattr(host, "_follow_tv_apps", lambda: waiting.append(1))
            switch(True)
            assert "starting" in room.server.tv_apps_trouble
            until(lambda: waiting)
        port = started()
        assert answers(port) == 404
    finally:
        room.close()
    assert answers(port) is None, "the apps stop with the room"
