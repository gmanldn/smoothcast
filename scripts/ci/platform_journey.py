#!/usr/bin/env python3
"""The core journey, budgets and packaged install of one system, as JSON (#9438).

    python3 scripts/ci/platform_journey.py --runner github-macos-15 --out data/platform_status/macos.json

One daemon on loopback with a fake receiver. Every step is pass, fail or not run;
nothing is assumed. ``render_platform_status.py`` turns the JSON into the table.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "src", ROOT / "scripts", ROOT / "scripts" / "ci", ROOT / "tests", ROOT):
    sys.path.insert(0, str(_path))

SYSTEMS = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}
JOURNEY = ("start the daemon", "join the room", "queue a file", "cast to the receiver",
           "pause", "seek", "stop")

# Appended to the sandbox's sitecustomize: records each FFmpeg command line the daemon starts.
FFMPEG_AUDIT = """
import json, os, sys
def _audit(event, args):
    if event == "subprocess.Popen" and args[1] and "ffmpeg" in os.path.basename(str(args[0] or args[1][0])):
        with open(os.environ["SC_FFMPEG_LOG"], "a", encoding="utf-8") as log:
            log.write(json.dumps([str(part) for part in args[1]]) + "\\n")
if os.environ.get("SC_FFMPEG_LOG"):
    sys.addaudithook(_audit)
"""


def encoder_of(commands: list[list[str]]) -> str | None:
    """The video encoder of the last command that wrote video."""
    for command in reversed(commands):
        for flag, value in zip(command, command[1:]):
            if flag in ("-c:v", "-vcodec", "-codec:v"):
                return value
    return None


def _until(predicate, what: str, timeout: float = 45.0):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(what)
        time.sleep(0.5)  # the room paces status reads


def journey() -> tuple[dict, str | None]:
    """Run the steps in order; after a failure the rest are ``not run``."""
    import headless_e2e as e2e
    import local_api_transport
    from daemon_isolation import guarded
    from fakecast.receiver import FakeCastReceiver

    results: dict[str, dict] = {}
    box = guarded(e2e.Sandbox())
    receiver = FakeCastReceiver(port=0)
    receiver.start()
    log = box.root / "ffmpeg.log"
    with (box.block / "sitecustomize.py").open("a", encoding="utf-8") as site:
        site.write(FFMPEG_AUDIT)
    proc = None
    client = e2e.PortalClient(box.portal_port)
    # MPEG-4 Part 2 in AVI: a Cast receiver cannot play it, so the node must encode.
    film = box.media / "Fixture film.avi"

    def calls(kind: str) -> int:
        return sum(1 for _, data in list(receiver.calls) if data.get("type") == kind)

    def playback() -> str:
        reply = local_api_transport.request(box.socket_path, "status", {})
        return reply["result"]["room"]["playback"]["status"]

    def start() -> str:
        nonlocal proc
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25",
                        "-f", "lavfi", "-i", "sine", "-t", "60", "-c:v", "mpeg4", "-c:a", "mp3",
                        str(film)], check=True, timeout=120)
        env = {**box.service_env(receiver.port), "SC_FFMPEG_LOG": str(log)}
        proc = subprocess.Popen([sys.executable, str(ROOT / "sc.py"), "--core"], cwd=box.root, env=env,
                                stdout=subprocess.DEVNULL, stderr=(box.root / "service.err").open("wb"))
        assert e2e.wait_for_socket(box, proc, 90), (box.root / "service.err").read_text("utf-8", "replace")[-400:]
        return ""

    def join() -> str:
        client.login("Guest")
        return ""

    def queue() -> str:
        client.upload(film)
        _until(client.queue_ids, "the file never reached Up Next")
        return ""

    def cast() -> str:
        client.play_queue_item(client.queue_ids()[0])
        _until(lambda: calls("LOAD") and playback() == "playing", "the receiver never played it", 90)
        return ""

    def pause() -> str:
        client.action("play_pause")
        _until(lambda: calls("PAUSE") and playback() == "paused", "never paused")
        return ""

    def seek() -> str:
        before = calls("SEEK") + calls("LOAD")
        client.action("seek", value=30)
        _until(lambda: calls("SEEK") + calls("LOAD") > before, "the receiver got no seek")
        return ""

    def stop() -> str:
        client.action("stop")
        _until(lambda: playback() == "idle", "never stopped")
        return ""

    try:
        broken = ""
        for name, step in zip(JOURNEY, (start, join, queue, cast, pause, seek, stop)):
            if broken:
                results[name] = {"result": "not run", "detail": f"after '{broken}' failed"}
                continue
            try:
                results[name] = {"result": "pass", "detail": step()}
            except Exception as error:  # noqa: BLE001 - a failed step is the measurement
                broken = name
                results[name] = {"result": "fail", "detail": f"{type(error).__name__}: {error}"[:400]}
        commands = [json.loads(line) for line in log.read_text("utf-8").splitlines()] if log.exists() else []
    finally:
        if proc is not None and proc.poll() is None:
            e2e.stop_process(proc, 30)
        receiver.stop()
        box.close()
    return results, encoder_of(commands)


def budgets() -> dict:
    """Every budget of docs/VISION.md that one machine can measure."""
    import vision_budgets

    measured = {}
    for key, measure in vision_budgets.MEASURES.items():
        limit, unit = vision_budgets.BUDGETS[key][1:3]
        try:
            value = measure()
        except Exception as error:  # noqa: BLE001 - an unmeasurable budget stays unproven
            measured[key] = {"limit": limit, "unit": unit, "value": None,
                             "reason": f"{type(error).__name__}: {error}"[:200]}
        else:
            measured[key] = {"limit": limit, "unit": unit, "value": value}
    return measured


def packaged_install() -> dict:
    """sdist, wheel from the sdist, install in a fresh venv, run the entry points."""
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "ci" / "verify_installed_artifact.py")],
                          capture_output=True, text=True, timeout=900, check=False)
    return {"result": "pass" if done.returncode == 0 else "fail",
            "detail": "" if done.returncode == 0 else (done.stderr or done.stdout)[-400:]}


def skips(junit: Path) -> dict[str, int]:
    """Skipped test count by reason from a JUnit report."""
    import xml.etree.ElementTree as ElementTree  # our own report

    found: dict[str, int] = {}
    for skipped in ElementTree.parse(junit).getroot().iter("skipped"):
        reason = " ".join((skipped.get("message") or "no reason given").split())[:120]
        found[reason] = found.get(reason, 0) + 1
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runner", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--junit", type=Path, help="JUnit report to count skipped tests from")
    parser.add_argument("--run-url", default="")
    args = parser.parse_args(argv)
    os.environ.setdefault("SMOOTHCAST_TEST_CONTEXT", "1")
    os.environ.setdefault("TMPDIR", tempfile.gettempdir())
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                            text=True, check=True).stdout.strip()
    steps, encoder = journey()
    report = {"system": SYSTEMS[platform.system()], "measured": datetime.date.today().isoformat(),
              "commit": commit, "runner": args.runner, "run_url": args.run_url, "journey": steps,
              "encoder": encoder, "install": packaged_install(), "budgets": budgets(),
              "skips": skips(args.junit) if args.junit and args.junit.is_file() else None}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    failed = [name for name, step in steps.items() if step["result"] != "pass"]
    if report["install"]["result"] != "pass":
        failed.append("packaged install")
    if failed:
        print(f"{report['system']} lane failed: {', '.join(failed)}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
