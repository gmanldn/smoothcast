#!/app/bin/python3 -I
"""The Flatpak's own launcher for isolated YouTube downloads (#10766).

    link-sandbox /app/bin/yt-dlp|/app/bin/ffprobe ARGV...      # cwd = the job's staging folder
    link-sandbox isolation-test JSON
    link-sandbox --prepare

The tool runs in a second sandbox that Flatpak itself makes: no network, none of the user's files,
no session bus, and only the staging folder is writable. Its one way out is HTTP(S) through the same
filtering proxy as everywhere else (``link_egress``), over a descriptor it is handed at the start.

Flatpak ends such a sandbox only when asked, so this program first makes sure that it can see the
sandbox's first process, and refuses to start the tool when it cannot. A watcher in a session of its
own kills that process as soon as this program ends, in whatever way, and the system then ends
everything else in the sandbox. Standard library only.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_egress

PROXY_PORT = 3128
TOOLS = ("/app/bin/yt-dlp", "/app/bin/ffprobe")
TEST = Path(__file__).resolve().with_name("link_isolation_test.py")
SPAWN = "/usr/bin/flatpak-spawn"
START_SECONDS = 20.0
INFO = Path("/.flatpak-info")
BUS = "unix:path=/run/flatpak/bus"
INSIDE = r"""
import ctypes, os, resource, signal, socket, struct, subprocess, sys, threading
control = socket.socket(fileno=int(sys.argv[1]))
SOCK = "/proc/self/fd/" + sys.argv[2]  # the launcher's proxy; its file is already gone
staging, command = sys.argv[3], sys.argv[4:]
def only_writes_to(folder):
    '''Nothing outside *folder* can be written, this sandbox's own home and /tmp in memory included.'''
    system = ctypes.CDLL(None, use_errno=True)
    def call(number, *args):
        done = system.syscall(ctypes.c_long(number), *args)
        if done < 0:
            raise OSError(ctypes.get_errno(), "this system cannot limit writing")
        return done
    version = call(444, None, ctypes.c_size_t(0), ctypes.c_uint32(1))
    # Write, remove and create anything; move between folders and truncate where the system knows them.
    rights = 0b1111111110010 | (1 << 13 if version >= 2 else 0) | (1 << 14 if version >= 3 else 0)
    wanted = ctypes.c_uint64(rights)
    rules = call(444, ctypes.byref(wanted), ctypes.c_size_t(8), ctypes.c_uint32(0))
    for path, allowed in ((folder, rights), ("/dev/null", rights & (1 << 1 | 1 << 14))):
        place = os.open(path, os.O_PATH | os.O_CLOEXEC)
        rule = ctypes.create_string_buffer(struct.pack("=Qi", allowed, place), 12)
        call(445, ctypes.c_int(rules), ctypes.c_int(1), rule, ctypes.c_uint32(0))
        os.close(place)
    if system.prctl(38, 1, 0, 0, 0):
        raise OSError("prctl")
    call(446, ctypes.c_int(rules), ctypes.c_uint32(0))
    os.close(rules)
only_writes_to(staging)
control.sendall(b"here")
if control.recv(4) != b"go":
    sys.exit(70)
control.close()
def pipe(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try: s.shutdown(socket.SHUT_RDWR)
            except OSError: pass
def relay(client):
    up = socket.socket(socket.AF_UNIX)
    try:
        up.connect(SOCK)
    except OSError:
        client.close(); return
    threading.Thread(target=pipe, args=(client, up), daemon=True).start()
    threading.Thread(target=pipe, args=(up, client), daemon=True).start()
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", %(port)d)); srv.listen(16)
def accept():
    while True:
        c, _ = srv.accept(); relay(c)
threading.Thread(target=accept, daemon=True).start()
own = staging + "/.smoothcast-tmp"
os.mkdir(own, 0o700)
env = {"PATH": "/app/bin:/usr/bin", "LANG": "C.UTF-8", "HOME": own, "TMPDIR": own, "NO_PROXY": "", "no_proxy": ""}
for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    env[k] = "http://127.0.0.1:%(port)d"
def limits():
    # Backstops only: link_acquisition stops a job on free space and on time (MAX_JOB_SECONDS).
    resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 40, 1 << 40))
    resource.setrlimit(resource.RLIMIT_CPU, (43200, 43200))
    os.setsid()
sys.exit(subprocess.call(command, env=env, preexec_fn=limits))
""" % {"port": PROXY_PORT}


class Refused(Exception):
    """The tool was not started."""


def app_id() -> str:
    """This app's own name, as Flatpak wrote it: the qualification starts us with an empty environment."""
    found = re.search(r"^\[Application\]\n(?:[^\[\n].*\n)*?name=([\w.-]+)$", INFO.read_text(encoding="utf-8"), re.M)
    if not found:
        raise Refused("Flatpak does not say which app this is")
    return found[1]


def staging_folder() -> Path:
    """The current folder under the name that it also has outside this app.

    Flatpak shows the app's cache as /var/tmp too, but hands a second sandbox only real places.
    """
    here = Path.cwd().resolve()
    data = Path.home().resolve() / ".var/app" / app_id()
    if here.is_relative_to("/var/tmp"):
        named = data / "cache/tmp" / here.relative_to("/var/tmp")
        if not named.is_dir() or not named.samefile(here):
            raise Refused("the temporary folder is not this app's")
        here = named
    if not here.is_relative_to(data) or len(here.relative_to(data).parts) < 2:
        raise Refused("start it in a private folder of the app")
    return here


