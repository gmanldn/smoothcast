#!/usr/bin/env python3
"""Make a packaged SmoothCast cast a film, then open and quit it as a user would (#10484).

    packaged_cast.py /usr/lib/smoothcast/SmoothCast
    packaged_cast.py --cast-only dist/smoothcast-linux.tar.gz

Cast: starts the packaged service exactly as the launcher does, in a private profile, and plays
a short generated film. The film must be checked, converted to HLS, offered to the receiver by
the packaged cast helper and fetched from the packaged stream server. With ``--subtitles`` also a
black film with a subtitle file: the words must be in the picture that is delivered. Everything stays on
loopback: no window, no network discovery and no real receiver.

Open: starts the program with no arguments in a new private profile. It must start its service
and give the right address to the browser (a recorder, through Python's ``BROWSER`` variable).
A second start must reuse the first, and quitting must leave nothing running. A normal start
cannot carry the test flag, so the service looks for receivers on the network: this half runs
only on a GitHub-hosted machine.
"""
from __future__ import annotations

import argparse
import faulthandler
import http.client
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import psutil

import headless_e2e as e2e
import daemon_service
import local_api_transport
from fakecast.receiver import FakeCastReceiver

# What Finder gives an app: no Homebrew folder, unlike the shell that runs this check.
FINDER_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
START_WAIT, CAST_WAIT = 90.0, 120.0
OPEN_WAIT, QUIT_WAIT = 60.0, 30.0
# Notes the address it is given, and the library folders it would load from.
BROWSER = """import json, os, sys
with open(sys.argv[1], "a", encoding="utf-8") as out:
    out.write(json.dumps([sys.argv[2], os.environ.get("LD_LIBRARY_PATH", "")]) + "\\n")
"""


class CastFailed(RuntimeError):
    """The packaged app did not deliver the film, or did not open or quit properly."""


def executable(target: Path, work: Path) -> Path:
    """The program the launcher runs, from an installed copy or a release archive."""
    if not target.name.endswith(".tar.gz"):
        found = target
    else:
        with tarfile.open(target) as archive:
            archive.extractall(work, filter="tar")
        found = next((path for path in (work / "SmoothCast" / "SmoothCast",
                                        work / "SmoothCast.app" / "Contents" / "MacOS" / "SmoothCast")
                      if path.is_file()), work / "SmoothCast")
    if not found.is_file():
        raise CastFailed(f"no SmoothCast program in {target.name}")
    return found


def ffmpeg_for(program: Path) -> str:
    """The FFmpeg shipped beside the program (Windows and macOS), else the one on PATH."""
    shipped = (program.parent / "ffmpeg" / "ffmpeg.exe", program.parent / "ffmpeg")
    return next((str(path) for path in shipped if path.is_file()), "ffmpeg")


def start_env(program: Path, env: dict[str, str]) -> dict[str, str]:
    """*env* as the user's own start would give it: a macOS .app gets Finder's PATH."""
    return {**env, "PATH": FINDER_PATH} if program.parent.parts[-2:] == ("Contents", "MacOS") else env


SUBTITLE = "1\n00:00:00,000 --> 00:00:08,000\nWORDS IN THE PICTURE\n"


def make_film(path: Path, ffmpeg: str = "ffmpeg", picture: str = "testsrc2=size=640x360:rate=25:duration=8") -> Path:
    done = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
         "-f", "lavfi", "-i", picture,
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=8",
         "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
        capture_output=True, text=True, timeout=120, check=False)
    if done.returncode:
        raise CastFailed(f"could not make the test film: {done.stderr[-600:]}")
    return path


def wait(condition, seconds: float):
    deadline = time.monotonic() + seconds
    while not (value := condition()) and time.monotonic() < deadline:
        time.sleep(0.1)
    return value


def lit(ffmpeg: str, address: str) -> int:
    """How many points of the delivered picture, one second in, are bright."""
    done = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-live_start_index", "0", "-i", address, "-ss", "1",
                           "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                          capture_output=True, timeout=60, check=False)
    if done.returncode or not done.stdout:
        raise CastFailed(f"could not look at the delivered picture: {done.stderr[-600:]!r}")
    return sum(point > 160 for point in done.stdout)


