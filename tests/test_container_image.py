"""Container image definition and entry point for the windowless room (#9942).

No image is built here: the definition is checked statically, and the entry point's
decisions are exercised directly, including a real loopback health check.
"""
from __future__ import annotations

import http.server
import importlib.util
import json
import re
import shlex
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
DIR = REPO / "packaging" / "container"
sys.path.insert(0, str(REPO / "src"))
import library_folders

_SPEC = importlib.util.spec_from_file_location("smoothcast_container_entry", DIR / "entrypoint.py")
entry = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(entry)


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
    assert json.loads(one("VOLUME")) == ["/config", "/media"]
    assert any(k == "COPY" and shlex.split(v) == ["packaging/container/entrypoint.py", script] for k, v in instructions())
    env = one("ENV")
    assert "XDG_CONFIG_HOME=/config" in env and "XDG_CACHE_HOME=/cache" in env
    assert f"SMOOTHCAST_PORTAL_PORT={entry.DEFAULT_PORT}" in env and one("EXPOSE") == str(entry.DEFAULT_PORT)
    assert entry.MEDIA == Path("/media") and entry.APP_DIR == "cast-control"


def test_compose_uses_host_networking_a_named_config_volume_and_read_only_media():
    yaml = pytest.importorskip("yaml")
    service = yaml.safe_load((DIR / "compose.yaml").read_text(encoding="utf-8"))["services"]["smoothcast"]
    assert service["network_mode"] == "host" and "ports" not in service
    assert service["build"] == {"context": "../..", "dockerfile": "packaging/container/Containerfile"}
    assert "smoothcast-config:/config" in service["volumes"]
    assert any(str(v).endswith(":/media:ro") for v in service["volumes"])
    assert "privileged" not in service and "cap_add" not in service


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
    assert "--network host" in script and "-lt 10" in script and "curl" in script
    assert not re.search(r"\b(push|login)\b", script)                # publishing is an owner action
