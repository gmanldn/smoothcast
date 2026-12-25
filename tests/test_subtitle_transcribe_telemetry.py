"""The speech child opts out of onnxruntime telemetry before importing it (#8530)."""
import os
import pathlib
import subprocess
import sys

import pytest

CHILD = pathlib.Path(__file__).resolve().parents[1] / "src" / "subtitle_transcribe.py"
# Records the environment at *import* time, which is when onnxruntime reads it.
FAKE = """
import os, pathlib
SEEN = os.environ.get("ORT_DISABLE_TELEMETRY")
def _record():
    pathlib.Path(os.environ["SEEN_FILE"]).write_text(str(SEEN))
_record()
class WhisperModel:
    def __init__(self, *a, **k): pass
    def transcribe(self, *a, **k): return [], None
def download_model(*a, **k): pass
"""


@pytest.mark.parametrize("mode", ["--download", "--check", "--run"])
def test_telemetry_is_disabled_before_the_engine_is_imported(tmp_path, mode):
    pytest.importorskip("numpy")
    (tmp_path / "faster_whisper.py").write_text(FAKE)
    seen = tmp_path / "seen"
    env = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    env.update(SEEN_FILE=str(seen),
               PYTHONPATH=os.pathsep.join([str(tmp_path), str(CHILD.parent)]))
    extra = [str(tmp_path / "film.mkv"), "0", str(tmp_path / "no-ffmpeg")] if mode == "--run" else []
    subprocess.run([sys.executable, str(CHILD), mode, str(tmp_path / "model"), *extra], env=env,
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
    assert seen.read_text() == "1"
