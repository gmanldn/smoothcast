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
SEEN = "".join(str(os.environ.get(k)) for k in ("ORT_DISABLE_TELEMETRY", "HF_HUB_DISABLE_TELEMETRY"))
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
    (tmp_path / "huggingface_hub.py").write_text("")  # the voice model is never really fetched here
    seen = tmp_path / "seen"
    env = {k: v for k, v in os.environ.items() if not k.endswith("_DISABLE_TELEMETRY")}
    env.update(SEEN_FILE=str(seen),
               PYTHONPATH=os.pathsep.join([str(tmp_path), str(CHILD.parent)]))
    extra = [str(tmp_path / "film.mkv"), "0", str(tmp_path / "no-ffmpeg")] if mode == "--run" else []
    subprocess.run([sys.executable, str(CHILD), mode, str(tmp_path / "model"), *extra], env=env,
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
    assert seen.read_text() == "11"


@pytest.mark.skipif(os.name == "nt", reason="the fake ffmpeg is a shebang script")
def test_positions_sent_while_the_model_loads_move_the_first_chunk(tmp_path):
    pytest.importorskip("numpy")
    threads = tmp_path / "threads"  # who is already listening while the model loads
    (tmp_path / "faster_whisper.py").write_text(
        "import pathlib, threading, time\nclass WhisperModel:\n    def __init__(self, *a, **k):\n"
        f"        pathlib.Path({str(threads)!r}).write_text(' '.join(t.name for t in threading.enumerate()))\n"
        "        time.sleep(0.5)\n")
    asked = tmp_path / "asked"
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_text(f"#!{sys.executable}\nimport sys, pathlib\n"
                      f"pathlib.Path({str(asked)!r}).write_text(' '.join(sys.argv[1:]))\nsys.exit(1)\n")
    ffmpeg.chmod(0o755)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), str(CHILD.parent)]))
    child = subprocess.Popen([sys.executable, str(CHILD), "--run", str(tmp_path / "model"), "film", "5",
                              str(ffmpeg)], env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
    child.stdin.write("pos 42.0\n")
    child.stdin.flush()
    assert child.wait(timeout=60) == 0
    child.stdin.close()
    assert "speech-positions" in threads.read_text()
    assert "-ss 42.000 -t 10 " in asked.read_text()
