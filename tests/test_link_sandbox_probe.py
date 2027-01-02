"""The qualifier must catch an unsafe launcher and pass a real isolating one (#588)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import stat
import time
import sys

import link_sandbox_probe as probe
import pytest


def script(tmp_path, body, name="launcher"):
    path = tmp_path / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script launchers are POSIX-only")
def test_pass_through_launcher_is_rejected_with_the_failing_checks_named(tmp_path):
    result = probe.qualify(script(tmp_path, 'exec "$@"'))
    assert result.verified is False and result.checks["probe_ran"] == "pass"
    assert result.checks["loopback_denied"] == "FAIL"
    assert result.checks["home_denied"] == "FAIL"
    # Without a /proc process inventory the probe cannot prove termination either way.
    assert result.checks["process_tree_terminated"] == (
        "FAIL" if Path("/proc").is_dir() else "skipped")
    assert result.detail.startswith("NOT isolated:")


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script launchers are POSIX-only")
def test_launcher_that_never_runs_the_probe_is_not_verified(tmp_path):
    result = probe.qualify(script(tmp_path, "exit 0"))
    assert result.verified is False and set(result.checks.values()) == {"not_run"}
    assert "did not run" in result.detail


@pytest.mark.parametrize("launcher", ["", "relative/launcher", "/does/not/exist"])
def test_missing_or_relative_launcher_is_never_run(launcher):
    result = probe.qualify(launcher)
    assert result.verified is False and set(result.checks.values()) == {"not_run"}


def test_canary_is_removed_even_when_the_probe_leaks_it(tmp_path):
    probe.qualify(script(tmp_path, 'exec "$@"'))
    assert not list(Path.home().glob(".smoothcast-qualify-*"))


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="needs a /proc process inventory")
def test_leaked_child_process_is_cleaned_up_after_detection(tmp_path):
    # Record this run's probe spec: other workers' qualifications run in parallel.
    spec = tmp_path / "spec.json"
    result = probe.qualify(script(
        tmp_path, f'for arg; do last="$arg"; done; printf %s "$last" > "{spec}"; exec "$@"'))
    assert result.checks["process_tree_terminated"] == "FAIL"
    mine = f"time.sleep(60)  # {json.loads(spec.read_text())['tag']}".encode()
    time.sleep(0.1)
    # nothing the probe spawned survives the qualifier
    left = [p for p in Path("/proc").iterdir() if p.name.isdigit()
            and mine in _cmdline(p)
            and b"python" in _cmdline(p).split(b"\0")[0]]
    assert not left


def _cmdline(path):
    try:
        return (path / "cmdline").read_bytes()
    except OSError:
        return b""


@pytest.mark.skipif(not shutil.which("bwrap") or sys.platform != "linux", reason="needs bubblewrap")
def test_real_bubblewrap_launcher_with_no_network_and_a_blank_home_verifies(tmp_path):
    home = str(Path.home())
    launcher = script(tmp_path, f'exec bwrap --ro-bind / / --tmpfs "{home}" --tmpfs /tmp '
                                f'--dev /dev --proc /proc --unshare-net --unshare-pid '
                                f'--die-with-parent "$@"')
    result = probe.qualify(launcher)
    if result.checks.get("probe_ran") != "pass":
        pytest.skip("bubblewrap cannot create namespaces here: " + result.detail)
    assert result.checks["loopback_denied"] == "pass"
    assert result.checks["private_lan_denied"] in {"pass", "skipped"}
    assert result.checks["home_denied"] == "pass"
    assert result.checks["process_tree_terminated"] == "pass"
    assert result.verified is (result.checks["private_lan_denied"] == "pass")


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script launchers are POSIX-only")
def test_qualification_is_cached_only_for_the_exact_launcher_file(tmp_path):
    launcher = script(tmp_path, 'exec "$@"')
    good = probe.Qualification(True, {n: "pass" for n in probe.CHECKS}, "isolation verified")
    assert probe.save(launcher, good) and probe.is_verified(launcher)
    Path(launcher).write_text("#!/bin/sh\n# edited\nexec \"$@\"\n")  # changed file: trust is void
    assert not probe.is_verified(launcher)
    bad = probe.Qualification(False, {}, "NOT isolated")
    probe.save(launcher, bad)
    assert not probe.is_verified(launcher)
    assert not probe.is_verified("") and not probe.is_verified("/does/not/exist")


def test_provider_reports_verification_and_requires_it(tmp_path, monkeypatch):
    import link_acquisition as links
    launcher = script(tmp_path, 'exec "$@"')
    youtube = script(tmp_path, 'echo yt-dlp 1', "yt-dlp")
    ffprobe = script(tmp_path, 'echo ffprobe 1', "ffprobe")
    monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", launcher)
    monkeypatch.setattr(links.shutil, "which", lambda name, **k: {
        "yt-dlp": youtube, "aria2c": None, "curl": None}.get(name))
    monkeypatch.setattr(links.media_tools, "find_media_tool", lambda name: ffprobe)
    provider = links.CommandProvider(("youtube",))
    assert provider.readiness()["youtube"]["isolation_verified"] is False
    assert provider.capabilities()["youtube"] is False  # launcher configured: isolation required
    assert any("qualified isolation" in item for item in provider.readiness()["youtube"]["missing"])
    engines = {"yt-dlp": youtube, "ffprobe": ffprobe}
    probe.save(launcher, probe.Qualification(True, {n: "pass" for n in probe.CHECKS}, ""), engines)
    assert provider.readiness()["youtube"]["isolation_verified"] is True
    assert provider.capabilities()["youtube"] is True
    Path(youtube).write_text("#!/bin/sh\necho yt-dlp 2\n")
    assert provider.readiness()["youtube"]["isolation_verified"] is False
    assert provider.capabilities()["youtube"] is False


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script launchers are POSIX-only")
def test_diagnostic_receipt_does_not_enable_engine_refused_by_launcher(
        tmp_path, monkeypatch, capsys):
    import json
    import subprocess
    import link_acquisition as links

    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "receipt.json")
    launcher = script(tmp_path, 'exec "$@"')
    tools = {name: script(tmp_path, f'echo {name}', name)
             for name in ("yt-dlp", "aria2c", "curl")}
    ffprobe = script(tmp_path, "echo ffprobe", "ffprobe")
    monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", launcher)
    monkeypatch.setattr(links.shutil, "which", lambda name, **k: tools.get(name))
    monkeypatch.setattr(links.media_tools, "find_media_tool", lambda name: ffprobe)
    monkeypatch.setattr(probe, "qualify", lambda path: probe.Qualification(
        True, {name: "pass" for name in probe.CHECKS}, "isolation verified"))

    def run(command, **kwargs):
        if command[0] == launcher and command[1] == tools["aria2c"]:
            return subprocess.CompletedProcess(command, 1)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    links.diagnostics_main(["--qualify"])
    report = json.loads(capsys.readouterr().out)
    assert report["engines_via_launcher"]["aria2c"] == "launcher_refused"

    provider = links.CommandProvider(("youtube", "magnet"))
    assert provider.capabilities()["youtube"] is True
    assert provider.capabilities()["magnet"] is False
    assert "qualified isolation (run smoothcast --link-check --qualify)" in (
        provider.readiness()["magnet"]["missing"])


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script launchers are POSIX-only")
def test_link_check_qualify_prints_checks_and_fails_for_an_unsafe_launcher(tmp_path, monkeypatch, capsys):
    import json
    import link_acquisition as links
    monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", script(tmp_path, 'exec "$@"'))
    code = links.diagnostics_main(["--tools-only", "--qualify"])
    report = json.loads(capsys.readouterr().out)
    assert code == 1 and report["isolation_verified"] is False
    assert report["isolation_checks"]["loopback_denied"] == "FAIL"
    assert report["isolation_detail"].startswith("NOT isolated")

@pytest.mark.skipif(sys.platform == "win32", reason="shell-script launchers are POSIX-only")
def test_same_size_and_mtime_launcher_edit_invalidates_qualification(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "verdict.json")
    launcher = Path(script(tmp_path, "exit 0"))
    good = probe.Qualification(True, {n: "pass" for n in probe.CHECKS}, "")
    assert probe.save(str(launcher), good)
    before = launcher.stat()
    launcher.write_text(launcher.read_text().replace("exit 0", "exit 1"))
    os.utime(launcher, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert launcher.stat().st_size == before.st_size
    assert not probe.is_verified(str(launcher))


def test_incomplete_cached_evidence_cannot_enable_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "verdict.json")
    launcher = script(tmp_path, "exit 0")
    checks = {n: "pass" for n in probe.CHECKS if n != "process_tree_terminated"}
    assert probe.save(launcher, probe.Qualification(True, checks, ""))
    assert not probe.is_verified(launcher)



@pytest.mark.parametrize("missing", ["ran", "loopback", "loopback6", "lan",
                                      "metadata", "home", "child"])
def test_incomplete_probe_evidence_is_rejected(missing):
    report = dict(ran=True, loopback=False, loopback6=False, lan=False,
                  metadata=False, home=None, child=True)
    assert probe._complete_report(report, ipv6=True, private=True)
    del report[missing]
    assert not probe._complete_report(report, ipv6=True, private=True)


@pytest.mark.parametrize("key,value", [("loopback", 0), ("metadata", "false"),
                                      ("child", False), ("home", []), ("lan", None)])
def test_malformed_probe_evidence_is_rejected(key, value):
    report = dict(ran=True, loopback=False, loopback6=False, lan=False,
                  metadata=False, home=None, child=True)
    report[key] = value
    assert not probe._complete_report(report, ipv6=True, private=True)


def test_incomplete_launcher_report_never_qualifies(tmp_path):
    launcher = script(tmp_path, """printf '%s\\n' 'QUALIFY {"ran":true}'""")
    result = probe.qualify(launcher, lan_ip=None)
    assert not result.verified and set(result.checks.values()) == {"not_run"}


def test_nonzero_launcher_exit_never_qualifies(tmp_path):
    launcher = script(tmp_path, """printf '%s\\n' 'QUALIFY {"ran":true,"loopback":false,"loopback6":null,"lan":null,"metadata":false,"home":null,"child":true}'