def status(pid: int) -> tuple[int, list[str]]:
    """The parent, and the process's number in each nested sandbox, as this app sees them."""
    text = Path(f"/proc/{pid}/status").read_text(encoding="ascii", errors="replace")
    fields = dict(re.findall(r"^(PPid|NSpid):\s*(.*)$", text, re.M))
    return int(fields["PPid"]), fields["NSpid"].split()


def first_process(pid: int) -> int:
    """The first process of the sandbox that *pid* runs in. Everything in there ends with it."""
    depth = len(status(os.getpid())[1]) + 1
    while pid > 1:
        parent, numbers = status(pid)
        if len(numbers) != depth:
            break
        if numbers[-1] == "1":
            return pid
        pid = parent
    raise Refused("Flatpak does not show this app its second sandbox, so a cancel could not end it")


def seen(control: socket.socket) -> int:
    """Wait for the sandbox and return its process as the system itself names it, never as it says."""
    control.settimeout(START_SECONDS)
    try:
        data, extra, _flags, _address = control.recvmsg(16, socket.CMSG_SPACE(12))
    except OSError:
        data, extra = b"", []
    if data != b"here":
        raise Refused("Flatpak could not start the second sandbox")
    for level, kind, value in extra:
        if level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS:
            return struct.unpack("iII", value[:12])[0]
    return 0


def watch(pidfds: list[int]) -> int:
    """Kill the sandbox, and the program that waits for it, when the launcher is gone.

    Our input is open for as long as the launcher runs.
    """
    for name in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(name, signal.SIG_IGN)
    print("ready", flush=True)
    sys.stdin.buffer.read()
    for pidfd in pidfds:
        with contextlib.suppress(ProcessLookupError):
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
    return 0


def run(command: list[str]) -> int:
    staging = staging_folder()
    shutil.rmtree(staging / ".smoothcast-tmp", ignore_errors=True)
    # A cancel kills this process outright, so nothing it must remove later may exist while the
    # tool runs. The open descriptor keeps the socket reachable after its folder is removed.
    with tempfile.TemporaryDirectory(prefix="sc-egress-", dir="/tmp") as private:
        proxy = link_egress.EgressProxy(Path(private) / "e.sock")
        egress = os.open(proxy.path, os.O_PATH | os.O_NOFOLLOW)
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    ours.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
    app, child, watcher, pidfd, waiting = os.getppid(), None, None, -1, -1
    try:
        child = subprocess.Popen(
            [SPAWN, "--sandbox", "--no-network", "--clear-env", "--expose-pids", "--watch-bus",
             "--env=PATH=/app/bin:/usr/bin", "--env=LANG=C.UTF-8", f"--directory={staging}",
             f"--sandbox-expose-path={staging}", f"--forward-fd={theirs.fileno()}", f"--forward-fd={egress}",
             sys.executable, "-I", "-S", "-c", INSIDE, str(theirs.fileno()), str(egress), str(staging), *command],
            start_new_session=True, stdin=subprocess.DEVNULL, pass_fds=(theirs.fileno(), egress),
            env={**os.environ, "DBUS_SESSION_BUS_ADDRESS": BUS})
        waiting = os.pidfd_open(child.pid)
        theirs.close()
        first = first_process(seen(ours))
        pidfd = os.pidfd_open(first)
        if first_process(first) != first:
            raise Refused("the second sandbox ended")
        watcher = subprocess.Popen([sys.executable, "-I", "-S", str(Path(__file__).resolve()), "--watch", str(pidfd), str(waiting)],
                                   start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, pass_fds=(pidfd, waiting))
        assert watcher.stdin is not None and watcher.stdout is not None
        if watcher.stdout.readline() != b"ready\n":
            raise Refused("the watcher did not start")

        def stop(*_: object) -> None:
            with contextlib.suppress(ProcessLookupError):
                signal.pidfd_send_signal(pidfd, signal.SIGKILL)

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        ours.sendall(b"go")
        while True:
            try:
                return child.wait(0.5)
            except subprocess.TimeoutExpired:
                if os.getppid() != app:  # the app that wanted this is gone
                    return 1
    finally:
        ours.close()
        if watcher is not None and watcher.stdin is not None:
            watcher.stdin.close()  # it ends whatever the tool left running
            watcher.wait(10)
        if child is not None and child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(10)
        for number in (pidfd, waiting):
            if number >= 0:
                os.close(number)
        proxy.close()
        shutil.rmtree(staging / ".smoothcast-tmp", ignore_errors=True)


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "--watch":
        return watch([int(number) for number in argv[1:]])
    if argv == ["--prepare"]:
        return 0  # Flatpak brings everything
    if len(argv) == 2 and argv[0] == "isolation-test":
        command = [sys.executable, "-I", str(TEST), argv[1]]
    elif argv and argv[0] in TOOLS:
        command = argv
    else:
        print("link-sandbox: only for SmoothCast's own yt-dlp and FFprobe", file=sys.stderr)
        return 2
    try:
        return run(command)
    except (Refused, OSError, KeyError, ValueError) as exc:
        print(f"link-sandbox: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
