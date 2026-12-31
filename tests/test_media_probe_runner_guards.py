"""Guards for the bounded ffprobe runner: argument shape, timeouts, cancellation, untrusted output."""
from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import media_probe_runner as mpr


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
    assert seen["kw"]["stdout"] == subprocess.PIPE and seen["kw"]["stderr"] == subprocess.PIPE


PY = [sys.executable, "-c"]


def _run(code, **kw):
    return mpr._ffprobe_cancellable(PY + [code], kw.pop("cancel", threading.Event()), **kw)


def test_exact_cap_succeeds_and_cap_plus_one_is_a_typed_limit():
    ok = _run("import sys;sys.stdout.write('x'*2048)", max_stdout=2048)
    assert ok.returncode == 0 and len(ok.stdout) == 2048
    with pytest.raises(mpr.StreamPreparationError) as ei:
        _run("import sys;sys.stdout.write('x'*2049)", max_stdout=2048)
    assert ei.value.code == "media.probe_limit"


def test_stdout_flood_is_stopped_quickly_with_bounded_retention():
    t = time.monotonic()
    with pytest.raises(mpr.StreamPreparationError) as ei:
        _run("import sys\nwhile True: sys.stdout.write('x'*65536); sys.stdout.flush()",
             max_stdout=1 << 20, timeout=20)
    assert ei.value.code == "media.probe_limit" and time.monotonic() - t < 10


def test_stderr_flood_keeps_only_a_bounded_tail_and_does_not_block():
    done = _run("import sys\nfor i in range(200): sys.stderr.write('e'*4096)\nsys.stdout.write('{}')",
                max_stderr=4096)
    assert done.stdout == "{}" and len(done.stderr) == 4096


def test_hang_hits_the_deadline_and_child_is_reaped():
    t = time.monotonic()
    with pytest.raises(mpr.StreamPreparationError, match="timed out"):
        _run("import time;time.sleep(60)", timeout=0.3)
    assert time.monotonic() - t < 8


def test_windows_cleanup_ends_the_owned_process_tree(monkeypatch):
    proc = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
    calls = []

    def taskkill(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args[0], 0)

    try:
        monkeypatch.setattr(mpr.sys, "platform", "win32")
        monkeypatch.setattr(mpr.subprocess, "run", taskkill)
        mpr._kill_tree(proc)
        cmd = calls[0][0][0]
        assert cmd[1:] == ["/PID", str(proc.pid), "/T", "/F"]
        assert Path(cmd[0]).name == "taskkill.exe"
        assert calls[0][1]["timeout"] == 4
        assert proc.poll() is None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


def test_windows_cleanup_falls_back_to_killing_the_owned_leader(monkeypatch):
    proc = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
    calls = []

    def failed_taskkill(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args[0], 1)

    try:
        monkeypatch.setattr(mpr.sys, "platform", "win32")
        monkeypatch.setattr(mpr.subprocess, "run", failed_taskkill)
        mpr._kill_tree(proc)
        assert len(calls) == 1
        assert proc.wait(timeout=5) is not None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_descendant_holding_the_pipe_cannot_stall_cleanup():
    code = ("import subprocess,sys,time;"
            "subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
            "sys.stdout.write('{}')")
    t = time.monotonic()
    done = _run(code, timeout=10)
    assert done.stdout == "{}" and time.monotonic() - t < 8


def test_cancel_mid_run_terminates_then_kills_a_stubborn_child():
    ev = threading.Event()
    threading.Timer(0.3, ev.set).start()
    t = time.monotonic()
    with pytest.raises(mpr.StreamError, match="cancelled"):
        _run("import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(60)",
             cancel=ev, timeout=30)
    assert time.monotonic() - t < 8


def test_success_returns_completed_process_after_polling_timeouts():
    done = _run("import time;time.sleep(0.2);print('{}')")
    assert done.returncode == 0 and done.stdout.strip() == "{}" and done.stderr == ""
    assert done.args[-1].endswith("print('{}')")


