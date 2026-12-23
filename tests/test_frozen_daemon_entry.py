"""The packaged (PyInstaller) entry can start the headless daemon without GTK (#2007).

``packaging/SmoothCast.spec`` freezes ``src/frozen_entry.py`` -> ``cli.main``. In a bundle
``sys.executable`` is the bundle, so the daemon cannot be started as ``python
sc_core_daemon.py``; ``SmoothCast --core`` must reach it. The child process here marks
itself frozen, blocks ``gi`` at the import system and holds the core lock first, so the
daemon proves it was reached by refusing as a second owner (exit 3) before it opens any
receiver, portal or window. Frozen behaviour on a real bundle is UNVERIFIED (no
PyInstaller build runs in this suite).
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest

import owner_arbitration

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="flock held in the test process")
fcntl = pytest.importorskip("fcntl")

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def runtime() -> Path:
    """A private, short XDG_RUNTIME_DIR (#3588).

    Under xdist ``tmp_path`` is long enough that ``ipc_platform.default_endpoint_path``
    silently falls back to the shared ``/tmp/smoothcast-<uid>`` dir: parallel workers then
    raced on its mkdir and could take the real daemon's core lock. Keep it under the
    AF_UNIX limit and prove the socket really lives inside it.
    """
    path = Path(tempfile.mkdtemp(prefix="scf", dir="/tmp"))
    try:
        sock = owner_arbitration.socket_path({"XDG_RUNTIME_DIR": str(path)})
        assert path in sock.parents, f"socket fell back outside the private dir: {sock}"
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
CHILD = r"""
import runpy, sys
sys.path.insert(0, {src!r})
sys.frozen = True
class BlockGi:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("gi", "_gi", "gi_lazy"):
            raise ImportError("gi is blocked: " + name)
sys.meta_path.insert(0, BlockGi())
sys.argv = ["SmoothCast", *{argv!r}]
try:
    runpy.run_path({entry!r}, run_name="__main__")
except SystemExit as stop:
    code = stop.code
else:
    code = 0
print("GI_LOADED", any(m.split(".")[0] in ("gi", "_gi") for m in sys.modules))
print("CORE_IMPORTED", "sc_core_daemon" in sys.modules)
sys.exit(code)
"""


def _run(tmp_path: Path, runtime: Path, argv: list[str]) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("SMOOTHCAST_")}
    env.update(HOME=str(tmp_path), XDG_RUNTIME_DIR=str(runtime),
               XDG_STATE_HOME=str(tmp_path / "state"), XDG_CACHE_HOME=str(tmp_path / "cache"),
               XDG_CONFIG_HOME=str(tmp_path / "config"), XDG_DATA_HOME=str(tmp_path / "data"))
    code = CHILD.format(src=str(ROOT / "src"), argv=argv, entry=str(ROOT / "src" / "frozen_entry.py"))
    return subprocess.run([sys.executable, "-I", "-c", code], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)


def test_frozen_core_flag_reaches_the_daemon_without_gi(tmp_path, runtime):
    sock = owner_arbitration.socket_path({"XDG_RUNTIME_DIR": str(runtime)})
    sock.parent.mkdir(mode=0o700, parents=True)
    held = os.open(owner_arbitration.core_lock_path(sock), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        result = _run(tmp_path, runtime, ["--core"])
    finally:
        os.close(held)
    assert result.returncode == 3, result.stderr[-800:]  # sc_core_daemon.ALREADY_RUNNING
    assert "GI_LOADED False" in result.stdout and "CORE_IMPORTED True" in result.stdout
    assert "already running" in result.stderr


def test_frozen_default_start_is_still_the_gtk_application(tmp_path, runtime):
    """The cutover PR owns the default; --core must not change what a bare launch does."""
    result = _run(tmp_path, runtime, [])
    assert "CORE_IMPORTED False" in result.stdout
