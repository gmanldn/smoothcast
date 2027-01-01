"""Container image definition and entry point for the windowless room (#9942).

No image is built here: the definition is checked statically, and the entry point's
decisions are exercised directly, including a real loopback health check. The build and
the running container are proved by ``scripts/ci/container_check.py`` in the hosted job.
"""
from __future__ import annotations

import http.server
import importlib.util
import json
import re
import shlex
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
DIR = REPO / "packaging" / "container"
sys.path.insert(0, str(REPO / "src"))
import library_folders
import settings

sys.path.insert(0, str(REPO / "scripts" / "ci"))
import container_check

_SPEC = importlib.util.spec_from_file_location("smoothcast_container_entry", DIR / "entrypoint.py")
entry = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(entry)


@pytest.fixture(autouse=True)
def on_the_home_network(monkeypatch):
    """Where the tests themselves run must not change what they read; tests may run in a container."""
    monkeypatch.setattr(entry, "own_network", lambda: False)


def instructions():
    text = (DIR / "Containerfile").read_text(encoding="utf-8")
    joined = re.sub(r"\\\n\s*", " ", text)
    return [(m.group(1).upper(), m.group(2).strip())
            for m in re.finditer(r"^(?!#)\s*([A-Za-z]+)\s+(.+)$", joined, re.M)]


def one(name):
    found = [value for key, value in instructions() if key == name]
    assert len(found) == 1, f"expected exactly one {name}, found {found}"
    return found[0]


def test_definition_is_pinned_unprivileged_and_self_contained():
    base = one("FROM")
    assert re.fullmatch(r"docker\.io/library/python:3\.\d+-slim-[a-z]+", base), base     # no floating tag
    steps = instructions()
    assert steps[-1][0] == "ENTRYPOINT"
    assert one("USER") == "smoothcast" and [k for k, _ in steps].index("USER") > max(
        i for i, (k, _) in enumerate(steps) if k == "RUN")                               # nothing runs as root after it
    assert not any(k == "ADD" for k, _ in steps)
    assert not any(k == "RUN" and re.search(r"curl|wget|https?://", v) for k, v in steps)
    assert any(k == "RUN" and "ffmpeg" in v and "--no-install-recommends" in v for k, v in steps)
    assert any(k == "RUN" and "pip install --no-cache-dir /src" in v for k, v in steps)


def test_entry_point_health_check_and_volumes_agree_with_the_script():
    script = "/usr/local/bin/smoothcast-container"
    assert json.loads(one("ENTRYPOINT")) == ["python", script]
    assert json.loads(one("HEALTHCHECK").split("CMD", 1)[1]) == ["python", script, "--healthcheck"]
    assert json.loads(one("VOLUME")) == ["/config", "/cache"]     # media is mounted, never an empty volume
    assert any(k == "COPY" and shlex.split(v) == ["packaging/container/entrypoint.py", script] for k, v in instructions())
    env = one("ENV")
    assert "XDG_CONFIG_HOME=/config" in env and "XDG_CACHE_HOME=/cache" in env
    assert f"SMOOTHCAST_PORTAL_PORT={entry.DEFAULT_PORT}" in env and one("EXPOSE") == f"{entry.DEFAULT_PORT} {entry.TV_APPS_PORT}"
    assert "SMOOTHCAST_TV_APPS" not in env                        # off as in the app, and the saved switch still counts
    assert entry.MEDIA == Path("/media") and entry.APP_DIR == "cast-control"


def test_compose_uses_host_networking_a_named_config_volume_and_read_only_media():
    yaml = pytest.importorskip("yaml")
    service = yaml.safe_load((DIR / "compose.yaml").read_text(encoding="utf-8"))["services"]["smoothcast"]
    assert service["network_mode"] == "host" and "ports" not in service
    assert service["build"] == {"context": "../..", "dockerfile": "packaging/container/Containerfile"}
    assert {"smoothcast-config:/config", "smoothcast-cache:/cache"} <= set(service["volumes"])
    assert service["stop_grace_period"] == "30s"                     # a stop can wait for a search for TVs
    assert service["environment"]["SMOOTHCAST_TV_APPS"] == "${SMOOTHCAST_TV_APPS:-}"
    assert any(str(v).endswith(":/media:ro") for v in service["volumes"])
    assert "privileged" not in service and "cap_add" not in service


