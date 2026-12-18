"""Guards for the bounded ffprobe runner: argument shape, timeouts, cancellation, untrusted output."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import media_probe_runner as mpr


class Proc:
    def __init__(self, script):
        self.script, self.returncode, self.terminated, self.killed = list(script), 0, False, False

    def communicate(self, timeout=None):
        step = self.script.pop(0) if self.script else ("out", "")
        if step == "timeout":
            raise subprocess.TimeoutExpired("ffprobe", timeout)
        if step[0] == "rc":
            self.returncode = step[1]
            return step[2], "err"
        return step[1], ""

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def test_error_taxonomy_and_codes():
    assert issubclass(mpr.StreamPreparationError, mpr.StreamError)
    assert issubclass(mpr.StreamPreparationError, mpr.UserFacingError)
    assert mpr.StreamPreparationError("x", code="c").code == "c"

RECONNECT = ["-reconnect", "1", "-reconnect_at_eof", "1", "-reconnect_delay_max", "2"]


def test_browser_demuxer_args_are_the_exact_safe_set():
    assert mpr._browser_demuxer_args() == [
        "-protocol_whitelist", "http,tcp", *RECONNECT, "-f", "mov",
        "-enable_drefs", "0", "-use_absolute_path", "0"]


def test_cancelled_before_start_never_launches_a_process(monkeypatch):
    monkeypatch.setattr(mpr.subprocess, "Popen", lambda *a, **k: pytest.fail("launched"))
    ev = threading.Event()
    ev.set()
    with pytest.raises(mpr.StreamError, match="cancelled"):
        mpr._ffprobe_cancellable(["x"], ev)


def test_launch_failure_is_a_stream_error_and_child_is_tagged(monkeypatch):
    seen = {}
    monkeypatch.setattr(mpr.process_identity, "tagged_environment", lambda tag: seen.setdefault("tag", tag) and {"T": "1"})

    def popen(args, **kw):
        seen["kw"] = kw
        raise OSError("nope")

    monkeypatch.setattr(mpr.subprocess, "Popen", popen)
    with pytest.raises(mpr.StreamError, match="could not be started: nope"):
        mpr._ffprobe_cancellable(["x"], threading.Event())
    assert seen["tag"] == "probe" and seen["kw"]["env"] == {"T": "1"}
    assert seen["kw"]["text"] is True and seen["kw"]["stdout"] == subprocess.PIPE and seen["kw"]["stderr"] == subprocess.PIPE


def test_success_returns_completed_process_after_polling_timeouts(monkeypatch):
    proc = Proc(["timeout", "timeout", ("rc", 0, "{}")])
    monkeypatch.setattr(mpr.subprocess, "Popen", lambda *a, **k: proc)
    done = mpr._ffprobe_cancellable(["a", "b"], threading.Event())
    assert (done.args, done.returncode, done.stdout, done.stderr) == (["a", "b"], 0, "{}", "err")


def test_cancel_arriving_while_returning_discards_the_result(monkeypatch):
    ev = threading.Event()

    class P(Proc):
        def communicate(self, timeout=None):
            ev.set()
            return "{}", ""

    monkeypatch.setattr(mpr.subprocess, "Popen", lambda *a, **k: P([]))
    with pytest.raises(mpr.StreamError, match="cancelled"):
        mpr._ffprobe_cancellable(["x"], ev)


def test_cancel_mid_run_terminates_then_kills_a_stubborn_child(monkeypatch):
    ev = threading.Event()

    class P(Proc):
        calls = 0

        def communicate(self, timeout=None):
            P.calls += 1
            if P.calls == 1:
                ev.set()
                raise subprocess.TimeoutExpired("x", timeout)
            if P.calls == 2:
                assert timeout == 1
                raise subprocess.TimeoutExpired("x", timeout)
            return "", ""

    proc = P([])
    monkeypatch.setattr(mpr.subprocess, "Popen", lambda *a, **k: proc)
    with pytest.raises(mpr.StreamError, match="cancelled"):
        mpr._ffprobe_cancellable(["x"], ev)
    assert proc.terminated and proc.killed and P.calls == 3


def test_timeout_kills_and_reports_a_user_facing_probe_failure(monkeypatch):
    proc = Proc([("out", "")])
    monkeypatch.setattr(mpr.subprocess, "Popen", lambda *a, **k: proc)
    with pytest.raises(mpr.StreamPreparationError, match="timed out") as ei:
        mpr._ffprobe_cancellable(["x"], threading.Event(), timeout=0)
    assert ei.value.code == "media.probe_failed" and proc.killed


def _runner(monkeypatch, *, stdout="{}", rc=0, run_exc=None, seen=None):
    monkeypatch.setattr(mpr.media_tools, "resolve_media_tool", lambda name: "/bin/" + name)

    def run(args, **kw):
        if seen is not None:
            seen.update(args=args, kw=kw)
        if run_exc:
            raise run_exc
        return subprocess.CompletedProcess(args, rc, stdout, "")

    monkeypatch.setattr(mpr.subprocess, "run", run)


def test_plain_probe_command_line_and_thirty_second_bound(monkeypatch):
    seen = {}
    _runner(monkeypatch, stdout='{"streams": []}', seen=seen)
    assert mpr._run_ffprobe_json("in.mp4", cancel=None) == {"streams": []}
    assert seen["args"] == ["/bin/ffprobe", "-v", "error", "-print_format", "json",
                            "-show_format", "-show_streams", "-show_chapters", "in.mp4"]
    assert seen["kw"] == {"capture_output": True, "text": True, "timeout": 30}


def test_browser_probe_inserts_the_demuxer_args_before_the_output_options(monkeypatch):
    seen = {}
    _runner(monkeypatch, seen=seen)
    mpr._run_ffprobe_json("http://h/x", cancel=None, browser=True)
    assert seen["args"][:3] == ["/bin/ffprobe", "-v", "error"]
    n = 3 + len(mpr._browser_demuxer_args())
    assert seen["args"][3:n] == mpr._browser_demuxer_args()
    assert seen["args"][n:n + 2] == ["-print_format", "json"] and seen["args"][-1] == "http://h/x"


def test_cancellable_path_is_used_when_an_event_is_given(monkeypatch):
    monkeypatch.setattr(mpr.media_tools, "resolve_media_tool", lambda name: "ffprobe")
    monkeypatch.setattr(mpr.subprocess, "run", lambda *a, **k: pytest.fail("plain run"))
    got = {}

    def cancellable(args, cancel):
        got["cancel"] = cancel
        return subprocess.CompletedProcess(args, 0, "{}", "")

    monkeypatch.setattr(mpr, "_ffprobe_cancellable", cancellable)
    ev = threading.Event()
    assert mpr._run_ffprobe_json("f", cancel=ev) == {}
    assert got["cancel"] is ev


@pytest.mark.parametrize(("exc", "cls", "code", "text"), [
    (FileNotFoundError("x"), mpr.StreamPreparationError, "ffmpeg.probe_missing", "not installed"),
    (subprocess.TimeoutExpired("x", 30), mpr.StreamPreparationError, "media.probe_failed", "timed out"),
    (PermissionError("denied"), mpr.StreamError, None, "could not be started")])
def test_launch_errors_map_to_clear_errors(monkeypatch, exc, cls, code, text):
    _runner(monkeypatch, run_exc=exc)
    with pytest.raises(cls, match=text) as ei:
        mpr._run_ffprobe_json("f", cancel=None)
    assert type(ei.value) is cls and getattr(ei.value, "code", None) == code


def test_nonzero_exit_is_a_user_facing_probe_failure(monkeypatch):
    _runner(monkeypatch, rc=1, stdout="{}")
    with pytest.raises(mpr.StreamPreparationError, match="could not read") as ei:
        mpr._run_ffprobe_json("f", cancel=None)
    assert ei.value.code == "media.probe_failed"


@pytest.mark.parametrize("stdout", ["not json", "[]", "3", "[" * 100000, "null"])
def test_malformed_output_is_one_clear_error_never_a_crash(monkeypatch, stdout):
    _runner(monkeypatch, stdout=stdout)
    with pytest.raises(mpr.StreamError, match="unusable data") as ei:
        mpr._run_ffprobe_json("f", cancel=None)
    assert type(ei.value) is mpr.StreamError


def test_empty_output_is_an_empty_object(monkeypatch):
    _runner(monkeypatch, stdout="")
    assert mpr._run_ffprobe_json("f", cancel=None) == {}


def test_polling_slices_are_at_most_a_tenth_of_a_second_and_a_short_budget_still_runs(monkeypatch):
    seen = []

    class P(Proc):
        def communicate(self, timeout=None):
            seen.append(timeout)
            if len(seen) < 2:
                raise subprocess.TimeoutExpired("x", timeout)
            return "{}", ""

    monkeypatch.setattr(mpr.subprocess, "Popen", lambda *a, **k: P([]))
    done = mpr._ffprobe_cancellable(["x"], threading.Event(), timeout=0.5)
    assert done.stdout == "{}"
    assert all(0 < t <= 0.1 for t in seen)


def test_matroska_peer_sources_get_one_fixed_demuxer_and_no_sniffing():
    for suffix in (".mkv", ".webm"):
        assert mpr._browser_demuxer_args(suffix) == [
            "-protocol_whitelist", "http,tcp", *RECONNECT, "-f", "matroska,webm"]
    assert mpr._browser_demuxer_args(".mp4") == mpr._browser_demuxer_args()
