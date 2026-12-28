"""bounce.py decision table and no-mutation guarantees (#626). No GUI, no network."""
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

SPEC = importlib.util.spec_from_file_location("bounce", Path(__file__).resolve().parents[1] / "bounce.py")
bounce = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bounce)

A, B = "a" * 40, "b" * 40


def plan(**kw):
    base = dict(head=A, target=B, dirty=False, ancestor=True, running=False)
    base.update(kw)
    return bounce.decide(**base)[0]


@pytest.mark.parametrize("kw,action", [
    ({}, "update"),
    ({"running": True}, "defer"),
    ({"target": A}, "start"),
    ({"target": A, "running": True}, "noop"),
    ({"target": A, "running": True, "restart": True}, "defer"),
    ({"dirty": True}, "refuse"),
    ({"dirty": None}, "refuse"),
    ({"ancestor": False}, "refuse"),
    ({"ancestor": None}, "refuse"),
    ({"head": None}, "refuse"),
    ({"target": None}, "refuse"),
])
def test_decision_table(kw, action):
    assert plan(**kw) == action


def test_running_primary_is_never_stopped():
    assert "waiting for the running SmoothCast" in bounce.decide(
        head=A, target=B, dirty=False, ancestor=True, running=True)[1]


def _git(cwd, *a):
    subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True)


def test_dry_run_changes_nothing_and_does_not_launch(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
    monkeypatch.setattr(bounce, "ROOT", repo)
    monkeypatch.setattr(bounce, "_running", lambda: False)
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(1))
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    assert bounce.main(["--local", "--dry-run"]) == 0
    assert not launched
    assert head in subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True)
    assert "starting SmoothCast" in capsys.readouterr().out


def test_offline_fetch_leaves_everything_alone(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    monkeypatch.setattr(bounce, "ROOT", repo)
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(1))
    assert bounce.main([]) == 1
    assert not launched
    assert "untouched" in capsys.readouterr().out


def test_git_commands_ignore_invoking_repository_overrides(monkeypatch):
    for key, value in {
        "GIT_DIR": "/tmp/foreign/.git",
        "GIT_WORK_TREE": "/tmp/foreign",
        "GIT_INDEX_FILE": "/tmp/foreign/index",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "remote.origin.url",
        "GIT_CONFIG_VALUE_0": "file:///tmp/foreign.git",
    }.items():
        monkeypatch.setenv(key, value)
    seen = {}

    def run(command, **kwargs):
        seen.update(command=command, **kwargs)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(bounce.subprocess, "run", run)
    assert bounce._git("rev-parse", "HEAD") is not None

    assert seen["command"][:3] == ["git", "-C", str(bounce.ROOT)]
    assert not any(key in seen["env"] for key in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"))
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert seen["env"]["GIT_ASKPASS"] == "true"
    assert seen["env"]["LC_ALL"] == "C"


def test_untracked_checkout_file_refuses_update_before_merge_or_launch(monkeypatch, capsys):
    commands = []

    def git(*args, **kwargs):
        commands.append(args)
        if args[0] == "status":
            return subprocess.CompletedProcess(args, 0, "?? local-notes.py\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(bounce, "_git", git)
    monkeypatch.setattr(bounce, "_out", lambda *args: A if args[-1] == "HEAD" else B)
    monkeypatch.setattr(bounce, "_saved_playback", lambda: False)
    monkeypatch.setattr(bounce, "_running", lambda: False)
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(True))

    assert bounce.main([]) == 1
    assert not launched
    assert not any(command and command[0] == "merge" for command in commands)
    assert "local changes" in capsys.readouterr().out


@pytest.mark.parametrize("config,expected", [
    ({"update_channel": "main"}, "main"),
    ({"update_channel": "develop"}, "develop"),
    ({"update_channel": "other"}, "develop"),
    ({}, "develop"),
    ([], "develop"),
])
def test_configured_channel_uses_validated_user_setting(tmp_path, monkeypatch, config, expected):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "src"))
    import paths
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")

    assert bounce._configured_channel() == expected