@pytest.mark.parametrize("name,media,user,context", [
    ("truenas", "/mnt/tank/media", "568:568", "https://github.com/gmanldn/smoothcast.git#develop"),
    ("unraid", "/mnt/user/media", "99:100", "https://github.com/gmanldn/smoothcast.git#develop"),
    ("synology", "/volume1/video", "1026:100", "."),
    ("casaos", "/DATA/Media", None, None),                           # CasaOS starts images and never builds them
])
def test_a_nas_file_can_be_pasted_as_it_is_and_names_no_published_image(name, media, user, context):
    yaml = pytest.importorskip("yaml")
    text = (DIR / "nas" / f"{name}.yaml").read_text(encoding="utf-8")
    file = yaml.safe_load(text)
    service = file["services"]["smoothcast"]
    assert "${" not in text                                          # a pasted file has no shell to fill it in
    assert service["image"] == "smoothcast:local" and service["network_mode"] == "host"
    assert service.get("user") == user and (service.get("build") or {}).get("context") == context
    assert context is None or service["build"]["dockerfile"] == "packaging/container/Containerfile"
    assert service["volumes"] == ["smoothcast-config:/config", "smoothcast-cache:/cache", f"{media}:/media:ro"]
    assert set(file["volumes"]) == {"smoothcast-config", "smoothcast-cache"}
    assert service["stop_grace_period"] == "30s" and "privileged" not in service
    assert service["environment"] == {"SMOOTHCAST_PIN": "", "SMOOTHCAST_TV_APPS": "", "SMOOTHCAST_TV_APPS_PORT": str(entry.TV_APPS_PORT)}
    if name == "casaos":
        assert file["x-casaos"]["main"] == "smoothcast" and file["x-casaos"]["port_map"] == str(entry.DEFAULT_PORT)


@pytest.mark.parametrize("env,detected,expected", [
    ({}, "192.168.1.20", ("192.168.1.20", 8666)),
    ({"SMOOTHCAST_PORTAL_BIND": "10.0.0.5", "SMOOTHCAST_PORTAL_PORT": "9000"}, "192.168.1.20", ("10.0.0.5", 9000)),
    ({"SMOOTHCAST_PORTAL_BIND": " 127.0.0.1 "}, "192.168.1.20", ("127.0.0.1", 8666)),
    ({"SMOOTHCAST_PORTAL_PORT": ""}, "172.16.4.4", ("172.16.4.4", 8666)),
])
def test_bind_prefers_the_owner_s_choice_then_the_lan_address(env, detected, expected):
    assert entry.choose_bind(env, lambda: detected) == expected


@pytest.mark.parametrize("env,detected,words", [
    ({"SMOOTHCAST_PORTAL_BIND": "0.0.0.0"}, "192.168.1.20", "Refusing to serve"),
    ({"SMOOTHCAST_PORTAL_BIND": "8.8.8.8"}, "192.168.1.20", "Refusing to serve"),
    ({}, "1.1.1.1", "Refusing to serve"),                           # a public address found by detection
    ({"SMOOTHCAST_PORTAL_BIND": "nas.local"}, "192.168.1.20", "must be an IPv4 address"),
    ({"SMOOTHCAST_PORTAL_BIND": "::1"}, "192.168.1.20", "must be an IPv4 address"),
    ({"SMOOTHCAST_PORTAL_PORT": "80"}, "192.168.1.20", "port from 1024 to 65535"),
    ({"SMOOTHCAST_PORTAL_PORT": "99999"}, "192.168.1.20", "port from 1024 to 65535"),
    ({"SMOOTHCAST_PORTAL_PORT": "8666; rm -rf /"}, "192.168.1.20", "port from 1024 to 65535"),
])
def test_bind_refuses_public_unspecified_and_malformed_values(env, detected, words):
    with pytest.raises(SystemExit) as stop:
        entry.choose_bind(env, lambda: detected)
    assert words in str(stop.value)


def test_first_run_shares_the_media_folder_in_a_form_the_room_accepts(tmp_path):
    env, media = {"XDG_CONFIG_HOME": str(tmp_path / "config")}, tmp_path / "media"
    media.mkdir()
    assert entry.seed_media(env, media) is True
    written = json.loads((tmp_path / "config" / "cast-control" / "config.json").read_text(encoding="utf-8"))
    folders = library_folders.load(written)                            # the room's own loader
    assert [(f.path, f.label, f.kind, f.shared) for f in folders] == [(str(media), "Media", "auto", True)]
    assert list((tmp_path / "config" / "cast-control").iterdir()) == [tmp_path / "config" / "cast-control" / "config.json"]


def test_an_existing_config_or_a_missing_media_folder_is_left_alone(tmp_path):
    env, media = {"XDG_CONFIG_HOME": str(tmp_path / "config")}, tmp_path / "media"
    assert entry.seed_media(env, media) is False and not (tmp_path / "config").exists()      # nothing mounted
    media.mkdir()
    target = tmp_path / "config" / "cast-control" / "config.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"portal_port": 9000}', encoding="utf-8")
    assert entry.seed_media(env, media) is False
    assert target.read_text(encoding="utf-8") == '{"portal_port": 9000}'


