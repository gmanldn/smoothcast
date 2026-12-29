"""The packaged app's media self-test, run for real against the FFmpeg on this machine (#530)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import media_selftest  # noqa: E402

CALL = "import sys; sys.argv = ['smoothcast', '--_smoothcast-media-selftest']; import cli; sys.exit(cli.main())"


def run_selftest(tmp_path, **env):
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, "-c", CALL], cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=120, check=False,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "HOME": str(home), "SMOOTHCAST_TEST_CONTEXT": "1", **env})
    return result, home


@pytest.mark.skipif(not all(map(shutil.which, ("ffmpeg", "ffprobe", "ffplay"))), reason="needs FFmpeg")
def test_selftest_checks_and_converts_a_film_and_leaves_the_users_folders_alone(tmp_path):
    result, home = run_selftest(tmp_path)
    assert result.returncode == 0, result.stderr + result.stdout
    report = json.loads(result.stdout)
    assert report["sample"] == {"video": "h264", "audio": "aac", "width": 640, "height": 360, "seconds": 5.0}
    assert [(item["video"], item["audio"]) for item in report["hls"]] == [("h264", "aac")] * 2
    assert all(item["segments"] >= 1 for item in report["hls"])
    assert not list(home.rglob("*")) and str(tmp_path) not in result.stdout


def test_selftest_names_a_missing_tool_and_exits_non_zero(tmp_path):
    empty = tmp_path / "bin"
    empty.mkdir()
    result, _home = run_selftest(tmp_path, PATH=str(empty))
    report = json.loads(result.stdout)
    assert result.returncode == 1 and report["ok"] is False and "hls" not in report
    assert {name: tool["problem"] for name, tool in report["media"]["tools"].items()} == {
        "ffmpeg": "missing", "ffprobe": "missing", "ffplay": "missing"}


def test_missing_features_are_named_exactly(monkeypatch):
    def listing(args, timeout=60):
        kind = args[-1].lstrip("-")
        lines = [f" ..C {name:<17} A->A  text" for name in media_selftest.NEEDED[kind]
                 if name not in ("mcompand", "libx264")]
        return "Heading:\n ------\n" + "\n".join(lines)
    monkeypatch.setattr(media_selftest, "_output", listing)
    assert media_selftest.missing_features("ffmpeg") == ["encoder: libx264", "filter: mcompand"]
