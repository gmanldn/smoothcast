"""Local playback: play a file on this machine with ffplay before casting.

ffplay is part of ffmpeg (already a hard dependency) and opens its own local
window with native playback controls.  The app tracks the process so local
playback and casting never run at the same time.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
import media_tools
import paths
import process_identity

LOG_NAME = "ffplay.log"
_LOG_TAIL_BYTES = 8192


class LocalPlayback:
    """Track a locally playing ffplay process for the selected file."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.log_path: Path | None = None

    @property
    def player(self) -> str | None:
        return media_tools.find_media_tool("ffplay")

    def is_active(self) -> bool:
        if self.proc is None:
            return False
        return self.proc.poll() is None

    def available(self) -> bool:
        return self.player is not None

    def start(self, path: str | Path) -> None:
        """Start playing *path* locally.

        Raises FileNotFoundError when ffplay is missing or the file does not
        exist.  A second start while already playing is a no-op.
        """
        if self.is_active():
            return
        player = self.player
        if player is None:
            raise FileNotFoundError("ffplay is not installed (part of ffmpeg)")
        file_path = Path(path)
        if not file_path.is_file():
            raise FileNotFoundError(f"no such file: {file_path}")
        # A relative name such as "-f" or "concat:x" would be parsed by ffplay
        # as an option or a protocol; an absolute path never can be.
        file_path = file_path.absolute()
        # Keep ffplay's warnings (e.g. an audio device that failed to open)
        # instead of discarding them, so a silent start can be explained.
        log = None
        self.log_path = None
        try:
            log_path = paths.cache_dir() / LOG_NAME
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log = open(log_path, "wb")
            self.log_path = log_path
        except OSError:
            log = None
        try:
            self.proc = subprocess.Popen(
                [
                    player,
                    "-loglevel",
                    "warning",
                    "-window_title",
                    "SmoothCast — local playback",
                    str(file_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=log if log is not None else subprocess.DEVNULL,
                env=process_identity.tagged_environment("local"),
                start_new_session=True,
            )
        finally:
            if log is not None:
                log.close()  # the child keeps its own inherited descriptor

    def failure_reason(self, tail_lines: int = 3) -> str:
        """Why ffplay ended abnormally, or "" while running or after a clean exit."""
        proc = self.proc
        if proc is None:
            return ""
        code = proc.poll()
        if code is None or code == 0:
            return ""
        detail = ""
        if self.log_path is not None:
            try:
                with open(self.log_path, "rb") as fh:  # bounded: the log can be huge
                    fh.seek(0, 2)
                    fh.seek(max(0, fh.tell() - _LOG_TAIL_BYTES))
                    raw = fh.read()
                lines = raw.decode("utf-8", errors="replace").strip().splitlines()
                detail = " | ".join(line.strip() for line in lines[-tail_lines:])
            except OSError:
                detail = ""
        return f"ffplay exited with code {code}" + (f": {detail}" if detail else "")

    def stop(self) -> None:
        """Stop and reap ffplay; do not leave a zombie after forced termination."""
        proc = self.proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=4)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass  # The process may have exited between checks.
            try:
                proc.wait(timeout=4)
            except (OSError, subprocess.TimeoutExpired):
                pass
        finally:
            self.proc = None
