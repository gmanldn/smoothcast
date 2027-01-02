#!/usr/bin/env python3
"""Reference Linux launcher for isolated YouTube downloads (#588).

Usage (the contract SMOOTHCAST_LINK_SANDBOX expects)::

    link_sandbox_bwrap.py EXECUTABLE ARGV...      # cwd = the job's staging dir

The tool runs inside bubblewrap with NO network namespace access: no loopback
to the host, no LAN, no metadata service, only the listed system folders and the
tool itself (read-only), an empty home and /tmp, write access only to the staging directory, a new PID namespace that dies with this
process, and file-size/CPU limits. Its only way out is HTTP(S) through a
filtering proxy on a private UNIX socket (``link_egress``): public unicast IPs
only, the proxy resolves and pins addresses itself, every connection (so every
redirect) is re-checked, ports 80/443 only. BitTorrent needs peer traffic that
cannot be proxied, so ``aria2c`` is refused here: torrents need a different
launcher. No inbound port is ever opened.
Run ``smoothcast --link-check --tools-only --qualify`` to attack-test it.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import signal
import stat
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


class StartUnknown(Exception):
    """As user 0, a launcher that cannot tell how it was started refuses; ``main`` says so."""


def in_one_user_namespace() -> bool:
    """Started by the Ubuntu packages' helper: "root" here is only the caller's own account.

    Real root, and a container's root with a range of users, are both something else.
    """
    try:
        fields = Path("/proc/self/uid_map").read_text(encoding="ascii").split()
    except (OSError, UnicodeError):
        if os.geteuid() == 0:
            raise StartUnknown from None
        return False  # never the helper's: it makes its caller user 0
    return len(fields) == 3 and fields[0] == "0" and fields[1] != "0" and fields[2] == "1"


# Any local user can call the Ubuntu packages' helper, so under it only the app's own calls are
# accepted (#10498): every option by its exact name, at most once, with a value of this form.
# Values count as much as names: aria2c reads a line break in one as the start of a new option.
# The first option listed comes first and the last one last: curl obeys --disable, which keeps its
# configuration file out, only there. tests/test_link_app_calls.py runs the app's calls through this.
ISOLATION_TEST = Path(__file__).with_name("link_isolation_test.py")
VERSION_CALLS = (["/usr/bin/aria2c", "--version"], ["/usr/bin/curl", "--version"], ["/usr/bin/ffprobe", "-version"],
                 ["/usr/lib/smoothcast/yt-dlp", "--version"])
NUMBER, RATE, PLACE = "[0-9]+", "[0-9]+[KM]?", "/.+"
APP_CALLS = {  # tool: ({option: form of its value, "" for none}, form of the one thing it reads)
    "/usr/bin/aria2c": ({
        "--no-conf=": "true", "--enable-rpc=": "false", "--seed-time=": "0", "--enable-dht=": "true|false",
        "--bt-tracker=": "(https?|udp)://.+", "--bt-tracker-connect-timeout=": NUMBER, "--bt-tracker-timeout=": NUMBER,
        "--enable-dht6=": "false", "--bt-enable-lpd=": "false", "--enable-peer-exchange=": "false",
        "--file-allocation=": "none", "--bt-max-peers=": NUMBER, "--max-overall-download-limit=": RATE,
        "--max-overall-upload-limit=": RATE, "--summary-interval=": NUMBER, "--human-readable=": "false",
        "--bt-stop-timeout=": NUMBER, "--dht-file-path=": PLACE, "--dir=": PLACE, "--allow-overwrite=": "false",
        "--auto-file-renaming=": "false", "--bt-metadata-only=": "true", "--bt-save-metadata=": "true",
        "--bt-prioritize-piece=": "head=[0-9]+M,tail=[0-9]+M", "--auto-save-interval=": NUMBER,
        "--select-file=": NUMBER, "--check-integrity=": "true|false", "--": "",
    }, r"magnet:\?xt=urn:btih:[0-9a-f]{40}|/.+\.torrent"),
    "/usr/bin/curl": ({
        "--disable": "", "--write-out": r"\n%\{http_code\} %header\{etag\}", "--header": "If-None-Match: .+",
        "--user-agent": "SmoothCast/.+", "--silent": "", "--show-error": "", "--fail": "", "--location": "",
        "--max-redirs": NUMBER, "--proto": "=https", "--proto-redir": "=https", "--max-time": NUMBER,
        "--max-filesize": NUMBER, "--": "",
    }, "https://.+"),
    "/usr/bin/ffprobe": ({
        "-max_alloc": NUMBER, "-v": "error", "-protocol_whitelist": "file,pipe",
        "-format_whitelist": "mov,matroska,webm,avi,mpegts,mp3,aac,flac,ogg,wav",
        "-show_entries": "stream=codec_type,nb_frames,start_time", "-of": "json",
    }, "(?s:/.+)"),
}
# The app always sends every other one, so a call without it is not the app's.
SOMETIMES = {"--bt-tracker=", "--bt-tracker-connect-timeout=", "--bt-tracker-timeout=", "--bt-metadata-only=",
             "--bt-save-metadata=", "--bt-prioritize-piece=", "--auto-save-interval=", "--select-file=",
             "--check-integrity=", "--write-out", "--header", "--user-agent"}

# yt-dlp can run other programs and load settings, plugins and code, so its calls are fixed word for
# word, in this order (#10703). Only the patterns differ from call to call.
_START = ("--ignore-config", "--no-plugin-dirs", "--no-remote-components", "--no-js-runtimes")
_QUICKJS = [("--js-runtimes", "quickjs:" + path) for path in ("/usr/bin/qjs", "/usr/lib/smoothcast/qjs")]
_LIMIT = ("--limit-rate", re.compile("[0-9]{1,12}"))
_LOOK = ("--skip-download", "--dump-json", "--no-warnings", "--socket-timeout", "8", "--retries", "0",
         "--extractor-retries", "0", "--")
_VIDEO = re.compile(r"https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}")
_PRIVATE = ("--no-cookies", "--no-cookies-from-browser")
YTDLP_CALLS = [(*_START, *js, *call) for js in ((), *_QUICKJS) for call in (
    ("--no-cache-dir", *_PRIVATE, "--flat-playlist", *_LOOK, re.compile(r"ytsearch[0-9]{1,4}:.+")),
    ("--no-cache-dir", *_PRIVATE, "--no-playlist", *_LOOK, _VIDEO),
    *((*limit, "--no-cache-dir", "--no-playlist", *_PRIVATE, "--match-filter", "!is_live",
       "--max-filesize", re.compile("[0-9]{1,15}"), "--socket-timeout", "20", "--retries", "2", "--format",
       format_choice,
       "--restrict-filenames", "--output", "%(title).100B.%(ext)s", "--newline", "--progress", "--progress-template",
       "download:SC_PROGRESS %(progress.downloaded_bytes)s %(progress.total_bytes)s", "--", _VIDEO)
      for format_choice in (
          "bestvideo[height<=1080][vcodec^=avc1]+bestaudio[ext=m4a]/"
          "best[height<=1080][ext=mp4]/best[height<=1080]/bestvideo[height<=1080]+bestaudio",
          "best[height<=1080][ext=mp4]/best[height<=1080]",
      ) for limit in ((), _LIMIT)))]


def _ytdlp_call(words: list[str]) -> bool:
    return any(len(words) == len(call) and all(
        word == wanted if isinstance(wanted, str) else wanted.fullmatch(word)
        for word, wanted in zip(words, call)) for call in YTDLP_CALLS)


def app_call(argv: list[str]) -> bool:
    """Whether the app itself makes this call, its isolation test included."""
    if argv in VERSION_CALLS or (argv[:3] == [sys.executable, "-I", str(ISOLATION_TEST)] and len(argv) == 4):
        return True
    if argv[0] == "/usr/lib/smoothcast/yt-dlp":
        return _ytdlp_call(argv[1:])
    options, target = APP_CALLS.get(argv[0], ({}, ""))
    if len(argv) < 3 or not re.fullmatch(target, argv[-1]):
        return False
    given, words = [], iter(argv[1:-1])
    for word in words:
        name, equals, value = word.partition("=")
        form = options.get(name + equals)
        if form and not equals:
            value = next(words, "")
        if form is None or not re.fullmatch(form, value):
            return False
        given.append(name + equals)
    listed = list(options)
    return ([given[0], given[-1]] == [listed[0], listed[-1]] and len(set(given)) == len(given)
            and set(listed) - set(given) <= SOMETIMES)


def foreign_call(argv: list[str]) -> bool:
    """Started by the helper with something the app never asks for. Everyone else may run any tool."""
    return os.geteuid() == 0 and in_one_user_namespace() and not app_call(argv)


# A source install may bring its own pinned programs where the system has none (#9905). The start file
# that setup writes names each one with its SHA-256. Packages never do, and under the helper the word
# is an unknown call like any other.
OWN_WORD = re.compile(r"(aria2c|bwrap|slirp4netns)=([0-9a-f]{64})=(/.+)")
MAX_OWN = 16 * 1024 * 1024


def own_programs(argv: list[str]) -> tuple[dict[str, tuple[str, bytes]], list[str]]:
    """{name: (path, content)} of the named programs, each checked now, and the command without them."""
    found: dict[str, tuple[str, bytes]] = {}
    while argv[:1] == ["--own"]:
        named = OWN_WORD.fullmatch(argv[1]) if len(argv) > 1 else None
        if named is None or named[1] in found:
            raise ValueError("unknown program")
        with os.fdopen(os.open(named[3], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise ValueError("unprotected program")
            content = handle.read(MAX_OWN + 1)
        if len(content) > MAX_OWN or hashlib.sha256(content).hexdigest() != named[2]:
            raise ValueError("changed program")
        found[named[1]], argv = (named[3], content), argv[2:]
    return found, argv


def keep_apart(own: dict[str, tuple[str, bytes]], staging: Path) -> None:
    """The tool may write to the staging folder, so none of our programs may lie in it."""
    if any(Path(path).resolve().is_relative_to(staging) for path, _content in own.values()):
        raise ValueError("the tool could change a program")


SHARED_FOLDERS = (Path("/tmp"), Path("/var/tmp"), Path("/dev/shm"))
SYSTEM_FOLDERS = ("/usr", "/bin", "/lib", "/lib64", "/sbin")
# Library names, certificates, name lookup and the time zone. The last four are where
# other Linux families keep the certificates; folders with private keys are not among them.
ETC = ("/etc/ld.so.cache", "/etc/ssl/certs", "/etc/nsswitch.conf", "/etc/localtime", "/etc/ssl/cert.pem",
       "/etc/pki/tls/certs", "/etc/pki/ca-trust/extracted", "/etc/ca-certificates/extracted")
ALTERNATIVES = Path("/etc/alternatives")


class NotVisible(Exception):
    """Something the sandbox needs is in a folder it may not show."""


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
    """Only show the bundled yt-dlp interpreter's dependency roots, read-only.

    The entry point's shebang needs pyvenv.cfg as well as site-packages. Do not
    reveal the application tree, arbitrary home directories, or guest paths.
    """
    if sys.prefix == sys.base_prefix:
        return []
    prefix = Path(sys.prefix).resolve()
    interpreter = Path(sys.executable)
    if (home.is_relative_to(prefix) or in_system(prefix)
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
    return read_only(*mounts)


def in_system(path: Path) -> bool:
    return any(path.is_relative_to(root) for root in SYSTEM_FOLDERS)


def read_only(*paths) -> list[str]:
    return [arg for path in paths for arg in ("--ro-bind", str(path), str(path))]


def system_mounts(paths=(*SYSTEM_FOLDERS, *ETC)) -> list[str]:
    """What either launcher shows of this system; both add only their tool and the staging folder."""
    return read_only(*(path for path in paths if Path(path).exists()))


def library_links(folder: Path = ALTERNATIVES, runtime=SYSTEM_FOLDERS) -> list[str]:
    """Recreate Debian's links for shared libraries, not the host's folder of them.

    ffprobe finds libblas through /etc/alternatives. Each link leads into a runtime
    folder the worker can read already, so it gains no file, only the name.
    """
    links = []
    for entry in sorted(folder.iterdir()) if folder.is_dir() else ():
        if ".so" not in entry.name or not entry.is_symlink():
            continue
        target = Path(os.path.realpath(entry))
        if target.is_file() and any(target.is_relative_to(root) for root in runtime):
            links += ["--symlink", str(target), str(folder / entry.name)]
    return links


def base_interpreter() -> Path:
    """The real Python, also when a virtual environment holds a copy of its program instead of a link."""
    found = Path(sys.executable).resolve()
    if sys.prefix != sys.base_prefix and found.is_relative_to(Path(sys.prefix).resolve()):
        found = (Path(sys.base_prefix) / "bin" / f"python{sys.version_info[0]}.{sys.version_info[1]}").resolve()
    return found


def interpreter_mounts(interpreter: Path, home: Path) -> list[str]:
    """The programs and libraries of a Python outside the system folders, and nothing beside them."""
    if in_system(interpreter):
        return []
    named = Path(sys.base_prefix)
    base = named.resolve()
    if (interpreter.parent != base / "bin" or not interpreter.is_file()
            or base.is_relative_to(home) or home.is_relative_to(base)):
        raise NotVisible("it needs a Python outside your home folder, such as the system's")
    return read_only(*(prefix / name for prefix in dict.fromkeys((base, named))
                       for name in ("bin", "lib", "lib64") if (prefix / name).is_dir()))


def tool_mounts(argv: list[str], home: Path, staging: Path) -> list[str]:
    """The tool, and each file it is given by name, where the system folders do not hold them."""
    exe, mounts = Path(argv[0]), []
    venv = _venv_tool_mounts(exe, home)
    folder = exe.parent.resolve()
    if folder != staging and (venv or (folder != home and folder.is_relative_to(home))):
        mounts += read_only(folder)
    shown = [staging, *(Path(path) for path in mounts[1::3])]
    for given in (exe, *(Path(word) for word in argv[1:] if word.startswith("/"))):
        if not given.is_file():
            continue
        for path in dict.fromkeys((given, given.resolve())):
            if not (in_system(path) or any(path.is_relative_to(root) for root in (*shown, "/proc", "/dev"))):
                mounts += read_only(path)
                shown.append(path)
    return [*mounts, *venv]


def sandbox_command(bwrap: str, argv: list[str], home: Path, staging: Path, egress: int, helped: bool) -> list[str]:
    """Everything starts from an empty root: a folder that is not named here does not exist inside."""
    interpreter = base_interpreter()  # the relay needs only its standard library
    if Path(argv[0]) == Path(sys.executable):
        argv = [str(interpreter), *argv[1:]]  # the probe does too
    command = [bwrap, *system_mounts(), *library_links(), "--tmpfs", str(home), "--tmpfs", "/tmp", "--tmpfs", "/run",
               "--dev", "/dev", "--proc", "/proc", "--unshare-net", "--unshare-pid", "--unshare-ipc",
               "--die-with-parent", "--new-session"]
    if helped:
        # bwrap lets a root caller's tool keep every capability; here that is the helper's namespace.
        command += ["--unshare-user", "--disable-userns", "--cap-drop", "ALL"]
    command += [*interpreter_mounts(interpreter, home), *tool_mounts(argv, home, staging),
                "--bind", str(staging), str(staging), "--remount-ro", "/", "--chdir", str(staging)]
    return [*command, "--", str(interpreter), "-I", "-S", "-c", INSIDE, str(egress), *argv]


def main(argv: list[str]) -> int:
    try:
        return launch(argv)
    except StartUnknown:
        print("link_sandbox_bwrap: refused: cannot tell how it was started", file=sys.stderr)
        return 2


def launch(argv: list[str]) -> int:
    helped = os.geteuid() == 0 and in_one_user_namespace()  # asked first: nothing may start without an answer
    home = Path.home().resolve()
    own: dict[str, tuple[str, bytes]] = {}
    if argv and not helped:
        try:
            own, argv = own_programs(argv)
        except (OSError, ValueError):
            print("link_sandbox_bwrap: refused: a program of its own is missing or changed", file=sys.stderr)
            return 2
    if argv:
        try:
            staging, argv = staging_folder(argv, home)
            keep_apart(own, staging)
        except (OSError, ValueError, RuntimeError):
            print("link_sandbox_bwrap: start it in a private folder of your own", file=sys.stderr)
            return 2
    if not argv:
        print("usage: link_sandbox_bwrap.py EXECUTABLE ARGV...", file=sys.stderr)
        return 2
    if foreign_call(argv):
        print("link_sandbox_bwrap: refused: not a call SmoothCast makes", file=sys.stderr)
        return 2
    exe = Path(argv[0])
    if exe.name.startswith("aria2"):
        print("link_sandbox_bwrap: BitTorrent peers cannot be proxied; use a torrent-capable launcher",
              file=sys.stderr)
        return 2
    bwrap = own["bwrap"][0] if "bwrap" in own else shutil.which("bwrap")
    if bwrap is None or not exe.is_absolute():
        print("link_sandbox_bwrap: bubblewrap missing or executable path not absolute", file=sys.stderr)
        return 2
    # Cancel kills this process outright, so nothing it must remove later may exist while the tool
    # runs. The open descriptor keeps the socket reachable after its private folder is removed.
    with tempfile.TemporaryDirectory(prefix="smoothcast-egress-") as run:
        proxy = link_egress.EgressProxy(Path(run) / "e.sock")
        egress = os.open(proxy.path, os.O_PATH | os.O_NOFOLLOW)
    try:
        command = sandbox_command(bwrap, argv, home, staging, egress, helped)
    except NotVisible as exc:
        proxy.close()
        print(f"link_sandbox_bwrap: {exc}", file=sys.stderr)
        return 2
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