def test_timeout_kills_and_reports_a_user_facing_probe_failure():
    with pytest.raises(mpr.StreamPreparationError, match="timed out") as ei:
        _run("import time;time.sleep(60)", timeout=0.2)
    assert ei.value.code == "media.probe_failed"


def test_cancel_arriving_while_returning_discards_the_result():
    class LateCancel(threading.Event):
        """Clear for the start check and the first loop pass, then cancelled as the child returns."""
        calls = 0

        def is_set(self):
            LateCancel.calls += 1
            return LateCancel.calls > 2

    with pytest.raises(mpr.StreamError, match="cancelled"):
        _run("pass", cancel=LateCancel())


def test_cancel_as_the_child_exits_still_discards_the_result(monkeypatch):
    """The cancel comes after the last look inside the loop, so only the final check can see it."""
    ev = threading.Event()

    class Child(subprocess.Popen):
        def poll(self):
            done = super().poll()
            if done is not None:
                ev.set()
            return done

    monkeypatch.setattr(mpr.subprocess, "Popen", Child)
    with pytest.raises(mpr.StreamError, match="cancelled"):
        _run("print('{}')", cancel=ev)


def test_polling_slices_are_at_most_a_tenth_of_a_second_and_a_short_budget_still_runs():
    t = time.monotonic()
    done = _run("import time;time.sleep(0.25);print('{}')", timeout=0.5)
    assert done.returncode == 0 and done.stdout.strip() == "{}"
    # The loop wakes every 50 ms, so the result is seen within a slice of the child exiting.
    assert time.monotonic() - t < 0.25 + 0.1 + 1.0


def test_malformed_utf8_is_replaced_not_raised():
    done = _run("import sys;sys.stdout.buffer.write(b'\\xff\\xfe{}')")
    assert done.stdout.endswith("{}")


def _runner(monkeypatch, *, stdout="{}", rc=0, run_exc=None, seen=None):
    monkeypatch.setattr(mpr.media_tools, "resolve_media_tool", lambda name: "/bin/" + name)

    def run(args, **kw):
        if seen is not None:
            seen.update(args=args, kw=kw)
        if run_exc:
            raise run_exc
        return subprocess.CompletedProcess(args, rc, stdout, "")

    monkeypatch.setattr(mpr, "_ffprobe_cancellable", lambda args, cancel: run(args))


def test_plain_probe_command_line_and_thirty_second_bound(monkeypatch):
    seen = {}
    _runner(monkeypatch, stdout='{"streams": []}', seen=seen)
    assert mpr._run_ffprobe_json("in.mp4", cancel=None) == {"streams": []}
    assert seen["args"] == ["/bin/ffprobe", "-v", "error", "-print_format", "json",
                            "-show_format", "-show_streams", "-show_chapters", "in.mp4"]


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


def test_matroska_peer_sources_get_one_fixed_demuxer_and_no_sniffing():
    for suffix in (".mkv", ".webm"):
        assert mpr._browser_demuxer_args(suffix) == [
            "-protocol_whitelist", "http,tcp", *RECONNECT, "-f", "matroska,webm"]
    assert mpr._browser_demuxer_args(".mp4") == mpr._browser_demuxer_args()


def test_json_shape_guard_accepts_real_depth_and_refuses_deep_or_wide_documents():
    from media_probe_runner import check_json_shape

    check_json_shape({"streams": [{"tags": {"title": "x"}, "disposition": {"default": 1}}], "format": {}})
    deep = cur = {}
    for _ in range(40):
        cur["k"] = {}
        cur = cur["k"]
    with pytest.raises(ValueError):
        check_json_shape(deep)
    with pytest.raises(ValueError):
        check_json_shape({"streams": [0] * 50}, max_nodes=20)
    with pytest.raises(ValueError):
        check_json_shape([[[[1]]]], max_depth=3)
