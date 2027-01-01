"""#9813: scripts run servers and test rigs outside pytest and must leave the user's folders alone."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHORT = ["--rounds", "1"]
# Runs the real script as __main__ with browsers blocked, then reports where its state would go.
PROBE = """
import runpy, sys
script, src, args = sys.argv[1], sys.argv[2], sys.argv[3:]
sys.modules["playwright"] = sys.modules["playwright.sync_api"] = None
sys.path.insert(0, script.rpartition({sep!r})[0])
sys.argv = [script, *args]
try:
    runpy.run_path(script, run_name="__main__")
except BaseException as exc:
    print("script ended:", repr(exc), file=sys.stderr)
sys.path.insert(0, src)
import paths
print("CONFIG=" + str(paths.config_dir()))
"""


@pytest.mark.parametrize("script, args", [
    ("control_latency_benchmark.py", ["--clients", "1", *SHORT]),
    ("freshness_benchmark.py", SHORT),
    ("soak.py", ["--help"]),
    ("reliability_benchmark.py", ["--help"]),
    ("visual_gallery.py", ["--help"]),
    ("manual_screenshots.py", []),
    ("ci/bench_mesh_transfers.py", ["--help"]),
    ("ci/bench_mesh_first_frame.py", ["--help"]),
])
def test_a_script_never_creates_state_in_the_users_folders(tmp_path, script, args):
    home, config = tmp_path / "home", tmp_path / "xdg-config"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "PYTEST_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(config), LOCALAPPDATA=str(tmp_path / "local"),
               XDG_CONFIG_HOME=str(config), PYTHONPATH=os.pathsep.join(filter(None, sys.path)))
    path = str(ROOT / "scripts" / Path(script))
    done = subprocess.run([sys.executable, "-c", PROBE.format(sep=os.sep), path, str(ROOT / "src"), *args],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    used = Path(done.stdout.rsplit("CONFIG=", 1)[1].strip())
    assert tmp_path not in used.parents, f"{script} still resolves config to {used}\n{done.stderr}"
    assert [p for p in tmp_path.rglob("cast-control")] == [], done.stderr