def test_idle_update_activates_managed_generation_without_checkout_merge(monkeypatch):
    commands = []

    def git(*args, **kwargs):
        commands.append(args)
        if args[0] == "status":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(bounce, "_configured_channel", lambda: "main")
    monkeypatch.setattr(bounce, "_git", git)
    monkeypatch.setattr(bounce, "_out", lambda *args: A if args[-1] == "HEAD" else B)
    monkeypatch.setattr(bounce, "_saved_playback", lambda: False)
    monkeypatch.setattr(bounce, "_running", lambda: False)
    monkeypatch.setattr(bounce, "_trusted_provenance", lambda _target: True)
    monkeypatch.setattr(bounce, "_run_managed_update", lambda target, *, handoff: ("activated", Path("install")))
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(True))

    assert bounce.main([]) == 0
    assert ("fetch", "--quiet", "origin", "main") in commands
    assert not any(command and command[0] == "merge" for command in commands)
    assert launched == [True]


def test_configured_main_with_untrusted_provenance_fails_before_activation(monkeypatch, capsys):
    commands = []

    def git(*args, **kwargs):
        commands.append(args)
        if args[0] == "status":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(bounce, "_configured_channel", lambda: "main")
    monkeypatch.setattr(bounce, "_git", git)
    monkeypatch.setattr(bounce, "_out", lambda *args: A if args[-1] == "HEAD" else B)
    monkeypatch.setattr(bounce, "_saved_playback", lambda: False)
    monkeypatch.setattr(bounce, "_running", lambda: False)
    monkeypatch.setattr(bounce, "_trusted_provenance", lambda _target: False)
    activated = []
    monkeypatch.setattr(
        bounce, "_run_managed_update",
        lambda *args, **kwargs: activated.append(True) or ("activated", Path("install")),
    )
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(True))

    assert bounce.main([]) == 1
    assert ("fetch", "--quiet", "origin", "main") in commands
    assert not activated
    assert not launched
    assert "trusted signed provenance" in capsys.readouterr().out


@pytest.mark.parametrize("kw,action", [
    ({"running": True, "playback": True, "handoff": True}, "handoff"),
    ({"running": True, "playback": True, "handoff": False}, "defer"),
    ({"target": A, "running": True, "playback": True, "handoff": True, "restart": True}, "handoff"),
    ({"target": A, "running": True, "playback": True, "handoff": True}, "noop"),
    ({"running": True, "handoff": True, "dirty": True}, "refuse"),
    ({"running": True, "handoff": True, "ancestor": False}, "refuse"),
])
def test_handoff_only_for_qualified_streams(kw, action):
    assert plan(**kw) == action


def _session(tmp_path, monkeypatch, body):
    (tmp_path / ".cache" / "cast-control").mkdir(parents=True)
    (tmp_path / ".cache" / "cast-control" / "session.json").write_text(body)
    monkeypatch.setattr(bounce.Path, "home", classmethod(lambda cls: tmp_path))


def test_qualified_handoff_table(tmp_path, monkeypatch):
    _session(tmp_path, monkeypatch, '{"mode": "direct"}')
    assert bounce.qualified_handoff() is True
    _session_dir = tmp_path / ".cache" / "cast-control" / "session.json"
    for body in ('{"mode": "dlna"}', '{"mode": "local"}', "{broken", '{"mode": "transcode", "server_pid": 0, "ffmpeg_pid": 0}'):
        _session_dir.write_text(body)
        assert bounce.qualified_handoff() is False, body


def test_handoff_defers_service_owned_encoder(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _session(tmp_path, monkeypatch, '{"mode":"transcode","server_pid":21,"ffmpeg_pid":22}')
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    import launch
    import startup_cleanup

    monkeypatch.setattr(startup_cleanup, "discover", lambda: [
        SimpleNamespace(pid=21, kind="server"), SimpleNamespace(pid=22, kind="encoder"),
    ])
    monkeypatch.setattr(launch, "systemd_service_cgroup", lambda pid: "/example.service" if pid == 22 else None)
    assert not bounce.qualified_handoff()
    monkeypatch.setattr(launch, "systemd_service_cgroup", lambda pid: None)
    assert bounce.qualified_handoff()


def test_failed_handoff_clears_intent_and_leaves_primary(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "src"))
    import launch
    import paths
    import restart_intent
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [4242])      # never exits
    monkeypatch.setattr(paths, "cache_dir", lambda home=None: tmp_path)
    monkeypatch.setattr(bounce.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0))
    assert bounce._handoff_quit(timeout=0.3) is False
    assert not (tmp_path / restart_intent.NAME).exists()


