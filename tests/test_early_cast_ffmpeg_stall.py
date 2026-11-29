"""Real ffmpeg reads a paused-then-resumed upload to the end instead of stopping at EOF (#768)."""
import shutil
import subprocess
import threading
import time

import pytest

import growing_http
from growing_http import PartialFile

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def test_ffmpeg_survives_an_upload_pause(tmp_path):
    full = tmp_path / "full.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=6:s=160x120:r=15",
                    "-f", "lavfi", "-i", "sine=d=6", "-movflags", "+faststart", "-shortest", str(full)],
                   check=True)
    data = full.read_bytes()
    part = tmp_path / "u.partial"
    cut = len(data) * 2 // 3
    part.write_bytes(data[:cut])
    state = {"n": cut, "t": time.time()}
    growing_http.register(part, PartialFile(part, len(data), lambda: (state["n"], state["t"]), clock=time.time))
    try:
        def resume():
            time.sleep(2.0)   # upload stalls well after ffmpeg reached the old end
            part.write_bytes(data)
            state.update(n=len(data), t=time.time())
        threading.Thread(target=resume, daemon=True).start()
        out = subprocess.run(["ffmpeg", "-v", "error", "-i", growing_http.input_for(part), "-f", "null", "-"],
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        assert out.stderr.strip() == ""
    finally:
        growing_http.unregister(part)
