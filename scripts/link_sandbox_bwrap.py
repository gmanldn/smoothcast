#!/usr/bin/env python3
"""Reference Linux launcher for isolated YouTube downloads (#588).

Usage (the contract SMOOTHCAST_LINK_SANDBOX expects)::

    link_sandbox_bwrap.py EXECUTABLE ARGV...      # cwd = the job's staging dir

The tool runs inside bubblewrap with NO network namespace access: no loopback
to the host, no LAN, no metadata service, an empty home and /tmp, write access
only to the staging directory, a new PID namespace that dies with this
process, and file-size/CPU limits. Its only way out is HTTP(S) through a
filtering proxy on a private UNIX socket (``link_egress``): public unicast IPs
only, the proxy resolves and pins addresses itself, every connection (so every
redirect) is re-checked, ports 80/443 only. BitTorrent needs peer traffic that
cannot be proxied, so ``aria2c`` is refused here: torrents need a different
launcher. No inbound port is ever opened.
Run ``smoothcast --link-check --tools-only --qualify`` to attack-test it.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_egress  # noqa: E402

PROXY_PORT = 3128
INSIDE = r"""
import os, resource, socket, subprocess, sys, threading
SOCK = "/proc/self/fd/" + sys.argv.pop(1)  # the launcher's proxy; its file is already gone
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
env = dict(os.environ)
for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    env[k] = "http://127.0.0.1:%(port)d"
env["NO_PROXY"] = env["no_proxy"] = ""
def limits():
    # Backstops only: link_acquisition stops a job on free space and on time (MAX_JOB_SECONDS).
    resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 40, 1 << 40))
    resource.setrlimit(resource.RLIMIT_CPU, (43200, 43200))
    os.setsid()
sys.exit(subprocess.call(sys.argv[1:], env=env, preexec_fn=limits))
""" % {"port": PROXY_PORT}


def in_one_user_namespace() -> bool:
    """Started by the Ubuntu packages' helper: "root" here is only the caller's own account.

    Real root, and a container's root with a range of users, are both something else.
    """
    try:
        fields = Path("/proc/self/uid_map").read_text(encoding="ascii").split()
    except (OSError, UnicodeError):
        return False
    return len(fields) == 3 and fields[0] == "0" and fields[1] != "0" and fields[2] == "1"


SHARED_FOLDERS = (Path("/tmp"), Path("/var/tmp"), Path("/dev/shm"))
SYSTEM_FOLDERS = ("/usr", "/bin", "/lib", "/lib64", "/sbin")


def staging_folder(argv: list[str], home: Path) -> tuple[Path, list[str]]:
    """The one folder the tool may write to, and the command without the helper's own option.

    The helper starts the launcher in ``/`` and names the caller's folder, so that nothing
    before the sandbox runs there. Everyone else's folder is the current one.
    """
    helped = os.geteuid() == 0 and in_one_user_namespace()
    if helped:
        if len(argv) < 3 or argv[0] != "--staging":
            raise ValueError("no staging directory")
        named, argv = Path(argv[1]), argv[2:]
        staging = named.resolve(strict=True)
        if staging != named or not staging.is_dir() or staging.stat().st_uid != os.geteuid():
            raise ValueError("a private staging directory is required")
    else:
        staging = Path.cwd().resolve()
    if staging == home or staging in home.parents or staging in SHARED_FOLDERS:
        raise ValueError("a private staging directory is required")
    if any(staging == Path(root) or staging.is_relative_to(root) for root in (*SYSTEM_FOLDERS, "/proc", "/sys")):
        raise ValueError("staging overlaps system runtime")
    return staging, argv


def _venv_tool_mounts(exe: Path, home: Path) -> list[str]:
    """Only restore the bundled yt-dlp interpreter's dependency roots, read-only.

    The entry point's shebang needs pyvenv.cfg as well as site-packages. Do not
    reveal the application tree, arbitrary home directories, or guest paths.
    """
    if sys.prefix == sys.base_prefix:
        return []
    prefix = Path(sys.prefix).resolve()
    interpreter = Path(sys.executable)
    if (not prefix.is_relative_to(home) or prefix == home
            or interpreter.parent.parent.resolve() != prefix
            or exe != interpreter.parent / "yt-dlp"):
        return []
    cfg = prefix / "pyvenv.cfg"
    if cfg.is_symlink() or not cfg.is_file():
        return []
    mounts = [cfg]
    for name in ("purelib", "platlib"):
        directory = Path(sysconfig.get_path(name))
        if (directory.resolve() != directory or not directory.is_relative_to(prefix)
                or directory == prefix or not directory.is_dir()):
            return []
        if directory not in mounts:
            mounts.append(directory)
    return [arg for path in mounts for arg in ("--ro-bind", str(path), str(path))]


def main(argv: list[str]) -> int:
    home = Path.home().resolve()
    if argv:
        try:
            staging, argv = staging_folder(argv, home)
        except (OSError, ValueError, RuntimeError):
            print("link_sandbox_bwrap: start it in a private folder of your own", file=sys.stderr)
            return 2
    if not argv:
        print("usage: link_sandbox_bwrap.py EXECUTABLE ARGV...", file=sys.stderr)
        return 2
    exe = Path(argv[0])
    if exe.name.startswith("aria2"):
        print("link_sandbox_bwrap: BitTorrent peers cannot be proxied; use a torrent-capable launcher",
              file=sys.stderr)
        return 2
    bwrap = shutil.which("bwrap")
    if bwrap is None or not exe.is_absolute():
        print("link_sandbox_bwrap: bubblewrap missing or executable path not absolute", file=sys.stderr)
        return 2
    # Cancel kills this process outright, so nothing it must remove later may exist while the tool
    # runs. The open descriptor keeps the socket reachable after its private folder is removed.
    with tempfile.TemporaryDirectory(prefix="smoothcast-egress-") as run:
        proxy = link_egress.EgressProxy(Path(run) / "e.sock")
        egress = os.open(proxy.path, os.O_PATH | os.O_NOFOLLOW)
    command = [bwrap, "--ro-bind", "/", "/", "--tmpfs", str(home), "--tmpfs", "/tmp", "--tmpfs", "/run",
               "--dev", "/dev", "--proc", "/proc", "--unshare-net", "--unshare-pid", "--unshare-ipc",
               "--die-with-parent", "--new-session", "--bind", str(staging), str(staging), "--chdir", str(staging)]
    if os.geteuid() == 0 and in_one_user_namespace():
        # bwrap lets a root caller's tool keep every capability; here that is the helper's namespace.
        command += ["--unshare-user", "--disable-userns", "--cap-drop", "ALL"]
    for folder in {exe.parent.resolve(), *(Path(a).parent.resolve() for a in argv[1:]
                                           if a.startswith("/") and Path(a).is_file())}:
        if folder != staging and str(folder).startswith(str(home) + os.sep):
            command += ["--ro-bind", str(folder), str(folder)]  # the tool itself lives under $HOME
    command += _venv_tool_mounts(exe, home)
    # A venv Python under the masked home may be invisible inside bwrap.
    # The relay is stdlib-only and can use the resolved system interpreter.
    command += ["--", str(Path(sys.executable).resolve()), "-I", "-S", "-c", INSIDE, str(egress), *argv]
    child = subprocess.Popen(command, start_new_session=True, stdin=subprocess.DEVNULL, pass_fds=(egress,))

    def stop(*_: object) -> None:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            pass

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        return child.wait()
    finally:
        stop()
        proxy.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