exit 1""")
    result = probe.qualify(launcher, lan_ip=None)
    assert not result.verified and set(result.checks.values()) == {"not_run"}


def test_old_cache_schema_requires_requalification(tmp_path, monkeypatch):
    import json
    target = tmp_path / "verdict.json"
    monkeypatch.setattr(probe, "cache_path", lambda: target)
    launcher = script(tmp_path, "exit 0")
    good = probe.Qualification(True, {n: "pass" for n in probe.CHECKS}, "")
    assert probe.save(launcher, good) and probe.is_verified(launcher)
    data = json.loads(target.read_text())
    del data["schema"]
    target.write_text(json.dumps(data))
    assert not probe.is_verified(launcher)


def test_listener_closes_socket_when_bind_fails(monkeypatch):
    from unittest.mock import Mock

    sock = Mock()
    sock.bind.side_effect = OSError("bind failed")
    monkeypatch.setattr(probe.socket, "socket", lambda *args: sock)
    with pytest.raises(OSError):
        probe._Listener("127.0.0.1")
    sock.close.assert_called_once_with()


def test_listener_uses_task_runtime_scope_and_cancels_before_join(monkeypatch):
    from unittest.mock import Mock

    class Scope:
        cancelled = False

        def cancel(self):
            self.cancelled = True

    class Runtime:
        def __init__(self):
            self.scope_value = Scope()
            self.thread = Mock()

        def scope(self, *, deadline):
            self.deadline = deadline
            return self.scope_value

        def spawn_daemon(self, name, scope, fn, *, thread_name):
            self.name, self.scope, self.fn, self.thread_name = name, scope, fn, thread_name
            return self.thread

    runtime = Runtime()
    monkeypatch.setattr(probe.task_runtime, "shared", lambda: runtime)
    listener = probe._Listener("127.0.0.1", lifetime=7.0)
    listener.close()

    assert runtime.name == "link-sandbox-listener"
    assert runtime.thread_name == "smoothcast-link-sandbox-listener"
    assert runtime.deadline == 7.0
    assert runtime.scope_value.cancelled
    runtime.thread.join.assert_called_once_with(1)
    runtime.fn(runtime.scope_value)  # a canceled loop exits before another accept


def test_failed_private_listener_closes_prepared_listeners(tmp_path, monkeypatch):
    from unittest.mock import Mock

    loop, loop6 = Mock(), Mock()

    def listener(host, *args, **_kwargs):
        if host == "127.0.0.1":
            return loop
        if host == "::1":
            return loop6
        raise OSError("private interface disappeared")

    monkeypatch.setattr(probe, "_Listener", listener)
    result = probe.qualify(script(tmp_path, "exit 0"), lan_ip="192.168.0.2")
    assert not result.verified
    assert set(result.checks.values()) == {"not_run"}
    loop.close.assert_called_once_with()
    loop6.close.assert_called_once_with()


def test_failed_canary_creation_closes_prepared_listeners(tmp_path, monkeypatch):
    from unittest.mock import Mock

    launcher = script(tmp_path, "exit 0")
    loop, loop6 = Mock(), Mock()
    monkeypatch.setattr(probe, "_Listener",
                        lambda host, *args, **_kwargs: loop if host == "127.0.0.1" else loop6)
    monkeypatch.setattr(probe.Path, "home", lambda: tmp_path / "missing")
    result = probe.qualify(launcher, lan_ip=None)
    assert not result.verified
    assert set(result.checks.values()) == {"not_run"}
    loop.close.assert_called_once_with()
    loop6.close.assert_called_once_with()


def test_launcher_emitting_invalid_utf8_never_crashes_or_qualifies(tmp_path):
    launcher = script(tmp_path, r"""printf '\377\376garbage\n'
