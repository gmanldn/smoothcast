"""Temporary (#10798): a real managed update on a hosted runner, timed step by step."""
from __future__ import annotations

import functools
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
T0 = time.monotonic()
DEPTH = [0]


def say(text: str) -> None:
    print(f"{time.monotonic() - T0:8.2f}  {'  ' * DEPTH[0]}{text}", flush=True)


def timed(module, name: str) -> None:
    real = getattr(module, name)

    @functools.wraps(real)
    def call(*args, **kwargs):
        started = time.monotonic()
        DEPTH[0] += 1
        try:
            return real(*args, **kwargs)
        finally:
            DEPTH[0] -= 1
            took = time.monotonic() - started
            if took >= 0.02:
                say(f"{module.__name__}.{name}: {took:.2f} s")
    setattr(module, name, call)


def main() -> int:
    import install_location
    import paths
    installed = install_location.default_directory("linux")
    os.umask(0o077)  # as the unit does
    shutil.rmtree(installed, ignore_errors=True)
    installed.mkdir(parents=True)
    shutil.copytree(ROOT / "src", installed / "src")
    shutil.copytree(ROOT / "setup", installed / "setup")
    for extra in ("sc.py", "pyproject.toml", "smoothcast", "data"):
        source = ROOT / extra
        if source.is_dir():
            shutil.copytree(source, installed / extra)
        elif source.exists():
            shutil.copy(source, installed / extra)
    subprocess.run(["chmod", "-R", "go-rwx", str(installed)], check=True)
    subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", str(installed / ".venv")], check=True)
    os.chdir(installed)
    sys.path[:] = [str(installed / "setup"), str(installed / "src"), *(p for p in sys.path if "scripts/ci" not in p)]
    for name in ("install_location", "paths"):
        sys.modules.pop(name, None)
    import auto_update as au
    import boot_service
    import launch
    import managed_activation as ma
    import managed_probe as mp
    import managed_startup as ms

    paths.config_dir().mkdir(parents=True, exist_ok=True)
    (paths.config_dir() / "config.json").write_text(json.dumps({au.SETTING: True, "mesh_enabled": False}))
    (installed / install_or(boot_service)).write_bytes(boot_service.MARKER)
    stage_root = au.service_stage_root()
    tip = au.latest_tip()
    history = subprocess.run(["git", "-C", str(ROOT), "rev-list", "--first-parent", "-8", "origin/develop"],
                             check=True, capture_output=True, text=True).stdout.split()
    first = history[5]
    say(f"first {first[:12]} then {tip[:12]}")
    say("== install the first version")
    stage = au.stage_candidate(stage_root, first)
    assert au.prepare_generation(installed, stage, first)
    python = installed / ".venv/bin/python"
    txn = ma.activate(installed, first, probe=lambda _release: True, runtime=python)
    ma.acknowledge(installed, txn, first)

    for name in ("latest_tip", "official_ancestor", "_prepared_for_window", "validate_staged", "health_probe",
                 "prepare_generation", "install_generation", "defer_managed_switch", "warm_bytecode", "activate_service_stage",
                 "prepare_service_candidate"):
        timed(au, name)
    timed(ma, "verify_release")
    timed(mp, "default_probe")
    timed(mp, "daemon_importable")
    timed(mp.bootstrap, "works")
    timed(mp.bootstrap, "check_tools")
    for name in ("settle", "pending", "active_launch", "adopt_pending", "await_acknowledgement"):
        timed(ms, name)
    timed(launch, "runtime_environment")
    timed(boot_service, "_settle_dead_start")

    say("== old version serving: prepare the next one")
    au.stage_candidate(stage_root, tip)
    assert au.prepare_service_candidate(installed, stage_root, tip), au
    wait_for_bytecode = os.environ.get("WAIT_WARM") == "1"
    if wait_for_bytecode:
        time.sleep(40)

    say("== old service has stopped; this is the gap")
    started = time.monotonic()
    done = threading.Event()

    def watch() -> None:
        import daemon_launch
        while not done.wait(0.05):
            endpoint = daemon_launch.read_endpoint()
            if not endpoint:
                continue
            try:
                with urllib.request.urlopen(endpoint["url"], timeout=2) as answer:
                    answer.read()
            except OSError:
                continue
            say(f"== the page answers after {time.monotonic() - started:.2f} s")
            time.sleep(6)
            out = subprocess.run(["sqlite3", "-version"], capture_output=True)
            del out
            os.kill(os.getpid(), signal.SIGTERM)
            return
    threading.Thread(target=watch, daemon=True).start()
    os.environ["PYTHONPATH"] = "setup:src"
    code = boot_service.run_service(installed)
    done.set()
    say(f"supervisor ended with {code}; running version is {ma.read_active(installed)['current'][:12]}")
    assert ma.read_active(installed)["current"] == tip
    release = installed / "releases" / tip
    profile(release, python)
    return 0


def install_or(_boot) -> str:
    import install_location
    return install_location.BOOT_SERVICE_MARKER


def profile(release: Path, python: Path) -> None:
    """Where the daemon itself spends its start, warm."""
    import daemon_launch
    env = daemon_launch.launch_environment({k: v for k, v in os.environ.items() if k not in ("PYTHONPATH",)})
    script = release / "src/sc_core_daemon.py"
    report = Path("/tmp/daemon.prof")
    code = ("import cProfile,sys,runpy,atexit,threading,os\n"
            f"sys.path.insert(0,{str(release / 'src')!r}); sys.argv=[{str(script)!r}]\n"
            "p=cProfile.Profile()\n"
            "def stop():\n import time; time.sleep(14); p.dump_stats('/tmp/daemon.prof') if False else None; os.kill(os.getpid(),15)\n"
            "threading.Thread(target=stop,daemon=True).start()\n"
            "p.enable()\n"
            "try:\n runpy.run_path(sys.argv[0],run_name='__main__')\n"
            "except SystemExit: pass\n"
            f"finally:\n p.disable(); p.dump_stats({str(report)!r})\n")
    subprocess.run([str(python), "-c", code], env=env, cwd=release, timeout=90, check=False)
    import pstats
    text = io.StringIO()
    stats = pstats.Stats(str(report), stream=text)
    stats.sort_stats("cumulative").print_stats(70)
    print(text.getvalue())
    lines = subprocess.run([str(python), "-X", "importtime", "-c", "import sc_core_daemon"],
                           env={**env, "PYTHONPATH": str(release / "src")}, cwd=release, capture_output=True, text=True)
    rows = [r for r in lines.stderr.splitlines() if "|" in r]
    rows.sort(key=lambda r: -int(r.split("|")[1].strip()) if r.split("|")[1].strip().isdigit() else 0)
    print("\n".join(rows[:25]))


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "setup"), str(ROOT / "src")]
    raise SystemExit(main())