def test_plan_sets_the_room_up_and_says_how_to_reach_it(tmp_path, monkeypatch):
    monkeypatch.setattr(entry.os, "geteuid", lambda: 1000, raising=False)  # Windows has none
    media = tmp_path / "media"
    media.mkdir()
    env = {"XDG_CONFIG_HOME": str(tmp_path / "config"), "PATH": "/usr/bin"}
    decided = entry.plan(env, lambda: "192.168.1.20", media)
    assert decided["argv"] == ["smoothcast", "--core"]
    out = decided["env"]
    assert out["SMOOTHCAST_PORTAL_BIND"] == "192.168.1.20" and out["SMOOTHCAST_PORTAL_PORT"] == "8666"
    assert re.fullmatch(r"\d{6}", out["SMOOTHCAST_PIN"]) and out["PATH"] == "/usr/bin"
    import portal
    assert entry.PIN_LENGTH == portal.PIN_LENGTH == len(portal.new_pin())
    assert decided["lines"][0] == "SmoothCast room: http://192.168.1.20:8666/"
    assert out["SMOOTHCAST_PIN"] in decided["lines"][1] and "Sharing" in decided["lines"][2]
    assert "SMOOTHCAST_PIN" not in env                                  # the caller's mapping is not changed


def test_a_chosen_pin_is_kept_and_never_printed_and_no_pin_mode_makes_none(tmp_path, monkeypatch):
    monkeypatch.setattr(entry.os, "geteuid", lambda: 1000, raising=False)  # Windows has none
    base = {"XDG_CONFIG_HOME": str(tmp_path / "config")}
    chosen = entry.plan({**base, "SMOOTHCAST_PIN": "738291"}, lambda: "10.1.1.1", tmp_path / "none")
    assert chosen["env"]["SMOOTHCAST_PIN"] == "738291" and not any("738291" in line for line in chosen["lines"])
    assert any("No media folder is mounted" in line for line in chosen["lines"])
    open_room = entry.plan({**base, "SMOOTHCAST_PORTAL_PIN_REQUIRED": "0"}, lambda: "10.1.1.1", tmp_path / "none")
    assert "SMOOTHCAST_PIN" not in open_room["env"] and not any("PIN" in line for line in open_room["lines"])


@pytest.mark.parametrize("pin", ["1234", "1234567", "12a456", "１２３４５６", "123 456"])
def test_a_pin_the_sign_in_could_never_accept_is_refused_at_start(tmp_path, monkeypatch, pin):
    monkeypatch.setattr(entry.os, "geteuid", lambda: 1000, raising=False)  # Windows has none
    with pytest.raises(SystemExit) as stop:
        entry.plan({"XDG_CONFIG_HOME": str(tmp_path / "config"), "SMOOTHCAST_PIN": pin}, lambda: "10.1.1.1", tmp_path / "none")
    assert "exactly 6 digits" in str(stop.value) and pin not in str(stop.value)
    assert not (tmp_path / "config").exists()


def test_running_as_root_stops_before_anything_is_written(tmp_path, monkeypatch):
    monkeypatch.setattr(entry.os, "geteuid", lambda: 0, raising=False)  # Windows has none
    media = tmp_path / "media"
    media.mkdir()
    with pytest.raises(SystemExit) as stop:
        entry.plan({"XDG_CONFIG_HOME": str(tmp_path / "config")}, lambda: "10.1.1.1", media)
    assert "not root" in str(stop.value) and not (tmp_path / "config").exists()


def test_any_user_a_nas_picks_can_write_settings_and_converted_video():
    assert any(k == "RUN" and "chmod 1777 /config /cache" in v for k, v in instructions())
    assert "HOME=/cache " in one("ENV") + " "                       # converted video goes under the home folder


def test_a_room_only_this_computer_can_open_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(entry.os, "geteuid", lambda: 1000, raising=False)  # Windows has none
    env = {"XDG_CONFIG_HOME": str(tmp_path / "config"), "SMOOTHCAST_PIN": "738291"}
    alone = entry.plan(env, lambda: "127.0.0.1", tmp_path / "none")["lines"]
    house = entry.plan(env, lambda: "192.168.1.20", tmp_path / "none")["lines"]
    assert "host networking" in alone[1] and not any("host networking" in line for line in house)


