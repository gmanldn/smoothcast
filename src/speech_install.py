"""Installing the optional speech engine: only when the host asks, with progress, and ended when told (#8530)."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time

import error_log
import paths
import task_runtime

PACKAGE = "faster-whisper>=1.0,<2"
CHILD = str(pathlib.Path(__file__).with_name("subtitle_transcribe.py"))
LOG_TAIL = 2000
# Held around "is the package there? if not, pip": two features install the same package here.
PACKAGES = threading.Lock()
PIP_TIMEOUT, MODELS_TIMEOUT = 3600, 4 * 3600  # a slow line is no failure: the host can cancel
SPARE_DISK = 500 * 1024 * 1024  # left free for playback


def _tail(data: bytes | str | None) -> str:
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    return (data or "")[-LOG_TAIL:].strip()


def model_dir() -> pathlib.Path:
    return paths.data_dir() / "speech-model-tiny"


def _package_present() -> bool:
    """Installed whole: pip writes its record of a package only after the last of its files."""
    if importlib.util.find_spec("faster_whisper") is None:
        return False
    try:
        return importlib.metadata.distribution("faster-whisper").files is not None  # None without its record
    except importlib.metadata.PackageNotFoundError:
        return False


def _can_install() -> bool:
    # Only ever into SmoothCast's own environment, never the system Python.
    return sys.prefix != sys.base_prefix and importlib.util.find_spec("pip") is not None


def _bytes_in(folder: pathlib.Path) -> int:
    total = 0
    for place, _folders, names in os.walk(folder):
        for name in names:
            try:
                total += os.lstat(os.path.join(place, name)).st_size
            except OSError:
                continue  # renamed when it was complete
    return total


class Installer:
    """The part of ``SpeechEngine`` that installs. Thread-safe."""

    def __init__(self, *, run=None, present=_package_present, can_install=_can_install, folder=model_dir) -> None:
        self._run = run or self._run_tracked
        self._present, self._can_install, self._folder = present, can_install, folder
        self._lock = threading.RLock()
        self._installer = None  # the running install step, so that closing can kill it
        self._closed = False
        self._installing = self._cancelled = False
        self._step, self._fetched = "", 0  # of the install: what it is at, bytes of the models here
        self._larger = ""  # the one larger model being fetched, if that is what is installed
        self._error = ""

    def _program(self) -> bool:
        """The package is here and nothing has shown it to be broken."""
        return self._present() and not (self._folder() / "repair").is_file()

    def ready(self) -> bool:
        return (self._folder() / "ready").is_file() and self._program()

    @property
    def install_error(self) -> str:
        return self._error

    def available(self) -> str:
        """Whether films can be read here, whatever is being read now."""
        return ("installing" if self._installing and not self._larger else "ready" if self.ready() else
                "missing" if self._present() or self._can_install() else "unavailable")

    def upgradable(self) -> bool:
        """An older install without the better speech model or the voice model (#9950)."""
        folder = self._folder()
        return self.ready() and not ((folder / "base" / "ready").is_file()
                                     and (folder / "voxceleb_resnet34_LM.onnx").is_file())

    def install(self) -> bool:
        with self._lock:
            if self._closed or self._installing or (self.ready() and not self.upgradable()) or not (self._present() or self._can_install()):
                return False
            import speech_models  # loaded with the page
            need = speech_models.models_bytes() + (0 if self._program() else speech_models.PROGRAM_DISK_MB * 10**6)
            if self._free_disk() < need + SPARE_DISK:
                self._error = f"There is not enough free disk space: this needs {round((need + SPARE_DISK) / 1e6)} MB."
                return False
            self._installing, self._cancelled, self._error = True, False, ""
            self._step, self._fetched, self._larger = "program", 0, ""
        self._spawn("speech-install", "sc-speech-install", self._install)
        return True

    def has_larger(self, name: str) -> bool:
        return self.ready() and (self._folder() / name / "ready").is_file()

    def install_larger(self, name: str) -> bool:
        """Fetch one larger model for the engine that is here; films can be read meanwhile."""
        import speech_models  # loaded with the page
        size = speech_models.LARGER[name].model.size
        with self._lock:
            if self._closed or self._installing or not self.ready() or self.has_larger(name):
                return False
            if self._free_disk() < size + SPARE_DISK:
                self._error = f"There is not enough free disk space: this needs {round((size + SPARE_DISK) / 1e6)} MB."
                return False
            self._installing, self._cancelled, self._error = True, False, ""
            self._step, self._fetched, self._larger = "models", 0, name
        self._spawn("speech-install", "sc-speech-install", self._install)
        return True

    def cancel_install(self) -> None:
        """End a running install. Files that arrived whole are kept, and the next one fetches the others."""
        with self._lock:
            self._cancelled, process = self._installing, self._installer
        if process is not None:
            process.kill()

    def _free_disk(self) -> int:
        folder = self._folder()
        while not folder.exists():
            folder = folder.parent
        return shutil.disk_usage(folder).free

    def install_view(self) -> dict | None:
        """How far a running install is, in whole megabytes; None when there is none."""
        if not self._installing:
            return None
        import speech_models  # loaded with the page
        total = speech_models.LARGER[self._larger].model.size if self._larger else speech_models.models_bytes()
        return {"step": self._step, "done": int(min(self._fetched, total) / 1e6), "total": round(total / 1e6)}

    @staticmethod
    def _spawn(name: str, thread_name: str, work) -> None:
        runtime = task_runtime.shared()
        runtime.spawn_daemon(name, runtime.scope(), lambda _scope: work(), thread_name=thread_name)

    def _run_tracked(self, command, *, check, capture_output, timeout):
        """``subprocess.run`` for the install steps, but ``close`` can reach the process."""
        with self._lock:
            if self._closed or self._cancelled:
                raise OSError("The install was ended")
            process = self._installer = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            until = time.monotonic() + timeout
            while True:
                try:
                    out, err = process.communicate(timeout=1.0)
                    break
                except subprocess.TimeoutExpired:
                    self._fetched = _bytes_in(self._folder() / self._larger)
                    if time.monotonic() > until or self._closed or self._cancelled:  # a child of it may keep the pipe
                        raise
        finally:
            self._installer = None
            if process.returncode is None:  # timed out or interrupted
                process.kill()
                process.wait()
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command, out, err)

    def _loads(self) -> bool:
        """Whether the installed program can be loaded at all."""
        try:
            self._run([sys.executable, "-c", "import faster_whisper"], check=True, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            return False
        return True

    def _fetch_larger(self, folder: pathlib.Path) -> None:
        self._run([sys.executable, CHILD, "--download", str(folder), self._larger],
                  check=True, capture_output=True, timeout=MODELS_TIMEOUT)
        self._step = "check"
        self._run([sys.executable, CHILD, "--check", str(folder / self._larger)],
                  check=True, capture_output=True, timeout=300)
        if not self._closed and not self._cancelled:
            (folder / self._larger / "ready").touch()

    def _install(self) -> None:
        folder = self._folder()
        try:
            if self._larger:
                return self._fetch_larger(folder)
            while not PACKAGES.acquire(timeout=0.5):
                if self._closed or self._cancelled:
                    return
            try:
                if not self._program():
                    repair = ["--force-reinstall"] if self._present() else []
                    self._run([sys.executable, "-m", "pip", "install", "--only-binary=:all:", *repair, PACKAGE],
                              check=True, capture_output=True, timeout=PIP_TIMEOUT)
                    (folder / "repair").unlink(missing_ok=True)
                    importlib.invalidate_caches()
            finally:
                PACKAGES.release()
            folder.mkdir(parents=True, exist_ok=True)
            for part in folder.rglob("*.incomplete"):  # of an ended install: the hub starts such a file afresh
                part.unlink(missing_ok=True)
            self._step = "models"
            self._run([sys.executable, CHILD, "--download", str(folder)],
                      check=True, capture_output=True, timeout=MODELS_TIMEOUT)
            self._step = "check"
            self._run([sys.executable, CHILD, "--check", str(folder)],
                      check=True, capture_output=True, timeout=300)
            if not self._closed and not self._cancelled:
                (folder / "ready").write_text("tiny\n", encoding="utf-8")
        except Exception as exc:  # noqa: BLE001 - offline, no wheel, full disk: all one honest state
            if self._closed or self._cancelled:
                return  # killed by us, not a failure
            error_log.log(f"Speech engine install failed: {_tail(getattr(exc, 'stderr', None))}",
                          exc_info=True, code="cast.backend_failure")
            if self._step != "program" and not self._larger and not self._loads():
                (folder / "ready").unlink(missing_ok=True)
                (folder / "repair").touch()  # the next press installs the program again, not only the models
            self._error = "Installation failed. Check the internet connection and free disk space, then try again."
        finally:
            self._installing = False
