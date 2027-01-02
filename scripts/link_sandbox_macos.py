"""The macOS package's launcher for isolated YouTube work: ``link-sandbox`` (#10800).

    link-sandbox TOOL ARGV...            # cwd = the job's staging folder
    link-sandbox isolation-test JSON     # the fixed test of scripts/link_isolation_test.py
    link-sandbox --prepare               # say whether this Mac can do it at all

It needs no administrator rights and changes no system setting. Three kinds of process take part:

- This launcher. The app stops a job by ending it.
- A supervisor in a session of its own. It is the parent of everything confined, and ends all of it
  as soon as the worker, this launcher or the app ends.
- Confined programs, each alone under macOS's own ``sandbox-exec``: refused by default, unable to
  start another program, able to read the system's libraries and this app, and to write only to the
  staging folder. yt-dlp's only way out is a private UNIX socket to ``link_egress``: public
  addresses, ports 80 and 443, as on Linux, and for that one process only.

yt-dlp cannot start QuickJS or FFmpeg. It asks the supervisor (``packaging/ytdlp_macos.py``), which
accepts only the calls in ``HELPER_CALLS`` and runs each in a sandbox without any network.
If any of this is missing, nothing runs: there is no way around it.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import re
import resource
import select
import selectors
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    sys.path.insert(1, str(Path(__file__).resolve().parent))
import link_egress
import link_isolation_test

SANDBOX = "/usr/bin/sandbox-exec"
TEMPORARY = ".smoothcast-tmp"
TOOLS, HELPERS = ("yt-dlp", "ffprobe"), ("qjs", "ffmpeg", "ffprobe")
PROXY = "http://proxy.invalid:3128"  # a name only ytdlp_macos.py knows; it leads to the socket
MAX_MEMORY, MAX_FILE, CPU_SECONDS = 2 << 30, 1 << 40, 43200
MAX_REQUEST, MAX_ANSWER = 1 << 20, 64 << 20
REFUSED = 2

# What a program needs to start and run at all. Everything that is not named is refused.
PROFILE = """(version 1)
(deny default)
(allow file-read* (literal "/") (subpath "/usr/lib") (subpath "/usr/share/locale") (subpath "/System/Library")
  (subpath "/private/var/db/dyld") (subpath "/System/Volumes/Preboot/Cryptexes")
  (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom") {reads})
(allow file-read-metadata (literal "/tmp") (literal "/var") {ancestors})
(allow file-write-data (literal "/dev/null"))
(allow file-read* file-write* (subpath {staging}))
(deny file-write-create file-write-unlink (literal {staging}))
(deny file-write-acl file-write-flags file-write-mode file-write-owner file-write-setugid)
(if (defined? 'file-link) (deny file-link))
(allow signal (target self))
(deny process-info*)
(allow process-info* (target self))
(allow sysctl-read {sysctls} (sysctl-name-prefix "hw."))
(allow process-exec (literal {program}))
{network}
"""
SYSCTLS = ("kern.osversion", "kern.osrelease", "kern.ostype", "kern.version", "kern.maxfilesperproc",
           "kern.argmax", "kern.usrstack64", "kern.secure_kernel", "kern.osproductversion",
           "security.mac.lockdown_mode_state")

# Exactly what the pinned yt-dlp asks for with the app's own options (yt_dlp/postprocessor/ffmpeg.py
# and yt_dlp/extractor/youtube/jsc/_builtin/quickjs.py). The comments say when.
FILE = re.compile(r"file:(?![.\-])[A-Za-z0-9_.%+=@~\-]{1,200}\.(?:mp4|m4a|webm|mkv|mov|3gp|flv|mp3|aac|ogg|opus|ts)")
ASPECT = re.compile(r"[0-9]{1,3}\.[0-9]{6}")
SCRIPT = object()  # a script that yt-dlp has just written into its temporary folder
_RUN, _END = ("-y", "-loglevel", "repeat+info"), ("-movflags", "+faststart", FILE)
_JOIN = (*_RUN, "-i", FILE, "-i", FILE, "-c", "copy", "-map", "0:v:0", "-map", "1:a:0")
_COPY = (*_RUN, "-i", FILE, "-map", "0", "-dn", "-ignore_unknown", "-c", "copy")
HELPER_CALLS: dict[str, tuple[tuple, ...]] = {
    "qjs": (("--help",), ("--script", SCRIPT)),
    "ffmpeg": (
        ("-bsfs",),
        (*_JOIN, *_END),  # separate picture and sound: nearly every video
        (*_JOIN, "-bsf:a:0", "aac_adtstoasc", *_END),  # the same when the sound came in HLS pieces
        (*_COPY, *_END),  # a second index in the file
        (*_COPY, "-f", "mp4", *_END),  # one film in HLS pieces, or sound in a DASH container
        (*_COPY, "-f", "mp4", "-bsf:a", "aac_adtstoasc", *_END),
        (*_COPY, "-aspect", ASPECT, *_END)),  # an old video that says its picture is stretched
    "ffprobe": (
        ("-bsfs",),
        ("-show_streams", FILE),
        ("-hide_banner", "-show_format", "-show_streams", "-print_format", "json", FILE)),
}


class Refused(Exception):
    """Something the isolation needs is missing or unsuitable."""


def program_folder() -> Path:
    """Contents/MacOS, with this app's own programs."""
    return Path(sys.executable).resolve().parent


def app_folder() -> Path:
    """Contents: the programs, their libraries and their data."""
    return program_folder().parent


def quoted(path: str | Path) -> str:
    text = str(path)
    if not text.isprintable():
        raise Refused("a folder name here cannot be used")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def profile(program: Path, staging: Path, app: Path, egress: Path | None = None) -> str:
    """The rules for one program. Without *egress* it has no network of any kind."""
    reads = [f"(subpath {quoted(app)})"] if egress else [f"(literal {quoted(program)})"]
    shown = (staging, app, program, *([egress] if egress else []))
    ancestors = dict.fromkeys(parent for path in shown for parent in (path, *path.parents))
    return PROFILE.format(
        reads=" ".join(reads), ancestors=" ".join(f"(literal {quoted(path)})" for path in ancestors),
        staging=quoted(staging), program=quoted(program), sysctls=" ".join(f'(sysctl-name "{name}")' for name in SYSCTLS),
        network=f"(allow network-outbound (literal {quoted(egress)}))" if egress else "")


def inside_command(argv: list[str], programs: Path) -> list[str]:
    """What is confined for *argv*: this app's own tools and the fixed test, nothing else."""
    if len(argv) == 2 and argv[0] == "isolation-test":
        json.loads(argv[1])
        return [str(programs / Path(sys.executable).name), "--confined-test", argv[1]]
    tool = Path(argv[0])
    if not tool.is_absolute() or tool.resolve() not in [programs / name for name in TOOLS] or not tool.is_file():
        raise Refused("only SmoothCast's own yt-dlp and FFprobe run here")
    return [str(tool.resolve()), *argv[1:]]


def staging_folder(home: Path, app: Path) -> Path:
    staging = Path.cwd().resolve()
    if (home.is_relative_to(staging) or app.is_relative_to(staging) or staging.is_relative_to(app)
            or staging.stat().st_uid != os.geteuid()
            or staging in (Path("/private/tmp"), Path("/private/var/tmp"), Path("/Users/Shared"))):
        raise Refused("start it in a private folder of your own")
    return staging


def tool_environment(staging: Path) -> dict[str, str]:
    """Nothing of the user's environment: it can hold names and keys."""
    temporary = str(staging / TEMPORARY)
    return {"PATH": "", "HOME": temporary, "TMPDIR": temporary, "LC_ALL": "en_US.UTF-8", "YTDLP_NO_PLUGINS": "1",
            **dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"), PROXY), "NO_PROXY": ""}


def helper_call(words: object, staging: Path) -> tuple[str, list[str]] | None:
    """The helper and its arguments if yt-dlp may ask for this, else None."""
    if not isinstance(words, list) or not words or not all(isinstance(word, str) for word in words):
        return None
    name, rest = Path(words[0]).name, words[1:]

    def fits(word: str, wanted) -> bool:
        if wanted is SCRIPT:
            return Path(word).parent == staging / TEMPORARY and bool(re.fullmatch(r"[A-Za-z0-9_]{1,40}\.js", Path(word).name))
        return word == wanted if isinstance(wanted, str) else bool(wanted.fullmatch(word))
    for call in HELPER_CALLS.get(name, ()):
        if len(call) == len(rest) and all(map(fits, rest, call)):
            return name, rest
    return None


# ------------------------------------------------------------------------------------ the supervisor
def received(channel: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        if not (part := channel.recv(min(size - len(data), 1 << 20))):
            raise EOFError
        data += part
    return bytes(data)


def peer_process(client: socket.socket) -> int:
    """The process at the other end: SOL_LOCAL, LOCAL_PEERPID."""
    return struct.unpack("i", client.getsockopt(0, 2, 4))[0]


def memory_used(pid: int) -> int:
    """Resident bytes: proc_pidinfo, PROC_PIDTASKINFO. macOS has no limit of its own that it keeps to."""
    facts = (ctypes.c_uint64 * 12)()
    done = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo(pid, 4, ctypes.c_uint64(0), facts, ctypes.sizeof(facts))
    return facts[1] if done == ctypes.sizeof(facts) else 0


class Supervisor:
    def __init__(self, launcher: int, app_process: int, staging: Path, command: list[str]):
        self.staging, self.command, self.watched = staging, command, (launcher, app_process)
        self.programs, self.app = program_folder(), app_folder()
        self.children: list[subprocess.Popen] = []
        self.lock = threading.Lock()
        self.private = Path(tempfile.mkdtemp(prefix="sc-link-", dir="/private/tmp"))  # short: a socket's path is limited
        self.egress, self.worker = self.private / "e", 0
        self.temporary: Path | None = None

    def finish(self, code: int) -> None:
        with self.lock:  # our own children, not yet waited for, so these numbers are still theirs
            for child in self.children:
                if child.returncode is None:
                    child.kill()
            if self.temporary:
                shutil.rmtree(self.temporary, ignore_errors=True)
            shutil.rmtree(self.private, ignore_errors=True)
            os._exit(code)

    def take_temporary(self, patience: float = 5.0, ended: Callable[[], bool] = lambda: False) -> None:
        """Make the tools' temporary folder, once an earlier start in this job's folder has ended.

        The app restarts a download to change its speed by killing the launcher. That one's supervisor ends
        its tools first and removes this folder last, a moment later. When *ended* says that this supervisor's
        own launcher or app is gone, it stops here: the folder then belongs to a later start."""
        folder, until = self.staging / TEMPORARY, time.monotonic() + patience
        while True:
            if ended():
                self.finish(REFUSED)
            if not folder.exists() or time.monotonic() >= until:
                break
            time.sleep(0.02)
        if folder.exists():
            shutil.rmtree(folder)  # its supervisor was killed as well
        folder.mkdir(mode=0o700)
        self.temporary = folder

    def start(self, command: list[str], egress: Path | None, **more) -> subprocess.Popen:
        # The launcher sees the folder itself, never a link that led to it. So each program's rules are made
        # only while the folder's name still leads to the folder that this supervisor is in.
        if not os.path.samestat(os.lstat(self.staging), os.stat(".")):
            raise Refused("the job's folder is not the same folder any more")
        rules = profile(Path(command[0]), self.staging, self.app, egress)
        with self.lock:
            child = subprocess.Popen([SANDBOX, "-p", rules, *command], cwd=self.staging, stdin=subprocess.DEVNULL, **more)
            self.children.append(child)
            return child

    def serve_egress(self, server: socket.socket) -> None:
        """The worker's connections through the one egress policy. Anyone else is turned away."""
        policy = link_egress.EgressProxy(None)
        while True:
            client, _ = server.accept()
            try:
                known = peer_process(client) == self.worker != 0
            except (OSError, struct.error):
                known = False
            if known:
                threading.Thread(target=policy.serve, args=(client,), daemon=True).start()
            else:
                client.close()

    def helper(self, words: object) -> dict:
        call = helper_call(words, self.staging)
        if call is None:
            return {"refused": "not a call SmoothCast makes"}
        name, rest = call
        child = self.start([str(self.programs / name), *rest], None, env=tool_environment(self.staging),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = bytearray(), bytearray()
        with selectors.DefaultSelector() as ends:
            ends.register(child.stdout, selectors.EVENT_READ, out)
            ends.register(child.stderr, selectors.EVENT_READ, err)
            while ends.get_map():
                for key, _ in ends.select():
                    part = os.read(key.fd, 1 << 16)
                    if not part:
                        ends.unregister(key.fileobj)
                    key.data.extend(part)
                del err[:-(1 << 20)]  # only its end is ever read
                if len(out) > MAX_ANSWER:
                    child.kill()
                    break
        child.stdout.close()
        child.stderr.close()
        code = child.wait()
        with self.lock:
            self.children.remove(child)
        return {"code": code, "out": out[:MAX_ANSWER].decode("utf-8", "replace"), "err": err.decode("utf-8", "replace")}

    def test_a_helper(self, spec: dict, ended: Callable[[], bool] = lambda: False) -> None:
        """FFprobe, under a helper's rules, tries the addresses that the worker tries next.

        The app listens there and counts what arrives. This only makes sure that FFprobe ran and tried."""
        places = (("127.0.0.1", spec.get("loopback")), ("[::1]", spec.get("loopback6")), (spec.get("lan_ip"), spec.get("lan")))
        addresses = [f"tcp://{host}:{int(port)}" for host, port in places if host and port]
        tries = [(address, self.start([str(self.programs / "ffprobe"), "-hide_banner", "-v", "error", address], None,
                                      env=tool_environment(self.staging), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE))
                 for address in addresses]
        until = time.monotonic() + 20
        for address, child in tries:
            while child.poll() is None:
                if ended():
                    self.finish(REFUSED)
                if time.monotonic() >= until:
                    raise Refused("the test of the rules for helper programs took too long")
                time.sleep(0.02)
            with child.stderr:
                said = child.stderr.read(4096).decode("utf-8", "replace")
            with self.lock:
                self.children.remove(child)
            if child.returncode == 0 or address not in said:
                raise Refused("the rules for helper programs could not be tested")

    def serve_helpers(self, channel: socket.socket) -> None:
        try:
            while True:
                size, = struct.unpack(">I", received(channel, 4))
                if size > MAX_REQUEST:
                    return
                answer = json.dumps(self.helper(json.loads(received(channel, size)))).encode("ascii")
                channel.sendall(struct.pack(">I", len(answer)) + answer)
        except (EOFError, OSError, ValueError, RecursionError):
            pass
        finally:
            channel.close()

    def run(self) -> None:
        """Ends this process. Nothing confined outlives it, the launcher or the app."""
        queue = select.kqueue()
        queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)
                       for pid in self.watched], 0)
        if os.getppid() != self.watched[0]:
            raise Refused("the app that started this is gone")
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE, MAX_FILE))
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.umask(0o077)
        gone = lambda: bool(queue.control([], 1, 0))  # noqa: E731
        self.take_temporary(ended=gone)
        testing = self.command[1:2] == ["--confined-test"]
        network = testing or Path(self.command[0]).name == "yt-dlp"  # FFprobe needs none
        if testing:
            self.test_a_helper(json.loads(self.command[2]), gone)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.egress))
        server.listen(16)
        environment, ours, theirs = tool_environment(self.staging), *socket.socketpair()
        environment.update(SC_LINK_CHANNEL=str(theirs.fileno()), SC_LINK_EGRESS=str(self.egress))
        worker = self.start(self.command, self.egress if network else None, env=environment, pass_fds=(theirs.fileno(),),
                            stdout=subprocess.PIPE if testing else None)
        theirs.close()
        self.worker = worker.pid
        threading.Thread(target=self.serve_egress, args=(server,), daemon=True).start()
        threading.Thread(target=self.serve_helpers, args=(ours,), daemon=True).start()
        if testing:
            threading.Thread(target=self.end_test, args=(worker,), daemon=True).start()
        while worker.poll() is None:
            if queue.control([], 1, 0.1):
                self.finish(REFUSED)  # an app that is killed cannot stop its download
            with self.lock:
                running = [child for child in self.children if child.returncode is None]
            for child in running:
                if memory_used(child.pid) > MAX_MEMORY:
                    if child is worker:
                        self.finish(1)
                    child.kill()
        if testing:
            time.sleep(1)  # end_test may still have a last line to pass on
        self.finish(worker.returncode if 0 <= worker.returncode < 256 else 1)

    def end_test(self, worker: subprocess.Popen) -> None:
        """Pass the report on and stop, while the tested program still runs: ending it is part of the test."""
        for line in worker.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            if line.startswith(b"QUALIFY "):
                self.finish(0)