printf '%s\n' 'QUALIFY {"ran":true}'""")
    result = probe.qualify(launcher, lan_ip=None)
    assert not result.verified and set(result.checks.values()) == {"not_run"}


def test_the_isolation_test_runs_fixed_code_with_plain_data(monkeypatch, tmp_path):
    """Through the Ubuntu helper only data is passed; other launchers also get the file's own text."""
    import json
    import subprocess
    import sys
    import link_ubuntu_limit
    wrapper = tmp_path / "launcher"
    wrapper.write_text(f'#!/bin/sh\nexec {link_ubuntu_limit.HELPER} peer "$@"\n', encoding="utf-8")
    spec = {"test": "peer", "targets": []}
    assert probe._test_command(str(wrapper), "/py", spec) == [str(wrapper), "isolation-test", json.dumps(spec)]
    wrapper.write_text('#!/bin/sh\nexec /py script "$@"\n', encoding="utf-8")
    command = probe._test_command(str(wrapper), "/py", spec)
    source = Path(__file__).resolve().parents[1] / "scripts" / "link_isolation_test.py"
    assert command == [str(wrapper), "/py", "-I", "-c", source.read_text(encoding="utf-8"), json.dumps(spec)]
    hostile = {"test": "isolation", "loopback": 1, "metadata": "127.0.0.1", "canary": "/nonexistent",
               "tag": "smoothcast-qualify-0\nprint('RAN')"}
    for data in (json.dumps(hostile), json.dumps({"test": "__import__"}), "print('RAN')"):
        done = subprocess.run([sys.executable, "-I", str(source), data], capture_output=True, text=True, timeout=30)
        assert done.returncode != 0 and "QUALIFY" not in done.stdout and "RAN" not in done.stdout