def test_quit_request_timeout_keeps_intent_and_refuses_replacement(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "src"))
    import launch
    import paths
    import restart_intent

    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [4242])
    monkeypatch.setattr(paths, "cache_dir", lambda home=None: tmp_path)
    monkeypatch.setattr(bounce.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("quit", 30)))

    assert bounce._handoff_quit() is False
    assert restart_intent.pending(tmp_path, 4242)


def test_failed_handoff_does_not_launch_replacement(monkeypatch, capsys):
    monkeypatch.setattr(bounce, "_out", lambda *args: A)
    monkeypatch.setattr(bounce, "_git", lambda *args, **kw: subprocess.CompletedProcess(args, 0, "", ""))
    monkeypatch.setattr(bounce, "_saved_playback", lambda: True)
    monkeypatch.setattr(bounce, "qualified_handoff", lambda: True)
    monkeypatch.setattr(bounce, "_running", lambda: True)
    monkeypatch.setattr(bounce, "_trusted_provenance", lambda _target: True)
    monkeypatch.setattr(bounce, "_run_handoff", lambda _target: ("handoff_failed", Path("install")))
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(True))

    assert bounce.main(["--local", "--restart"]) == 1
    assert not launched
    capsys.readouterr()


def test_preflight_failure_keeps_old_primary_and_playback(monkeypatch, capsys):
    monkeypatch.setattr(bounce, "_out", lambda *args: A)
    monkeypatch.setattr(bounce, "_git", lambda *args, **kw: subprocess.CompletedProcess(args, 0, "", ""))
    monkeypatch.setattr(bounce, "_saved_playback", lambda: True)
    monkeypatch.setattr(bounce, "qualified_handoff", lambda: True)
    monkeypatch.setattr(bounce, "_running", lambda: True)
    monkeypatch.setattr(bounce, "_trusted_provenance", lambda _target: True)
    monkeypatch.setattr(bounce, "_run_handoff", lambda _target: ("preflight_failed", None))
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(True))

    assert bounce.main(["--local", "--restart"]) == 1
    assert not launched
    capsys.readouterr()


def test_handoff_stages_before_quit_and_activates_after(monkeypatch, tmp_path):
    import contextlib
    import install_location
    import managed_probe
    import sc

    monkeypatch.setattr(sc, "_target", lambda: "linux")
    monkeypatch.setattr(sc, "_installed_root", lambda _platform: tmp_path / "install")
    events = []

    @contextlib.contextmanager
    def lock(installed):
        events.append(("lock+", installed))
        yield
        events.append(("lock-", installed))

    monkeypatch.setattr(install_location, "update_lock", lock)
    installed, runtime = tmp_path / "install", tmp_path / "install" / ".venv/bin/python"
    monkeypatch.setattr(managed_probe, "install_runtime", lambda _root: runtime)
    monkeypatch.setattr(bounce, "_stage_handoff_target",
                        lambda root, target, python: events.append(("stage", root, target, python)) or True)
    monkeypatch.setattr(bounce, "_handoff_quit", lambda: events.append(("quit",)) or True)
    monkeypatch.setattr(bounce, "_activate_handoff_target",
                        lambda root, target, python: events.append(("activate", root, target, python)) or True)

    state, root = bounce._run_handoff(A)

    assert (state, root) == ("activated", installed)
    assert events == [
        ("lock+", installed), ("stage", installed, A, runtime), ("quit",),
        ("activate", installed, A, runtime), ("lock-", installed),
    ]


def test_main_launches_only_after_handoff_transaction_activates(monkeypatch):
    monkeypatch.setattr(bounce, "_out", lambda *args: A)
    monkeypatch.setattr(bounce, "_git", lambda *args, **kw: subprocess.CompletedProcess(args, 0, "", ""))
    monkeypatch.setattr(bounce, "_saved_playback", lambda: True)
    monkeypatch.setattr(bounce, "qualified_handoff", lambda: True)
    monkeypatch.setattr(bounce, "_running", lambda: True)
    monkeypatch.setattr(bounce, "_trusted_provenance", lambda _target: True)
    monkeypatch.setattr(bounce, "_run_handoff", lambda _target: ("activated", Path("install")))
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(True))

    assert bounce.main(["--local", "--restart"]) == 0
    assert launched == [True]


