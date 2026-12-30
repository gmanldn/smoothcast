#!/usr/bin/env python3
"""Make a packaged SmoothCast cast a film to a fake receiver on this machine (#10484).

    packaged_cast.py /usr/lib/smoothcast/SmoothCast
    packaged_cast.py dist/smoothcast-linux.tar.gz

Starts the packaged service exactly as the launcher does, in a private profile, and plays a
short generated film. The film must be checked, converted to HLS, offered to the receiver by
the packaged cast helper and fetched from the packaged stream server. Everything stays on
loopback: no window, no network discovery and no real receiver.
"""
from __future__ import annotations

import argparse
import faulthandler
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import headless_e2e as e2e
import local_api_transport
from fakecast.receiver import FakeCastReceiver

# What Finder gives an app: no Homebrew folder, unlike the shell that runs this check.
FINDER_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
START_WAIT, CAST_WAIT = 90.0, 120.0


class CastFailed(RuntimeError):
    """The packaged app did not deliver the film."""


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
    """The FFmpeg shipped beside the program (Windows), else the one on PATH."""
    bundled = program.parent / "ffmpeg" / "ffmpeg.exe"
    return str(bundled) if bundled.is_file() else "ffmpeg"


def start_env(program: Path, env: dict[str, str]) -> dict[str, str]:
    """*env* as the user's own start would give it: a macOS .app gets Finder's PATH."""
    return {**env, "PATH": FINDER_PATH} if program.parent.parts[-2:] == ("Contents", "MacOS") else env


def make_film(path: Path, ffmpeg: str = "ffmpeg") -> Path:
    done = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
         "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=8",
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


def cast(program: Path) -> str:
    """Play one film through the packaged service; return the stream address it was given."""
    sandbox, receiver = e2e.Sandbox(), FakeCastReceiver(port=0)
    receiver.fetch_timeout = 10.0
    process = None
    try:
        receiver.start()
        film = make_film(sandbox.media / "Packaged film é.mkv", ffmpeg_for(program))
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("target", type=Path, help="installed SmoothCast program or .tar.gz release archive")
    target = parser.parse_args(argv).target.resolve()
    try:
        with tempfile.TemporaryDirectory(prefix="sc-packaged-cast-") as work:
            cast(executable(target, Path(work)))
    except (CastFailed, OSError, subprocess.SubprocessError, tarfile.TarError) as exc:
        print(f"packaged cast failed: {exc}", file=sys.stderr)
        return 1
    print(f"packaged cast passed: {target.name} delivered a film to the fake receiver")
    return 0


if __name__ == "__main__":
    faulthandler.dump_traceback_later(240)  # if it is stuck, say where before a caller stops it
    raise SystemExit(main())