@pytest.mark.parametrize("forced", ["", " ", "0", "1"])
@pytest.mark.parametrize("saved", [None, {}, {"tv_apps": True}, {"tv_apps": False}, {"tv_apps": "yes"}, []])
def test_the_log_and_the_room_agree_on_whether_tv_apps_are_on(tmp_path, forced, saved):
    env = {"XDG_CONFIG_HOME": str(tmp_path), "SMOOTHCAST_TV_APPS": forced}
    if saved is not None:
        (tmp_path / "cast-control").mkdir()
        (tmp_path / "cast-control" / "config.json").write_text(json.dumps(saved), encoding="utf-8")
    assert entry.tv_apps_wanted(env) is settings.tv_apps_wanted(saved if isinstance(saved, dict) else {}, env)


def tv_lines(private=False, **env):
    return entry.tv_apps_lines({"SMOOTHCAST_TV_APPS": "1", **env}, "127.0.0.1", 8666, private)


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as probe:
        return probe.getsockname()[1]


def test_the_log_says_what_to_type_on_the_tv_and_how_to_sign_in():
    port = str(free_port())
    where, sign_in = tv_lines(SMOOTHCAST_TV_APPS_PORT=port)
    assert f"enter http://127.0.0.1:{port} as the server" in where and "room PIN as the password" in sign_in
    assert "no password" in tv_lines(SMOOTHCAST_TV_APPS_PORT=port, SMOOTHCAST_PORTAL_PIN_REQUIRED="0")[1]
    (off,) = tv_lines(SMOOTHCAST_TV_APPS="0")
    assert "off" in off and "SMOOTHCAST_TV_APPS=1" in off
    import tv_apps
    assert entry.TV_APPS_PORT == tv_apps.DEFAULT_PORT


def test_a_port_another_server_holds_is_said_with_the_setting_that_changes_it():
    with socket.create_server(("127.0.0.1", 0)) as jellyfin:
        port = jellyfin.getsockname()[1]
        (line,) = tv_lines(SMOOTHCAST_TV_APPS_PORT=str(port))
    assert "NOT STARTED" in line and f"Port {port} is already used" in line and "SMOOTHCAST_TV_APPS_PORT" in line
    assert "http://" not in line                                    # no address that would lead to the other server
    assert entry.port_taken("192.0.2.1", port) is False             # not this computer's address: another mistake


@pytest.mark.parametrize("env,words", [
    ({"SMOOTHCAST_TV_APPS": "true"}, "must be 1 (on) or 0 (off)"),
    ({"SMOOTHCAST_TV_APPS_PORT": "80"}, "SMOOTHCAST_TV_APPS_PORT must be a port from 1024"),
    ({"SMOOTHCAST_TV_APPS_PORT": "8666"}, "must be different"),
])
def test_a_tv_apps_setting_that_cannot_work_stops_the_start_in_one_line(env, words):
    with pytest.raises(SystemExit) as stop:
        tv_lines(**env)
    assert words in str(stop.value)


def test_without_host_networking_the_log_offers_no_address_a_tv_could_not_open(tmp_path, monkeypatch):
    monkeypatch.setattr(entry.os, "geteuid", lambda: 1000, raising=False)  # Windows has none
    monkeypatch.setattr(entry, "own_network", lambda: True)
    env = {"XDG_CONFIG_HOME": str(tmp_path / "config"), "SMOOTHCAST_PIN": "738291", "SMOOTHCAST_TV_APPS": "1"}
    lines = entry.plan(env, lambda: "172.17.0.2", tmp_path / "none")["lines"]
    assert "--network host" in lines[1] and "no TV" in lines[1]
    (tv,) = [line for line in lines if line.startswith("TV apps:")]
    assert "not with host networking" in tv and "172.17.0.2" not in tv and "<this computer's address>:8096" in tv


@pytest.mark.parametrize("cards,private", [
    ({"eth0": ""}, True),                                            # an ordinary container: one end of a cable
    ({"eth0": "device"}, False),                                     # host networking: a real card
    ({"eth0": "", "docker0": "bridge"}, False),                      # the same where the host is itself a container
    ({"eth0": "DEVTYPE=macvlan"}, False),                            # a container with its own address at home
    ({}, False),                                                     # no network, or nothing to read: say nothing
])
def test_host_networking_is_told_from_a_network_of_the_container_s_own(tmp_path, cards, private):
    own_network = importlib.util.module_from_spec(_SPEC)
    _SPEC.loader.exec_module(own_network)                            # the fixture replaced the one in ``entry``
    for name, mark in {"lo": "", **cards}.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "uevent").write_text(f"INTERFACE={name}\n{mark if '=' in mark else ''}", encoding="utf-8")
        if mark and "=" not in mark:
            (tmp_path / name / mark).mkdir()
    assert own_network.own_network(tmp_path) is private
    assert own_network.own_network(tmp_path / "nothing") is False


