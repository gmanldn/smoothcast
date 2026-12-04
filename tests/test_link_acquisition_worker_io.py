"""#588 worker handling: vanishing temp files and a failing progress callback."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import link_acquisition as la


def test_tree_bytes_tolerates_entries_removed_mid_walk(tmp_path, monkeypatch):
    (tmp_path / "keep.mp4").write_bytes(b"x" * 10)
    (tmp_path / "gone.part").write_bytes(b"y" * 5)
    real = Path.lstat

    def lstat(self, *a, **kw):
        if self.name == "gone.part":
            raise FileNotFoundError(self.name)
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "lstat", lstat)
    assert la._tree_bytes(tmp_path) == 10


def _provider():
    provider = object.__new__(la.CommandProvider)
    provider.launcher = sys.executable
    return provider


@pytest.mark.skipif(os.name != "posix", reason="process group semantics")
def test_run_keeps_draining_when_progress_callback_raises(tmp_path, monkeypatch):
    # _run refuses to start unless FREE_RESERVE + MAX_BYTES (2.5 GiB) is free; that check is
    # product behaviour with its own tests. Fake the probe so this drain test never depends
    # on how full the host's temp filesystem is (#3492).
    roomy = SimpleNamespace(total=64 * 1024**3, used=0, free=64 * 1024**3)
    monkeypatch.setattr(la.shutil, "disk_usage", lambda _path: roomy)
    script = tmp_path / "worker.py"
    # Far more output than a pipe buffer holds: a stalled reader would block it.
    script.write_text(
        "import sys\n"
        "for i in range(3000):\n"
        "    print('SC_PROGRESS', i, 9999, 'x' * 100, flush=True)\n")
    seen = []

    def progress(done, total):
        seen.append(done)
        raise RuntimeError("ui gone")

    workdir = tmp_path / "w"
    workdir.mkdir()
    started = time.monotonic()
    _provider()._run(script, [], workdir, lambda: False, progress, time.monotonic() + 20)
    assert time.monotonic() - started < 15
    assert len(seen) > 1