def test_activation_failure_relaunches_current_generation(monkeypatch, capsys):
    monkeypatch.setattr(bounce, "_out", lambda *args: A)
    monkeypatch.setattr(bounce, "_git", lambda *args, **kw: subprocess.CompletedProcess(args, 0, "", ""))
    monkeypatch.setattr(bounce, "_saved_playback", lambda: True)
    monkeypatch.setattr(bounce, "qualified_handoff", lambda: True)
    monkeypatch.setattr(bounce, "_running", lambda: True)
    monkeypatch.setattr(bounce, "_trusted_provenance", lambda _target: True)
    monkeypatch.setattr(bounce, "_run_handoff", lambda _target: ("activation_failed", Path("install")))
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(True))

    assert bounce.main(["--local", "--restart"]) == 1
    assert launched == [True]
    assert "restarting the current generation" in capsys.readouterr().out


def test_quit_request_spawn_failure_clears_intent(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "src"))
    import launch
    import paths
    import restart_intent

    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [4242])
    monkeypatch.setattr(paths, "cache_dir", lambda home=None: tmp_path)
    monkeypatch.setattr(bounce.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("spawn failed")))

    assert bounce._handoff_quit() is False
    assert not (tmp_path / restart_intent.NAME).exists()


def test_two_primaries_refuse_handoff(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "src"))
    import launch
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [1, 2])
    assert bounce._handoff_quit(timeout=0.1) is False


def test_bounce_successor_explicitly_disables_browser(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bounce, "ROOT", tmp_path)
    monkeypatch.delenv("SMOOTHCAST_NO_BROWSER", raising=False)
    monkeypatch.setattr(bounce.subprocess, "Popen", lambda _args, **kw: calls.append(kw))
    bounce._launch()
    assert len(calls) == 1
    assert calls[0]["env"]["SMOOTHCAST_NO_BROWSER"] == "1"


def test_saved_playback_is_true_when_the_record_exists_or_cannot_be_read(tmp_path, monkeypatch):
    record = tmp_path / "session.json"
    monkeypatch.setattr(bounce, "_session_file", lambda: record)
    assert bounce._saved_playback() is False           # no record: nothing to protect
    record.write_text("{}")
    assert bounce._saved_playback() is True            # a saved session blocks a plain update

    class Unreadable:
        def stat(self):
            raise PermissionError("denied")

    monkeypatch.setattr(bounce, "_session_file", lambda: Unreadable())
    assert bounce._saved_playback() is True            # unknown ownership defers, never updates


def test_unreadable_process_table_counts_as_running(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    import launch

    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [])
    assert bounce._running() is False
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [7])
    assert bounce._running() is True

    def broken(**kw):
        raise OSError("process table unavailable")

    monkeypatch.setattr(launch, "gui_instances", broken)
    assert bounce._running() is True


def test_two_primaries_get_no_quit_request_and_no_intent(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "src"))
    import launch
    import paths
    import restart_intent

    asked = []
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [1, 2])
    monkeypatch.setattr(paths, "cache_dir", lambda home=None: tmp_path)
    monkeypatch.setattr(bounce.subprocess, "run", lambda *a, **k: asked.append(a))
    assert bounce._handoff_quit(timeout=0.1) is False
    assert asked == []
    assert not (tmp_path / restart_intent.NAME).exists()