def launch(argv: list[str]) -> int:
    programs, app = program_folder(), app_folder()
    command, staging = inside_command(argv, programs), staging_folder(Path.home().resolve(), app)
    prepare()
    parent = os.getppid()
    if parent <= 1:
        raise Refused("the app that started this is gone")
    # In a session of its own: the app cancels by ending this launcher's whole process group.
    return subprocess.Popen([sys.executable, "--supervise", str(os.getpid()), str(parent), json.dumps(command)], cwd=staging,
                            start_new_session=True, stdin=subprocess.DEVNULL).wait() & 0xFF


def prepare() -> None:
    if sys.platform != "darwin" or not os.access(SANDBOX, os.X_OK):
        raise Refused("this version of macOS has no sandbox that SmoothCast can use")


# ---------------------------------------------------------------------------------- in the sandbox
def confined_test(spec: dict) -> None:
    def leave_something_running() -> None:
        """A child if it can have one. In any case it leaves its session, ignores signals and stays."""
        try:
            if os.fork() == 0:
                time.sleep(60)
                os._exit(0)
        except OSError:
            pass
        os.setsid()
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            signal.signal(number, signal.SIG_IGN)
    link_isolation_test.isolation(spec, hold=leave_something_running)
    time.sleep(60)


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["--confined-test"]:
            confined_test(json.loads(argv[1]))
            return 0
        if argv[:1] == ["--supervise"]:
            supervisor = Supervisor(int(argv[1]), int(argv[2]), Path.cwd().resolve(), json.loads(argv[3]))
            try:
                supervisor.run()
            except BaseException as exc:  # noqa: BLE001 - whatever it is, nothing may go on running
                print(f"link-sandbox: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                supervisor.finish(REFUSED)
        if argv == ["--prepare"]:
            prepare()
            return 0
        if not argv:
            print("usage: link-sandbox TOOL ARGV...", file=sys.stderr)
            return REFUSED
        return launch(argv)
    except (Refused, OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        print(f"link-sandbox: {type(exc).__name__}: {exc}", file=sys.stderr)
        return REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