def cast(program: Path, *, subtitles: bool = False) -> str:
    """Play one film through the packaged service; return the stream address it was given."""
    sandbox, receiver = e2e.Sandbox(), FakeCastReceiver(port=0)
    receiver.fetch_timeout = 10.0
    process = None
    try:
        receiver.start()
        name = sandbox.media / "Packaged film é.mkv"
        if subtitles:
            film = make_film(name, ffmpeg_for(program), "color=black:size=640x360:rate=25:duration=8")
            film.with_suffix(".srt").write_text(SUBTITLE, encoding="utf-8")
            config = next((sandbox.root / "config").glob("*/config.json"))
            config.write_text(json.dumps({**json.loads(config.read_text(encoding="utf-8")), "burn_subs": True}), encoding="utf-8")
            receiver.slow_segments(5.0)  # the app closes the stream as soon as the receiver has all of it
        else:
            film = make_film(name, ffmpeg_for(program))
        errors = sandbox.root / "daemon.err"
        with errors.open("wb") as log:
            process = subprocess.Popen([str(program), "--core"], cwd=sandbox.root,
                                       env=start_env(program, sandbox.service_env(receiver.port)),
                                       stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=log, start_new_session=True)
        process.err_path = errors  # type: ignore[attr-defined]

        def need(value, problem: str):
            if not value:
                raise CastFailed(f"{problem}\n{e2e.describe_failure(sandbox, process, receiver)}")
            return value

        def offered() -> list[str]:
            return [str((data.get("media") or {}).get("contentId")) for _, data in list(receiver.calls)
                    if data.get("type") == "LOAD"]

        need(e2e.wait_for_socket(sandbox, process, START_WAIT), "the packaged service did not start")
        reply = local_api_transport.request(sandbox.socket_path, "play", {"media": str(film)})
        need(reply.get("ok") and reply["result"].get("accepted"), f"the film was refused: {reply}")
        address = need(wait(offered, CAST_WAIT), "the receiver was never offered the film")[0]
        need(".m3u8" in address, f"the film was not converted to HLS: {address}")
        if subtitles:
            need(wait(lambda: receiver.segments_played or receiver.media_fetch_errors, CAST_WAIT), "the receiver never fetched the film")
            need(lit(ffmpeg_for(program), address) > 200, "the subtitles are not in the delivered picture")
        need(wait(lambda: receiver.media_fetch_results or receiver.media_fetch_errors, CAST_WAIT),
             "the receiver never fetched the film")
        need(not receiver.media_fetch_errors and any(
            item.bytes_received > 0 for item in receiver.media_fetch_results), "the stream was not delivered")
        return address
    finally:
        if process is not None:
            e2e.stop_process(process)
        receiver.stop()
        sandbox.close()


def open_env(program: Path, sandbox: e2e.Sandbox, opened: Path) -> dict[str, str]:
    """A user's own start, but with a private profile and port and a recording browser."""
    recorder = sandbox.root / "browser.py"
    recorder.write_text(BROWSER, encoding="utf-8")
    env = {**sandbox.env(),
           # The app proves that a running service is this user's; Windows has only the variable.
           **{name: os.environ[name] for name in ("USERNAME", "USER", "LOGNAME") if name in os.environ},
           "SMOOTHCAST_PORTAL_BIND": "127.0.0.1",
           "SMOOTHCAST_PORTAL_PORT": str(sandbox.portal_port),
           "BROWSER": shlex.join([sys.executable, "-I", str(recorder), str(opened), "%s"])}
    del env["SMOOTHCAST_TEST_CONTEXT"]  # with it a normal start is refused
    return start_env(program, env)


def running(program: Path, sandbox: e2e.Sandbox, service: int | None) -> dict[int, str]:
    """What the app has running: its service, its own programs and, on Linux, all their children."""
    watchdog = getattr(sandbox._watchdog, "pid", None)
    found = {int(pid): argv for pid, _, argv in (line.partition(" ") for line in e2e.live_processes(sandbox.root))
             if int(pid) != watchdog}
    for process in psutil.process_iter(["exe", "status"]):
        exe = process.info["exe"]
        if process.info["status"] != psutil.STATUS_ZOMBIE and (
                process.pid == service or (exe and Path(exe).is_relative_to(program.parent))):
            found.setdefault(process.pid, str(exe))
    return found


def page(port: int) -> bytes:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", "/")
        reply = connection.getresponse()
        return reply.read() if reply.status == 200 else b""
    except (OSError, http.client.HTTPException):
        return b""
    finally:
        connection.close()


def quit_app(service: int, endpoint: Path) -> None:
    """SIGTERM; on Windows, where that is a hard kill, the request file the service watches."""
    if sys.platform == "win32":
        daemon_service.request_stop(service, path=endpoint.with_name(daemon_service.STOP_REQUEST_NAME))
    else:
        os.kill(service, signal.SIGTERM)


