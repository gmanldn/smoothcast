"""Smoke tests for demo_cast_helper (#2825): catt stand-in, fail closed, loopback only."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import castctl
import demo_cast_helper
import demo_mode


@pytest.fixture
def backend(monkeypatch):
    log = {"scan": [], "command": []}
    monkeypatch.setattr(demo_mode, "active", lambda env=None: True)
    monkeypatch.setattr(castctl, "scan", lambda timeout=30: log["scan"].append(timeout) or [])
    monkeypatch.setattr(demo_cast_helper.time, "sleep", lambda s: None)

    def command(device, *args, timeout=12):
        log["command"].append((device, args))
        return log.get("result", (True, ""))

    monkeypatch.setattr(castctl, "command", command)
    return log


def test_refuses_without_demo_mode_and_touches_no_backend(monkeypatch, capsys):
    called = []
    monkeypatch.setattr(demo_mode, "active", lambda env=None: False)
    monkeypatch.setattr(castctl, "scan", lambda *a, **k: called.append("scan"))
    monkeypatch.setattr(castctl, "command", lambda *a, **k: called.append("command"))
    assert demo_cast_helper.main(["-d", "TV", "cast", "http://127.0.0.1/x"]) == 2
    assert called == [] and "demo mode" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["-d"], ["-d", "TV"], ["TV", "cast", "x"],
                                  ["--device", "TV", "cast"], ["-D", "TV", "cast"]])
def test_malformed_argv_exits_2_without_backend(argv, backend, capsys):
    assert demo_cast_helper.main(argv) == 2
    assert backend["scan"] == [] and backend["command"] == []
    assert "usage" in capsys.readouterr().err


def test_catt_style_argv_is_forwarded_to_demo_backend(backend):
    argv = ["-d", "Demo TV", "cast", "http://127.0.0.1:8000/m.mp4", "--subtitles", "s.vtt"]
    assert demo_cast_helper.main(argv) == 0
    assert backend["scan"] == [8]
    assert backend["command"] == [("Demo TV", ("cast", "http://127.0.0.1:8000/m.mp4",
                                               "--subtitles", "s.vtt"))]


def test_refusal_from_backend_is_nonzero_with_message(backend, monkeypatch, capsys):
    backend["result"] = (False, "boom")
    clock = iter([0.0, 1.0, 100.0, 200.0])
    monkeypatch.setattr(demo_cast_helper.time, "monotonic", lambda: next(clock))
    assert demo_cast_helper.main(["-d", "TV", "cast", "x"]) == 1
    assert "boom" in capsys.readouterr().err
    assert len(backend["command"]) >= 1


def test_transient_failure_is_retried_then_succeeds(backend, monkeypatch):
    results = iter([(False, "not ready"), (True, "")])
    monkeypatch.setattr(castctl, "command",
                        lambda d, *a, timeout=12: backend["command"].append(d) or next(results))
    assert demo_cast_helper.main(["-d", "TV", "cast", "x"]) == 0
    assert len(backend["command"]) == 2


def test_empty_failure_message_gets_default(backend, monkeypatch, capsys):
    backend["result"] = (False, "")
    clock = iter([0.0, 100.0, 200.0])
    monkeypatch.setattr(demo_cast_helper.time, "monotonic", lambda: next(clock))
    assert demo_cast_helper.main(["-d", "TV", "cast", "x"]) == 1
    assert "refused" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["192.168.1.20", "10.0.0.5", "8.8.8.8", "tv.local", "", "0.0.0.0"])
def test_non_loopback_receiver_target_is_rejected(host, monkeypatch):
    monkeypatch.setenv(demo_mode.TARGET_ENV, f"{host}\n8009\nTV")
    with pytest.raises(demo_mode.DemoModeError):
        demo_mode.demo_target()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_loopback_receiver_target_is_accepted(host, monkeypatch):
    monkeypatch.setenv(demo_mode.TARGET_ENV, f"{host}\n8009\nTV")
    assert demo_mode.demo_target() == (host, 8009, "TV")