def test_a_tool_one_byte_over_the_limit_is_refused(tmp_path, monkeypatch):
    assert 110_374_912 < probe.TOOL_LIMIT <= 112 << 20  # FFprobe 9.1 for Windows is the largest
    tool = tmp_path / "ffprobe"
    with tool.open("wb") as handle:
        handle.truncate(probe.TOOL_LIMIT + 1)
    assert probe._identity(str(tool)) is None
    monkeypatch.setattr(probe, "TOOL_LIMIT", 64)
    tool.write_bytes(b"x" * 64)
    assert probe._identity(str(tool))["size"] == 64
    tool.write_bytes(b"x" * 65)
    assert probe._identity(str(tool)) is None


def test_a_large_tool_is_hashed_whole_and_again_after_any_change(tmp_path, monkeypatch):
    import hashlib
    import os
    monkeypatch.setattr(probe, "_HASH_EACH_TIME", 1 << 20)
    tool, data = tmp_path / "ffprobe", bytearray(3 << 20)
    tool.write_bytes(data)
    first = probe._identity(str(tool))
    assert first["sha256"] == hashlib.sha256(data).hexdigest() and probe._identity(str(tool)) == first
    times = tool.stat()

    def changed():
        with tool.open("rb") as handle:
            return probe._changed_at(handle)

    before = changed()
    data[-1] = 1  # the last byte only; the same size and the old time
    until = time.monotonic() + 5
    while changed() == before and time.monotonic() < until:  # a coarse clock
        with tool.open("r+b") as handle:
            handle.seek(-1, 2)
            handle.write(b"\x01")
        os.utime(tool, ns=(times.st_atime_ns, times.st_mtime_ns))
    second = probe._identity(str(tool))
    assert second["mtime_ns"] == first["mtime_ns"] and second["sha256"] == hashlib.sha256(data).hexdigest()


def test_earlier_receipts_stay_valid(tmp_path, monkeypatch):
    """The larger limit changes no field of a receipt, so nobody has to qualify again."""
    import hashlib
    import json
    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "receipt.json")

    def written_before(path):
        found, data = Path(path).stat(), Path(path).read_bytes()
        return {"path": str(path), "size": len(data), "mtime_ns": found.st_mtime_ns,
                "sha256": hashlib.sha256(data).hexdigest()}
    launcher, tool = script(tmp_path, "exit 0"), script(tmp_path, "exit 0", "yt-dlp")
    probe.cache_path().write_text(json.dumps({
        "schema": 3, "launcher": written_before(launcher), "engines": {"yt-dlp": written_before(tool)},
        "verified": True, "checks": {name: "pass" for name in probe.CHECKS}, "detail": ""}))
    # On a Mac the result is also for one system build, which an earlier receipt does not name (#10800).
    assert probe.is_verified(launcher, {"yt-dlp": tool}) is (sys.platform != "darwin")