@pytest.mark.parametrize("make,words", [
    (lambda media: None, "No media folder is mounted"),
    (lambda media: media.mkdir(), "is empty"),
    (lambda media: (media / "Films").mkdir(parents=True), None),
])
def test_the_log_says_when_there_is_nothing_to_play(tmp_path, make, words):
    make(tmp_path / "media")
    said = entry.media_problem(tmp_path / "media")
    assert said is None if words is None else words in said


@pytest.mark.skipif(sys.platform == "win32", reason="the container is Linux; Windows has no user ids")
def test_folders_this_user_cannot_use_are_named_with_the_fix(tmp_path, monkeypatch):
    closed = {str(tmp_path / "media" / "Films"), str(tmp_path / "config")}
    for folder in closed:
        Path(folder).mkdir(parents=True)
    real = entry.os.access                                              # tests may run as root, who can open anything
    monkeypatch.setattr(entry.os, "access", lambda path, mode: str(path) not in closed and real(path, mode))
    assert "Films" in (said := entry.media_problem(tmp_path / "media")) and "user: \"uid:gid\"" in said
    monkeypatch.setattr(entry.os, "geteuid", lambda: 1000)
    with pytest.raises(SystemExit) as stop:
        entry.plan({"XDG_CONFIG_HOME": str(tmp_path / "config")}, lambda: "10.1.1.1", tmp_path / "media")
    assert "is not writable by user" in str(stop.value) and "chown" in str(stop.value)
    assert not list((tmp_path / "config").iterdir())


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="other systems name their own installer")
def test_the_room_in_a_container_does_not_offer_an_update_it_cannot_do(tmp_path):
    import portal_update_runner
    import update_action
    hosted = SimpleNamespace(host=SimpleNamespace(cfg={}), server=SimpleNamespace())
    portal_update_runner.attach_daemon(hosted, None, None, {}, root=tmp_path)
    assert isinstance(hosted.server.update_runner, update_action.UnavailableRunner)
    assert "build the image again" in hosted.server.update_runner.snapshot()["message"]


def test_the_container_check_reports_each_step_and_fails_if_any_did(capsys):
    def broken():
        raise AssertionError("no answer")
    assert container_check.run([("one", lambda: "fine"), ("two", broken), ("three", lambda: None)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in lines] == ["PASS", "FAIL", "PASS"] and lines[1].endswith("no answer")


def test_the_container_check_is_cut_off_from_the_network_and_cleans_up(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(container_check, "docker", lambda *args, **_: calls.append(args) or "")
    monkeypatch.setattr(container_check, "checks", lambda bench, _expected: [("starts", bench.start)])
    monkeypatch.setattr(container_check, "until", lambda *_args: True)
    assert container_check.main(["--image", "made:before", "--media", str(tmp_path)]) == 0
    network, run = calls[0], next(call for call in calls if call[0] == "run")
    assert network[:3] == ("network", "create", "--internal") and network[-1] in run
    assert f"{tmp_path.resolve()}:/media:ro" in run and "--privileged" not in run and "host" not in run
    assert [call[:2] for call in calls[-3:]] == [("rm", "-fv"), ("volume", "rm"), ("network", "rm")]
    assert not {"push", "login", "build"} & {call[0] for call in calls}


def test_health_check_passes_only_while_something_answers_with_the_room_page():
    class Page(http.server.BaseHTTPRequestHandler):
        status = 200

        def do_GET(self):
            self.send_response(self.status)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {"SMOOTHCAST_PORTAL_BIND": "127.0.0.1", "SMOOTHCAST_PORTAL_PORT": str(port)}
    try:
        assert entry.healthy(env) is True
        Page.status = 503
        assert entry.healthy(env) is False
    finally:
        server.shutdown()
        server.server_close()
    assert entry.healthy(env, timeout=1.0) is False                      # nothing listening any more


def test_ci_job_builds_and_fetches_the_room_page_without_publishing():
    yaml = pytest.importorskip("yaml")
    flow = REPO / ".github" / "workflows" / "advisory-lanes.yml"
    job = yaml.safe_load(flow.read_text(encoding="utf-8"))["jobs"]["container-image"]
    script = "\n".join(step.get("run", "") for step in job["steps"])
    assert "docker build -f packaging/container/Containerfile" in script
    assert "scripts/ci/container_check.py --image smoothcast:ci" in script
    assert "--network host" in script and "-lt 10" in script and "curl" in script
    assert not re.search(r"\b(push|login)\b", script)                # publishing is an owner action
