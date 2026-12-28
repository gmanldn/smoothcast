"""The streaming engine loads on first use, not when the command line starts (#5981)."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def _run(script: str) -> None:
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT / "src",
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr


def test_importing_the_command_line_does_not_load_the_streaming_engine():
    _run("import sys\nimport cli_control\n"
         "assert 'streamer' not in sys.modules, 'streamer loaded at cli_control import'\n")


def test_first_use_loads_streamer_and_the_attributes_resolve():
    _run("import sys\nimport cli_control\n"
         "assert 'streamer' not in sys.modules\n"
         "import streamer\n"
         "assert cli_control.streamer.StreamError is streamer.StreamError\n"
         "assert cli_control.streamer.Session is streamer.Session\n")


def test_a_patch_on_the_real_module_is_seen_through_the_seam():
    _run("import cli_control, streamer\n"
         "from unittest import mock\n"
         "with mock.patch.object(streamer, 'load_session', return_value='x'):\n"
         "    assert cli_control.streamer.load_session() == 'x'\n")