def test_a_refused_quit_request_is_not_a_handoff_even_if_the_primary_vanishes(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "src"))
    import launch
    import paths
    import restart_intent

    seen = iter([[4242]])
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: next(seen, []))
    monkeypatch.setattr(paths, "cache_dir", lambda home=None: tmp_path)
    monkeypatch.setattr(bounce.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    assert bounce._handoff_quit(timeout=0.5) is False
    assert not (tmp_path / restart_intent.NAME).exists()


def _stage_doubles(monkeypatch, tmp_path, *, stamp="2026-12-01", staged_name=None, probe=True):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    import managed_generations
    import managed_probe
    import managed_source

    calls = []
    monkeypatch.setattr(managed_source, "commit_display_date", lambda root, sha: stamp)
    monkeypatch.setattr(managed_source, "export_manifest",
                        lambda root, sha, scratch: calls.append("export") or [])
    monkeypatch.setattr(managed_source, "require_free_space", lambda root, entries: None)
    monkeypatch.setattr(managed_generations, "stage_local_snapshot",
                        lambda *a, **k: calls.append("stage") or tmp_path / (staged_name or A))
    monkeypatch.setattr(managed_probe, "default_probe", lambda gen, **kw: probe)
    return calls


def test_staging_refuses_unverifiable_timestamp_before_exporting_anything(monkeypatch, tmp_path, capsys):
    calls = _stage_doubles(monkeypatch, tmp_path, stamp=None)
    assert bounce._stage_handoff_target(tmp_path, A, tmp_path / "py") is False
    assert calls == []
    assert "playback is untouched" in capsys.readouterr().out


def test_staging_refuses_a_generation_that_is_not_the_requested_sha(monkeypatch, tmp_path, capsys):
    _stage_doubles(monkeypatch, tmp_path, staged_name=B)
    assert bounce._stage_handoff_target(tmp_path, A, tmp_path / "py") is False
    assert "does not match" in capsys.readouterr().out


@pytest.mark.parametrize("probe", [False, None, 1])
def test_staging_requires_the_health_probe_to_return_exactly_true(monkeypatch, tmp_path, probe):
    _stage_doubles(monkeypatch, tmp_path, probe=probe)
    assert bounce._stage_handoff_target(tmp_path, A, tmp_path / "py") is False


def test_staging_accepts_a_verified_healthy_generation(monkeypatch, tmp_path):
    calls = _stage_doubles(monkeypatch, tmp_path)
    assert bounce._stage_handoff_target(tmp_path, A, tmp_path / "py") is True
    assert calls == ["export", "stage"]


def _managed_doubles(monkeypatch, tmp_path, *, runtime="py", installed="install"):
    import contextlib
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    import install_location
    import managed_probe
    import sc

    events = []
    root = tmp_path / installed if installed else None
    monkeypatch.setattr(sc, "_target", lambda: "linux")
    monkeypatch.setattr(sc, "_installed_root", lambda _platform: root)

    @contextlib.contextmanager
    def lock(path):
        yield

    monkeypatch.setattr(install_location, "update_lock", lock)
    monkeypatch.setattr(managed_probe, "install_runtime",
                        lambda _root: (tmp_path / runtime) if runtime else None)
    monkeypatch.setattr(bounce, "_stage_handoff_target",
                        lambda *a: events.append("stage") or True)
    monkeypatch.setattr(bounce, "_activate_handoff_target",
                        lambda *a: events.append("activate") or True)
    monkeypatch.setattr(bounce, "_running", lambda: False)
    monkeypatch.setattr(bounce, "_saved_playback", lambda: False)
    return events


def test_idle_managed_update_activates_only_after_staging(monkeypatch, tmp_path):
    events = _managed_doubles(monkeypatch, tmp_path)
    assert bounce._run_managed_update(A, handoff=False) == ("activated", (tmp_path / "install").resolve())
    assert events == ["stage", "activate"]


def test_managed_update_without_a_registered_install_changes_nothing(monkeypatch, tmp_path):
    events = _managed_doubles(monkeypatch, tmp_path, installed=None)
    assert bounce._run_managed_update(A, handoff=False) == ("preflight_failed", None)
    assert events == []


def test_managed_update_without_an_install_runtime_stages_nothing(monkeypatch, tmp_path):
    events = _managed_doubles(monkeypatch, tmp_path, runtime=None)
    state, _root = bounce._run_managed_update(A, handoff=False)
    assert state == "preflight_failed"
    assert events == []


@pytest.mark.parametrize("running,saved", [(True, False), (False, True)])
def test_plain_update_is_busy_when_the_app_or_a_saved_session_appears_first(monkeypatch, tmp_path, running, saved):
    events = _managed_doubles(monkeypatch, tmp_path)
    monkeypatch.setattr(bounce, "_running", lambda: running)
    monkeypatch.setattr(bounce, "_saved_playback", lambda: saved)
    state, _root = bounce._run_managed_update(A, handoff=False)
    assert state == "busy"
    assert events == []


def test_a_session_that_appears_during_staging_defers_activation(monkeypatch, tmp_path):
    events = _managed_doubles(monkeypatch, tmp_path)
    answers = iter([False, True])                      # idle at the pre-check, saved after staging
    monkeypatch.setattr(bounce, "_saved_playback", lambda: next(answers))
    state, _root = bounce._run_managed_update(A, handoff=False)
    assert state == "busy"
    assert events == ["stage"]


def test_a_busy_managed_update_is_not_reported_as_activated(monkeypatch, capsys):
    monkeypatch.setattr(bounce, "_out", lambda *args: A if args[-1] == "HEAD" else B)
    monkeypatch.setattr(bounce, "_git", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setattr(bounce, "_saved_playback", lambda: False)
    monkeypatch.setattr(bounce, "_running", lambda: False)
    monkeypatch.setattr(bounce, "_trusted_provenance", lambda _t: True)
    monkeypatch.setattr(bounce, "_run_managed_update", lambda t, *, handoff: ("busy", Path("install")))
    monkeypatch.setattr(bounce, "_configured_channel", lambda: "develop")
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(True))
    assert bounce.main([]) == 1
    assert launched == []
    assert "not activated" in capsys.readouterr().out


def test_a_session_saved_after_planning_stops_the_current_build_launch(monkeypatch, capsys):
    monkeypatch.setattr(bounce, "_out", lambda *args: A)
    monkeypatch.setattr(bounce, "_git", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    answers = iter([False, True])                      # none while planning, one before launching
    monkeypatch.setattr(bounce, "_saved_playback", lambda: next(answers, True))
    monkeypatch.setattr(bounce, "_running", lambda: False)
    monkeypatch.setattr(bounce, "_prepare_install", lambda _t: True)
    launched = []
    monkeypatch.setattr(bounce, "_launch", lambda: launched.append(True))
    assert bounce.main(["--local"]) == 1
    assert launched == []
    assert "untouched" in capsys.readouterr().out


def _prepare_doubles(monkeypatch, tmp_path, *, revision=A, installed_version="1", checkout_version="1"):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    import checkout_refresh
    import launch
    import managed_startup
    import sc

    monkeypatch.setattr(sc, "_target", lambda: "linux")
    monkeypatch.setattr(sc, "_installed_root", lambda _platform: tmp_path / "install")
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: [])
    monkeypatch.setattr(managed_startup, "activated", lambda _root: False)
    monkeypatch.setattr(checkout_refresh, "refresh", lambda *a: False)
    monkeypatch.setattr(checkout_refresh, "installed_revision", lambda _root: revision)
    monkeypatch.setattr(checkout_refresh, "read_version",
                        lambda root: checkout_version if root == bounce.ROOT else installed_version)
    monkeypatch.setattr(bounce, "_saved_playback", lambda: False)


def test_prepare_install_accepts_only_a_matching_idle_install(monkeypatch, tmp_path, capsys):
    _prepare_doubles(monkeypatch, tmp_path)
    assert bounce._prepare_install(A) is True
    _prepare_doubles(monkeypatch, tmp_path, revision=B)
    assert bounce._prepare_install(A) is False         # stale revision is never launched
    _prepare_doubles(monkeypatch, tmp_path, installed_version="1", checkout_version="2")
    assert bounce._prepare_install(A) is False         # same revision, different version
    capsys.readouterr()


def test_prepare_install_defers_to_a_saved_session_unless_handing_off(monkeypatch, tmp_path, capsys):
    _prepare_doubles(monkeypatch, tmp_path)
    monkeypatch.setattr(bounce, "_saved_playback", lambda: True)
    assert bounce._prepare_install(A) is False
    assert bounce._prepare_install(A, handoff=True) is True
    capsys.readouterr()


def test_failed_activation_reports_false_and_success_reports_true(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(bounce.__file__).parent / "setup"))
    import managed_activation

    seen = []
    monkeypatch.setattr(managed_activation, "activate", lambda *a, **k: seen.append(a))
    assert bounce._activate_handoff_target(tmp_path, A, tmp_path / "py") is True
    assert seen and seen[0][1] == A

    def refuse(*a, **k):
        raise RuntimeError("probe failed; rolled back")

    monkeypatch.setattr(managed_activation, "activate", refuse)
    assert bounce._activate_handoff_target(tmp_path, A, tmp_path / "py") is False


def test_successor_is_detached_from_the_bouncing_session(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bounce, "ROOT", tmp_path)
    monkeypatch.setattr(bounce.subprocess, "Popen", lambda _args, **kw: calls.append(kw))
    bounce._launch()
    assert calls[0]["start_new_session"] is True