def open_twice_and_quit(program: Path) -> str:
    """Open the app, open it again, quit it; return the address the browser was given."""
    sandbox, service = e2e.Sandbox(), None
    opened, log = sandbox.root / "opened.jsonl", sandbox.root / "launch.log"
    endpoint = sandbox.socket_path.with_name("core.json")
    try:
        config = next((sandbox.root / "config").glob("*/config.json"))
        config.write_text(json.dumps({**json.loads(config.read_text(encoding="utf-8")), "survey_scan": False}),
                          encoding="utf-8")
        env = open_env(program, sandbox, opened)

        def need(value, problem: str):
            if not value:
                logs = [log, *sandbox.root.rglob("core.log"), *sandbox.root.rglob("errors.log")]
                raise CastFailed("\n".join([problem, f"running: {running(program, sandbox, service)}", *(
                    f"--- {path.name} (tail) ---\n{path.read_text('utf-8', 'replace')[-2000:]}"
                    for path in logs if path.is_file())]))
            return value

        def start(which: str) -> int:
            with log.open("ab") as sink:  # a file: a service that kept a pipe open would hang us
                try:
                    code = subprocess.run([str(program)], cwd=sandbox.root, env=env, stdin=subprocess.DEVNULL,
                                          stdout=sink, stderr=sink, timeout=OPEN_WAIT, check=False).returncode
                except subprocess.TimeoutExpired:
                    code = None
            need(code == 0, f"the {which} start did not finish properly (exit {code})")
            need(endpoint.is_file(), f"no service is running after the {which} start")
            return int(json.loads(endpoint.read_text(encoding="utf-8"))["pid"])

        service = start("first")
        visits = [json.loads(line) for line in opened.read_text(encoding="utf-8").splitlines()] if opened.is_file() else []
        need(len(visits) == 1, f"the browser was opened {len(visits)} times, not once")
        address, libraries = visits[0]
        need(address.partition("#")[0] == f"http://127.0.0.1:{sandbox.portal_port}/",
             f"the browser was given the wrong address: {address}")
        need(b"SmoothCast" in page(sandbox.portal_port), f"the page does not answer at {address}")
        need(str(program.parent) not in libraries, f"the browser was given the app's own libraries: {libraries}")

        again = start("second")
        need(again == service, f"the second start replaced the running service ({service}, then {again})")
        need(len(opened.read_text(encoding="utf-8").splitlines()) == 1, "the second start opened another tab")
        need(b"SmoothCast" in page(sandbox.portal_port), "the page stopped answering after the second start")

        quit_app(service, endpoint)
        # Twice: a helper started while the first look was under way is not in that look's list.
        need(wait(lambda: not running(program, sandbox, service) and not running(program, sandbox, service), QUIT_WAIT),
             "the app is still running after it was quit")
        need(not endpoint.exists() and not page(sandbox.portal_port), "the app left its address behind")
        return address
    finally:
        for pid in running(program, sandbox, service):
            try:
                psutil.Process(pid).kill()
            except psutil.Error:
                pass
        sandbox.close()


def require_hosted(environ: dict[str, str]) -> None:
    if environ.get("GITHUB_ACTIONS") != "true" or environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise CastFailed("opening the app searches this network for receivers, so it is allowed only on a "
                         "GitHub-hosted machine; use --cast-only here")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("target", type=Path, help="installed SmoothCast program or .tar.gz release archive")
    parser.add_argument("--cast-only", action="store_true", help="do not open the app: safe on your own computer")
    parser.add_argument("--subtitles", action="store_true", help="also cast a film whose subtitles must be in the picture")
    args = parser.parse_args(argv)
    target = args.target.resolve()
    try:
        # A user's folder may have a space and a letter outside ASCII.
        with tempfile.TemporaryDirectory(prefix="SmoothCast \u00f8 ") as work:
            program = executable(target, Path(work).resolve())
            if not args.cast_only:
                require_hosted(dict(os.environ))
            cast(program)
            if args.subtitles:
                cast(program, subtitles=True)
            if not args.cast_only:
                open_twice_and_quit(program)
    except (CastFailed, OSError, subprocess.SubprocessError, tarfile.TarError) as exc:
        print(f"packaged cast failed: {exc}", file=sys.stderr)
        return 1
    print(f"packaged cast passed: {target.name} delivered a film to the fake receiver"
          + (", and one with its subtitles" if args.subtitles else "")
          + ("" if args.cast_only else ", opened its page once for two starts and quit cleanly"))
    return 0


if __name__ == "__main__":
    faulthandler.dump_traceback_later(240)  # if it is stuck, say where before a caller stops it
    raise SystemExit(main())
