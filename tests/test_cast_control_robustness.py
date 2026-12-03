"""Defensive contracts for the command-line and close paths (#626)."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest

gi = pytest.importorskip("gi")
from gi.repository import GLib  # noqa: E402


def _handler_class():
    import ast
    import os
    import pathlib
    import textwrap
    import start_minimised
    root = Path(__file__).resolve().parents[1]
    source = (root / "src" / "cast_control.py").read_text("utf-8")
    app = next(n for n in ast.parse(source).body
               if isinstance(n, ast.ClassDef) and n.name == "CastControlApp")
    method = next(n for n in app.body
                  if isinstance(n, ast.FunctionDef) and n.name == "do_command_line")
    code = "class T:\n" + textwrap.indent(textwrap.dedent(ast.get_source_segment(source, method)), "    ")
    ns = {"os": os, "pathlib": pathlib, "GLib": GLib, "start_minimised": start_minimised}
    exec(compile(code, "<real-handler>", "exec"), ns)
    return ns["T"]


def _run(args, tmp_path):
    app = _handler_class()()
    app.activate = mock.Mock()
    window = mock.Mock()
    app._window = lambda: window
    app.window = None
    app._show_launch_window = mock.Mock()
    cmd = mock.Mock()
    cmd.get_arguments.return_value = ["smoothcast", *args]
    cmd.get_cwd.return_value = str(tmp_path)
    assert app.do_command_line(cmd) == 0
    return app, window


def test_malformed_file_uri_does_not_abort_valid_neighbours(tmp_path):
    good = tmp_path / "film.mkv"
    good.touch()
    app, window = _run(["file:///a%00b", "file://", "file:relative", f"file://{good}"], tmp_path)
    app.activate.assert_called_once()
    window.open_paths.assert_called_once_with([str(good)])


def test_remote_host_file_uri_is_not_mapped_to_a_local_path(tmp_path):
    _app, window = _run(["file://otherhost/etc/passwd"], tmp_path)
    window.open_paths.assert_not_called()


def test_localhost_file_uri_is_accepted(tmp_path):
    _app, window = _run(["file://localhost/tmp/x.mkv"], tmp_path)
    window.open_paths.assert_called_once_with(["/tmp/x.mkv"])


def test_close_survives_a_failing_restart_intent_and_stops_the_session():
    import threading
    import test_cast_shutdown as shutdown
    obj = shutdown.window(keep=False)
    obj._cast_starting = False
    session = mock.Mock(mode="transcode")
    stopped = threading.Event()
    session.stop.side_effect = lambda *_a: stopped.set()
    obj.session = session
    namespace = obj._on_close.__func__.__globals__
    broken = mock.Mock(grant=mock.Mock(side_effect=OSError("cache dir unavailable")))
    with mock.patch.dict(namespace, {"restart_intent": broken}):
        assert obj._on_close(None) is False      # close completes, no exception
    assert stopped.wait(2)                        # unreadable intent == normal stop
    session.stop.assert_called_once_with("Test TV")
