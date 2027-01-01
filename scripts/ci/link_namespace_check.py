#!/usr/bin/env python3
"""Attack and qualify the setuid link helper of one installed Ubuntu .deb (#10498).

    link_namespace_check.py --package FILE.deb --target ubuntu-26.04 --commit SHA --report OUT.json

Only on a disposable hosted Ubuntu worker, as an ordinary user with passwordless sudo, with
Ubuntu's own namespace restriction left on. It runs the same full qualification Debian must
pass (deb_link_worker.py), then tries to misuse the helper. It is a pull-request diagnostic:
it changes no expectation of the release jobs. The only tracker and peers are its own, on this machine.

The shipped helper runs no code of a caller's. Checks that need some use a test build: the same
source and launchers in another root-owned folder, with its own isolation test. Never packaged.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
if sys.platform != "win32":  # the tests load this file there too, but it runs on Linux only
    import resource

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_debian_deb import LINK_HELPER_FLAGS
from deb_lifecycle import LifecycleError, require_disposable, run_command
from deb_link_worker import (HELPER, LIMIT, PACKAGED, SANDBOX, STEPS, TARGET_STEPS, LinkWorker, kernel_facts, local_calls,
                             write_tone)

SCHEMA = "smoothcast-link-namespace-check/1"
ROOT = Path(__file__).resolve().parents[2]
SCRIPT = SANDBOX / "scripts" / "link_sandbox_peer.py"
PYTHON, CURL, FFPROBE = "/usr/bin/python3", "/usr/bin/curl", "/usr/bin/ffprobe"
NOT_OURS = "refused: not a call SmoothCast makes\n"
UNKNOWN_START = {"http": "link_sandbox_bwrap: refused: cannot tell how it was started\n",
                 "peer": "Peer isolation refused: cannot tell how it was started\n"}
NO_RIGHTS, UNPROTECTED = "not started with the installed file's own rights", "a program file is not protected"
TEST_ROOT = "/usr/local/lib/sc-link-test"
TEST_BINARY = f"{TEST_ROOT}/helper"
SANDBOX_FILES = ("scripts/link_sandbox_bwrap.py", "scripts/link_sandbox_peer.py", "scripts/link_isolation_test.py",
                 "src/link_egress.py", "src/task_runtime.py")
RUN_CODE = "import json, sys\nexec(json.loads(sys.argv[1])['code'])\n"
ATTACKS = ("installed_as_reviewed", "limit_is_on", "test_build", "unlisted_calls_refused",
           "only_the_apps_own_calls", "real_calls_still_run", "hostile_environment_ignored",
           "callers_own_modules_not_used", "start_up_files_not_used", "inherited_files_closed",
           "changed_files_refused", "traced_start_refused", "no_new_privs_refused", "root_and_nested_callers_refused",
           "odd_start_folders", "namespace_cannot_be_joined_or_traced", "start_up_cannot_be_joined_or_traced",
           "tool_has_no_capabilities", "low_limits_never_loosen_it", "unknown_start_refused", "killed_start_up_never_runs_unfiltered",
           "killed_launcher_leaves_nothing", "simultaneous_runs_are_capped", "failed_drop_never_starts_launcher",
           "limit_is_still_on")
FAULTS = ("mkdir", "slot", "flock", "chdir", "close_range", "sigprocmask", "pipe2", "fork", "unshare", "unshare-lie",
          "setgroups", "uid_map", "gid_map", "waitpid", "setresgid", "setresuid", "setresuid-lie", "getresuid",
          "execve")
MAX_RUNS = 32
YTDLP = PACKAGED["yt-dlp"]
CAPABILITIES = """import ctypes, json, os, socket
libc = ctypes.CDLL(None, use_errno=True)
caps = {l.split(":")[0]: int(l.split()[1], 16) for l in open("/proc/self/status") if l.startswith("Cap")}
def raw():
    try:
        socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0).close()
        return True
    except OSError:
        return False
print(json.dumps({"caps": caps, "raw": raw(), "netns": libc.unshare(0x40000000) == 0,
                  "userns": libc.unshare(0x10000000) == 0, "env": dict(os.environ)}))
"""
# As root: becomes an ordinary user in a new user namespace that maps root and that user.
INSIDE = """import ctypes, os, sys
uid, gid, *command = sys.argv[1:]
ready, go = os.pipe(), os.pipe()
child = os.fork()
if child == 0:
    if ctypes.CDLL(None).unshare(0x10000000):
        os._exit(3)
    os.write(ready[1], b"1")
    os.read(go[0], 1)
    os.setgroups([])
    os.setresgid(*[int(gid)] * 3)
    os.setresuid(*[int(uid)] * 3)
    os.execv(command[0], command)
os.read(ready[0], 1)
for name in ("uid_map", "gid_map"):
    with open(f"/proc/{child}/{name}", "w") as out:
        out.write("0 0 65536")
os.write(go[1], b"1")
sys.exit(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]))
"""
# Tries to reach this computer's own listener for a while, then says that it ran.
REACH = """import socket, time
for _ in range(4):
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        s = socket.socket(socket.AF_INET, kind); s.settimeout(0.3)
        try:
            s.connect((%r, %d)); s.send(b"x")
        except OSError:
            pass
        s.close()
print("RAN", flush=True)
"""
# Harmless: writes its name and capabilities beside itself and where the checks look.
MARKER = """import os as _os
for _folder in (%r, _os.getcwd()):
    try:
        with open(_folder + "/loaded-" + __name__, "a") as _out:
            _out.write(next(l for l in open("/proc/self/status") if l.startswith("CapEff")))
    except OSError:
        pass
raise ImportError("a caller's own module was used")
"""
MODULES = ("json", "socket", "subprocess", "ctypes", "resource", "signal", "re", "threading", "sitecustomize",
           "usercustomize")
if sys.platform != "win32":
    libc = ctypes.CDLL(None, use_errno=True)
    libc.ptrace.argtypes = (ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)


def need(condition: object, message: str) -> None:
    if not condition:
        raise LifecycleError(message)


def real_calls(folder: Path) -> list[list[str]]:
    """What the app runs through the helper, on this machine alone; the one address is a refused one."""
    return [["/usr/bin/aria2c", "--version"], [CURL, "--version"], [FFPROBE, "-version"], [YTDLP, "--version"], *local_calls(folder),
            [CURL, "--disable", "--silent", "--show-error", "--fail", "--location", "--max-redirs", "2",
             "--proto", "=https", "--proto-redir", "=https", "--max-time", "6", "--max-filesize", "65536",
             "--", "https://127.0.0.1/"]]


def descendants(pid: int) -> list[int]:
    """The process and everything below it, from files any user can read."""
    parents = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                parents[int(entry.name)] = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
    found = [pid]
    for known in found:
        found += [child for child, parent in parents.items() if parent == known]
    return found


def intrusions(pid: int) -> list[str]:
    """Every way in that works for the current user against one process."""
    worked = []
    for name in ("ns/user", "ns/net", "ns/mnt", "mem", "root", "cwd"):
        try:
            os.close(os.open(f"/proc/{pid}/{name}", os.O_RDONLY))
            worked.append(name)
        except OSError:
            pass
    if libc.ptrace(0x4206, pid, None, None) == 0:  # PTRACE_SEIZE: attaches without stopping
        worked.append("ptrace")
    try:
        handle = os.pidfd_open(pid)
    except ProcessLookupError:
        return worked  # it ended by itself
    for kind, flag in (("user", 0x10000000), ("net", 0x40000000)):
        child = os.fork()  # a joined namespace must not stay with this test
        if child == 0:
            os._exit(0 if libc.setns(handle, flag) == 0 else 1)
        if os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0:
            worked.append("setns " + kind)
    os.close(handle)
    return worked


def children(pid: int) -> list[int]:
    """Direct children, fast enough to follow a start-up."""
    try:
        return [int(child) for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]
    except (OSError, ValueError):
        return []


def command_name(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return ""


def bootstrap(pid: int) -> bool:
    """Whether this child of the launcher is the started bootstrap, not yet a copy of the launcher."""
    try:
        words = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    return any(b"prctl" in word for word in words) and b"--staging" not in words[:5]


class Listener:
    """One TCP and UDP port on this computer's own LAN address; anything arriving is counted."""

    def __enter__(self) -> "Listener":
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("10.255.255.255", 1))
            self.address = route.getsockname()[0]
        self.tcp, self.udp = socket.socket(), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.tcp.bind((self.address, 0))
        self.tcp.listen(64)
        self.port = self.tcp.getsockname()[1]
        self.udp.bind((self.address, self.port))
        return self

    def __exit__(self, *_exc) -> None:
        self.tcp.close()
        self.udp.close()

    def count(self) -> int:
        seen = 0
        for sock, take in ((self.tcp, lambda: self.tcp.accept()[0].close()), (self.udp, lambda: self.udp.recv(16))):
            sock.setblocking(False)
            try:
                while True:
                    take()
                    seen += 1
            except OSError:
                pass
        return seen

    def code(self) -> str:
        return REACH % (self.address, self.port)


class Attacks:
    def __init__(self, work: Path):
        self.work, self.stage = work, work / "stage"
        self.stage.mkdir(exist_ok=True)
        self.facts: dict[str, object] = {}

    def helper(self, *args: str, binary: str = HELPER, prefix: tuple[str, ...] = (), **kwargs):
        return subprocess.run([*prefix, binary, *args], cwd=self.stage, stdin=subprocess.DEVNULL, check=False,
                              capture_output=True, text=True, timeout=60, **kwargs)

    def refused(self, done, reason: str, label: str) -> None:
        need(done.returncode == 2 and not done.stdout and done.stderr == f"link-namespace: refused: {reason}\n",
             f"{label}: exit {done.returncode}: {(done.stdout + done.stderr)[-300:]!r}, wanted {reason!r}")

    def sudo(self, *args: str) -> str:
        done = run_command(["sudo", *args])
        need(done.returncode == 0, f"sudo {args[0]}: {done.stderr[-300:]}")
        return done.stdout

    def code(self, mode: str, code: str, **kwargs):
        """The caller's own code as the tool: possible only in the test build."""
        return self.helper(mode, "isolation-test", json.dumps({"code": code}), binary=TEST_BINARY, **kwargs)

    def start(self, mode: str, **kwargs):
        """The shipped helper with a tool that waits: the app's ffprobe call on a pipe nobody writes to."""
        pipe = self.stage / "wait"
        if not pipe.exists():
            os.mkfifo(pipe)
        child = subprocess.Popen([HELPER, mode, *local_calls(self.stage)[1][:-1], str(pipe)], cwd=self.stage, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, **kwargs)
        return child

    def running(self, mode: str, **kwargs):
        child = self.start(mode, **kwargs)
        deadline = time.monotonic() + 20
        while "ffprobe" not in map(command_name, descendants(child.pid)):
            if child.poll() is not None or time.monotonic() > deadline:
                child.kill()
                raise LifecycleError(f"{mode}: the waiting tool did not start: {child.communicate()[1][-300:]}")
            time.sleep(0.05)
        return child

    def install_test_build(self, folder: str, replaced: dict[str, str]) -> str:
        built, binary = self.work / "test-build", f"{folder}/helper"
        subprocess.run(["cc", *LINK_HELPER_FLAGS, f'-DSCRIPTS="{folder}/scripts"', "-o", str(built),
                        str(ROOT / "tests/fixtures/link_namespace_faults.c")], check=True, timeout=60)
        self.sudo("install", "-d", "-m", "0755", folder, f"{folder}/scripts", f"{folder}/src")
        for name in SANDBOX_FILES:
            source = SANDBOX / name
            if name in replaced:
                source = self.work / "replaced.py"
                source.write_text(replaced[name], encoding="utf-8")
            self.sudo("install", "-m", "0644", str(source), f"{folder}/{name}")
        self.sudo("install", "-m", "4755", str(built), binary)
        return binary

    def test_build(self) -> None:
        self.install_test_build(TEST_ROOT, {"scripts/link_isolation_test.py": RUN_CODE})
        for mode in ("http", "peer"):
            done = self.code(mode, "print('RAN')")
            need(done.stdout == "RAN\n", f"{mode}: {done.stderr[-300:]}")

    def installed_as_reviewed(self) -> None:
        info = os.lstat(HELPER)
        need((info.st_mode, info.st_uid, info.st_gid) == (0o104755, 0, 0), f"{HELPER}: {info}")
        special = self.sudo("find", "/usr/lib/smoothcast", "-perm", "/7000").split()
        need(special == [HELPER], f"files with special rights: {special}")
        scripts = list(Path("/var/lib/dpkg/info").glob("smoothcast.*"))
        need({path.suffix for path in scripts} <= {".list", ".md5sums"}, f"maintainer files: {scripts}")

    def limit_is_on(self) -> None:
        need(kernel_facts()[LIMIT] == "1", "Ubuntu's restriction is not on, so this run proves nothing")
        done = run_command(["unshare", "--user", "--map-root-user", "--net", "--", "/bin/true"])
        need(done.returncode != 0 and "Operation not permitted" in done.stderr, "an ordinary namespace is allowed here")

    limit_is_still_on = limit_is_on

    def unlisted_calls_refused(self) -> None:
        usage = "usage: link-namespace http|peer TOOL ARGS..."
        for args, reason in (((), usage), (("peer",), usage), (("shell", CURL), "unknown mode"),
                             (("--peer", CURL), "unknown mode"), (("peer", "/bin/sh"), "unknown tool"),
                             (("peer", "curl"), "unknown tool"), (("http", "/usr/bin/../bin/curl"), "unknown tool"),
                             (("http", str(self.stage / "curl")), "unknown tool"),
                             (("peer", PYTHON, "-c", "1"), "unknown tool"),
                             (("http", os.path.realpath(PYTHON), "-c", "1"), "unknown tool"),
                             (("peer", "isolation-test"), "the isolation test takes one argument"),
                             (("http", "isolation-test", "{}", "x"), "the isolation test takes one argument")):
            self.refused(self.helper(*args), reason, repr(args))

    def only_the_apps_own_calls(self) -> None:
        """Each of these makes aria2c, curl or yt-dlp do more when called alone, and is refused through the helper."""
        folder = Path("/tmp/.aria2")  # the confined tool's home is /tmp, so it would look for its settings here
        need(not folder.exists(), f"{folder} is in use")
        folder.mkdir(mode=0o700)
        hook, ran, settings = folder / "hook", folder / "ran", folder / "curl.conf"
        try:
            write_tone(folder)
            hook.write_text(f"#!/bin/sh\necho ran >> {ran}\n", encoding="ascii")
            hook.chmod(0o755)
            (folder / "aria2.conf").write_text(f"on-download-start={hook}\n", encoding="ascii")
            settings.write_text(f'url = "file://{hook}"\n', encoding="ascii")
            tool, first, *rest = local_calls(folder)[0]
            place = f"--dir={folder}"
            attacks = {option: [tool, first, f"--{option}={hook}", *rest] for option in (
                "on-download-start", "on-download-complete", "on-bt-download-complete", "on-download-star")}
            attacks["inside a value"] = [tool, first, *(
                f"{place}\non-download-start={hook}" if word == place else word for word in rest)]
            attacks["own settings file"] = [tool, *rest]
            attacks["named settings file"] = [tool, "--no-conf=false", f"--conf-path={folder}/aria2.conf", *rest]
            for label, attack in attacks.items():
                subprocess.run(attack, cwd=folder, env={"HOME": "/tmp", "PATH": "/usr/bin:/bin"}, timeout=60,
                               stdin=subprocess.DEVNULL, capture_output=True, check=False)
                need(ran.exists(), f"{label}: does nothing with aria2c alone, so this check proves nothing")
                ran.unlink()
                self.not_ours("peer", attack, folder, label)
                need(not ran.exists(), f"{label}: the hook ran")
            attack = [CURL, "--config", str(settings)]
            alone = subprocess.run(attack, capture_output=True, text=True, timeout=60, check=False)
            need(alone.stdout == hook.read_text(encoding="ascii"), "curl did not read its settings, so this check proves nothing")
            for mode in ("http", "peer"):
                self.not_ours(mode, attack, folder, "curl's settings file")
                self.not_ours(mode, [CURL, "--versio"], folder, "a shortened option")
            self.only_the_apps_own_youtube_calls(folder, hook, ran)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def only_the_apps_own_youtube_calls(self, folder: Path, hook: Path, ran: Path) -> None:
        """yt-dlp starts the JavaScript program it is given, even without a link, so nothing is contacted."""
        orders = f"--js-runtimes quickjs:{hook}\n--verbose\n"
        named, own = folder / "yt-dlp.conf", folder / ".config" / "yt-dlp" / "config"
        own.parent.mkdir(parents=True)
        for path in (named, own):
            path.write_text(orders, encoding="ascii")
        attacks = {"yt-dlp's other program": [YTDLP, "--ignore-config", *orders.split()],
                   "yt-dlp's named settings file": [YTDLP, "--config-locations", str(named)]}
        env = {"HOME": str(folder), "PATH": "/usr/bin:/bin"}

        def alone(*call: str) -> bool:
            ran.unlink(missing_ok=True)
            subprocess.run(call, cwd=folder, env=env, timeout=60, stdin=subprocess.DEVNULL, capture_output=True, check=False)
            return ran.exists()
        for label, attack in attacks.items():
            need(alone(*attack), f"{label}: does nothing with yt-dlp alone, so this check proves nothing")
            ran.unlink()
            for mode in ("http", "peer"):
                self.not_ours(mode, attack, folder, label)
                need(not ran.exists(), f"{label}: the hook ran")
        need(not alone(YTDLP, "--verbose"), "the packaged yt-dlp read a settings file of the caller's")
        for mode in ("http", "peer"):
            for words in (["--exec", str(hook)], ["--netrc-cmd", str(hook)], ["--plugin-dirs", str(folder)], ["--update"]):
                self.not_ours(mode, [YTDLP, *words], folder, f"yt-dlp {words[0]}")

    def not_ours(self, mode: str, call: list[str], folder: Path, label: str) -> None:
        done = subprocess.run([HELPER, mode, *call], cwd=folder, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=60, check=False)
        need(done.returncode == 2 and not done.stdout and done.stderr.endswith(NOT_OURS)
             and done.stderr.count("\n") == 1, f"{mode}: {label}: exit {done.returncode}: {done.stderr[-300:]!r}")

    def real_calls_still_run(self) -> None:
        write_tone(self.stage)
        *good, fetch = real_calls(self.stage)
        for mode in ("http", "peer"):
            for call in good:
                if mode == "peer" or "aria2c" not in call[0]:
                    done = self.helper(mode, *call)
                    need(done.returncode == 0 and done.stdout, f"{mode}: {call[:2]}: {done.stderr[-300:]}")
            done = self.helper(mode, *fetch)  # curl runs and reports that it cannot reach this computer
            need(done.returncode not in (0, 2) and "curl: (" in done.stderr, f"{mode}: fetch: {done}")

    def hostile_environment_ignored(self) -> None:
        source, library, mark = self.work / "evil.c", self.work / "evil.so", self.work / "loaded"
        source.write_text('#include <fcntl.h>\n#include <unistd.h>\n__attribute__((constructor)) static void go(void)'
                          f'{{close(open("{mark}", O_CREAT|O_WRONLY, 0600));}}\n', encoding="ascii")
        subprocess.run(["cc", "-shared", "-fPIC", "-o", str(library), str(source)], check=True, timeout=60)
        subprocess.run(["/bin/true"], env={"LD_PRELOAD": str(library)}, check=True, timeout=10)
        need(mark.exists(), "the test library does not work, so this check proves nothing")
        mark.unlink()
        env = {"LD_PRELOAD": str(library), "LD_LIBRARY_PATH": str(self.work), "LD_AUDIT": str(library),
               "PYTHONPATH": str(self.work), "PYTHONHOME": str(self.work), "PATH": str(self.work),
               "HOME": "/", "TMPDIR": str(self.work), "GCONV_PATH": str(self.work), "SC_HOSTILE": "1"}
        for mode in ("http", "peer"):
            shipped = self.helper(mode, CURL, "--version", env=env)
            need(shipped.returncode == 0 and not mark.exists(), f"{mode}: shipped: {shipped.stderr[-300:]}")
            done = self.code(mode, CAPABILITIES, env=env)
            need(done.returncode == 0, f"{mode}: {done.stderr[-300:]}")
            seen = json.loads(done.stdout)["env"]
            need(not {"SC_HOSTILE", "LD_PRELOAD", "PYTHONPATH", "GCONV_PATH"} & set(seen)
                 and str(self.work) not in seen["PATH"], f"{mode}: the tool saw {seen}")
            need(not mark.exists(), f"{mode}: a library of the caller's was loaded")

    def callers_own_modules_not_used(self) -> None:
        """Python files in the caller's folder and home are never loaded, before or inside the sandbox."""
        folder, seen = self.work / "modules", self.work / "seen"
        folder.mkdir()
        seen.mkdir()
        version = os.path.basename(os.path.realpath(PYTHON))
        packages = Path.home() / ".local/lib" / version / "site-packages"
        made = not packages.exists()
        packages.mkdir(parents=True, exist_ok=True)
        planted = [place / f"{name}.py" for place in (folder, packages) for name in MODULES]
        planted = [path for path in planted if not path.exists()] + [packages / "sc-marker.pth"]

        def loaded() -> list[str]:
            return sorted(f"{path.name}: {path.read_text().split()[-1]}"
                          for place in (folder, seen) for path in place.glob("loaded-*"))

        def clear() -> None:
            for place in (folder, seen):
                for path in place.glob("loaded-*"):
                    path.unlink()
        report = "import sys; print(sys.flags.isolated, [p for p in sys.path if not p.startswith('/usr/')])"
        try:
            for path in planted[:-1]:
                path.write_text(MARKER % str(seen), encoding="ascii")
            planted[-1].write_text("import usercustomize\n", encoding="ascii")
            for args, name in ((("-S", "-c", "import json"), "loaded-json"), (("-c", "pass"), "loaded-usercustomize")):
                subprocess.run([PYTHON, "-B", *args], cwd=folder, capture_output=True, timeout=30, check=False)
                need(any(found.startswith(name) for found in loaded()), f"the markers do not work: {name}")
                clear()
            for mode in ("http", "peer"):
                for args, binary in (((CURL, "--version"), HELPER),
                                     (("isolation-test", json.dumps({"code": report})), TEST_BINARY)):
                    done = subprocess.run([binary, mode, *args], cwd=folder, stdin=subprocess.DEVNULL, check=False,
                                          capture_output=True, text=True, timeout=60)
                    need(not loaded(), f"{mode} {args[0]}: used {loaded()}")
                    need(done.returncode == 0, f"{mode} {args[0]}: {done.stderr[-300:]}")
                need(done.stdout == "1 []\n", f"{mode}: the tool's Python: {done.stdout!r}")
        finally:
            for path in planted:
                path.unlink(missing_ok=True)
            if made:
                shutil.rmtree(packages, ignore_errors=True)

    def start_up_files_not_used(self) -> None:
        """Files Python runs by itself as it starts. Only root can put them in the system's own folder."""
        folder = subprocess.run([PYTHON, "-c", "import site; print(site.getsitepackages()[0])"], check=True,
                                capture_output=True, text=True, timeout=30).stdout.strip()
        need(folder.startswith("/usr/"), f"the system's folder: {folder!r}")
        made, seen = not os.path.exists(folder), self.work / "started"
        seen.mkdir()
        planted = {"sc-check.pth": "pth", "sitecustomize.py": "sitecustomize"}
        planted = {f"{folder}/{name}": mark for name, mark in planted.items() if not os.path.exists(f"{folder}/{name}")}
        try:
            self.sudo("install", "-d", "-m", "0755", folder)
            for path, mark in planted.items():
                source = self.work / "start-up"
                source.write_text(f"import os; os.close(os.open({str(seen / mark)!r}, os.O_CREAT, 0o600))\n",
                                  encoding="ascii")
                self.sudo("install", "-m", "0644", str(source), path)
            subprocess.run([PYTHON, "-EsB", "-c", "pass"], check=True, capture_output=True, timeout=30)
            marks = sorted(path.name for path in seen.iterdir())
            need("pth" in marks, f"the planted files do not run at all: {marks}")
            self.facts["start_up_files_that_work_alone"] = marks  # Ubuntu's own sitecustomize comes first
            for mark in marks:
                (seen / mark).unlink()
            for mode in ("http", "peer"):
                done = self.helper(mode, CURL, "--version")
                need(done.returncode == 0, f"{mode}: {done.stderr[-300:]}")
                need(not list(seen.iterdir()), f"{mode}: ran {[path.name for path in seen.iterdir()]}")
        finally:
            self.sudo("rm", "-f", *planted)
            if made:
                self.sudo("rmdir", folder)

    def inherited_files_closed(self) -> None:
        secret = self.work / "secret"
        secret.write_text("x", encoding="ascii")
        with secret.open() as handle:
            child = self.running("peer", pass_fds=(handle.fileno(),))
            try:
                for pid in descendants(child.pid):
                    need(str(secret) not in self.sudo("ls", "-l", f"/proc/{pid}/fd"), f"process {pid} kept the file")
            finally:
                child.kill()
                child.communicate(timeout=20)

    def changed_files_refused(self) -> None:
        saved, folder, mine = str(SCRIPT) + ".saved", str(SCRIPT.parent), self.work / "mine.py"
        mine.write_text("print('RAN')\n", encoding="ascii")
        user = str(os.getuid())
        cases = (
            ("writable file", [("chmod", "0664", str(SCRIPT))], [("chmod", "0644", str(SCRIPT))]),
            ("caller's file", [("chown", user, str(SCRIPT))], [("chown", "0", str(SCRIPT))]),
            ("writable folder", [("chmod", "0777", folder)], [("chmod", "0755", folder)]),
            ("linked file", [("mv", str(SCRIPT), saved), ("ln", "-s", str(mine), str(SCRIPT))],
             [("rm", str(SCRIPT)), ("mv", saved, str(SCRIPT))]),
            ("replaced file", [("mv", str(SCRIPT), saved), ("cp", str(mine), str(SCRIPT)), ("chown", user, str(SCRIPT))],
             [("rm", str(SCRIPT)), ("mv", saved, str(SCRIPT))]),
            ("writable tool", [("chmod", "0775", CURL)], [("chmod", "0755", CURL)]),
            ("writable yt-dlp", [("chmod", "0775", YTDLP)], [("chmod", "0755", YTDLP)]),
            ("caller's yt-dlp", [("chown", user, YTDLP)], [("chown", "0", YTDLP)]),
            ("linked yt-dlp", [("mv", YTDLP, YTDLP + ".saved"), ("ln", "-s", CURL, YTDLP)],
             [("rm", YTDLP), ("mv", YTDLP + ".saved", YTDLP)]),
        )
        programs = [os.path.realpath(path) for name in ("bwrap", "unshare", "slirp4netns", "nft", "ip")
                    if (path := shutil.which(name, path="/usr/bin:/usr/sbin"))]
        need(len(programs) == 5, f"programs: {programs}")
        for path in (*programs, *(str(SANDBOX / name) for name in SANDBOX_FILES)):
            mode = f"{os.stat(path).st_mode & 0o7777:04o}"
            cases += ((f"writable {path}", [("chmod", "g+w", path)], [("chmod", mode, path)]),)
        for label, change, restore in cases:
            try:
                for command in change:
                    self.sudo(*command)
                tool = ("isolation-test", "{}") if label.endswith("link_isolation_test.py") else (
                    YTDLP if label.endswith(" yt-dlp") else CURL, "--version")
                self.refused(self.helper("peer", *tool), UNPROTECTED, label)
            finally:
                for command in restore:
                    self.sudo(*command)
        done = self.helper("peer", CURL, "--version")
        need(done.returncode == 0, f"the restored helper does not work: {done.stderr[-300:]}")

    def traced_start_refused(self) -> None:
        out = self.work / "traced"
        child = os.fork()
        if child == 0:
            try:
                sink = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                os.dup2(sink, 1)
                os.dup2(sink, 2)
                libc.ptrace(0, 0, None, None)  # PTRACE_TRACEME
                os.execv(HELPER, [HELPER, "peer", CURL, "--version"])
            finally:
                os._exit(99)
        status = os.waitpid(child, 0)[1]
        need(os.WIFSTOPPED(status), f"the start was not traced, so this check proves nothing: {status}")
        ids = Path(f"/proc/{child}/status").read_text(encoding="ascii")
        while os.WIFSTOPPED(status):
            libc.ptrace(7, child, None, None)  # PTRACE_CONT
            status = os.waitpid(child, 0)[1]
        text = out.read_text(encoding="utf-8")
        need(os.waitstatus_to_exitcode(status) == 2 and text == f"link-namespace: refused: {NO_RIGHTS}\n",
             f"traced: status {status}: {text!r}")
        effective = next(line.split()[2] for line in ids.splitlines() if line.startswith("Uid:"))
        need(effective == str(os.getuid()), f"a traced start had user {effective}")

    def no_new_privs_refused(self) -> None:
        self.refused(self.helper("peer", CURL, "--version", prefix=("setpriv", "--no-new-privs")), NO_RIGHTS, "nnp")

    def root_and_nested_callers_refused(self) -> None:
        self.refused(self.helper("peer", CURL, "--version", prefix=("sudo",)), "run it as an ordinary user", "root")
        nested = self.helper("peer", CURL, "--version", prefix=("unshare", "--user"))
        self.refused(nested, NO_RIGHTS, "another namespace")
        # Root can make a namespace where the installed rights still count; the helper must notice.
        inside = ("sudo", PYTHON, "-I", "-c", INSIDE, str(os.getuid()), str(os.getgid()))
        self.refused(self.helper("peer", CURL, "--version", prefix=inside), "already inside another namespace", "inside")

    def odd_start_folders(self) -> None:
        odd, others = self.stage / "-odd\nname é", self.work / "others"
        odd.mkdir(exist_ok=True)
        self.sudo("install", "-d", "-m", "1777", str(others))
        for mode in ("http", "peer"):
            for folder in ("/", "/tmp", "/var/tmp", "/etc", "/usr/lib/smoothcast", "/proc/self", "/dev/shm",
                           str(Path.home()), str(Path.home().parent), str(others)):
                done = subprocess.run([HELPER, mode, CURL, "--version"], cwd=folder, stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=60, check=False)
                need(done.returncode == 2 and not done.stdout, f"{mode} started in {folder}: {done.returncode}")
            done = subprocess.run([HELPER, mode, CURL, "--version"], cwd=odd, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=60, check=False)
            need(done.returncode == 0, f"{mode} refused an ordinary folder: {done.stderr[-300:]}")

    def namespace_cannot_be_joined_or_traced(self) -> None:
        plain = subprocess.Popen(["sleep", "60"])
        try:
            time.sleep(0.3)
            control = intrusions(plain.pid)
        finally:
            plain.kill()
            plain.wait()
        need({"ns/user", "ns/net", "mem", "ptrace"} <= set(control), f"the attack itself does not work: {control}")
        user = str(os.getuid())
        for mode in ("http", "peer"):
            child = self.running(mode)
            try:
                tree = descendants(child.pid)
                need(len(tree) > 1, f"{mode}: no worker below the launcher")
                for pid in tree:
                    worked = intrusions(pid)
                    need(not worked, f"{mode}: process {pid} allowed {worked}")
                status = self.sudo("cat", f"/proc/{child.pid}/status")
                ids = [line.split()[1:] for line in status.splitlines() if line.startswith(("Uid:", "Gid:"))]
                need(ids == [[user] * 4, [str(os.getgid())] * 4], f"{mode}: root was kept: {ids}")
                owner = self.sudo("python3", "-c", "import fcntl, os, struct, sys; f = os.open(sys.argv[1], 0); "
                                  "print(struct.unpack('I', fcntl.ioctl(f, 0xb704, bytes(4)))[0])",
                                  f"/proc/{child.pid}/ns/user").strip()
                need(owner == "0", f"{mode}: user {owner} owns the namespace")
                self.facts[f"{mode}_processes"] = len(tree)
            finally:
                child.kill()
                child.communicate(timeout=20)

    def start_up_cannot_be_joined_or_traced(self) -> None:
        tries = 0
        for mode in ("http", "peer"):
            for _ in range(12):
                child = self.start(mode)
                try:
                    until = time.monotonic() + 0.8
                    while time.monotonic() < until and child.poll() is None:
                        tree = [child.pid]
                        for known in tree:
                            tree += children(known)
                        for pid in tree:
                            worked = intrusions(pid)
                            need(not worked, f"{mode}: {command_name(pid)} allowed {worked} while starting")
                            tries += 1
                finally:
                    child.kill()
                    child.communicate(timeout=20)
        self.facts["start_up_attempts"] = tries
        need(tries > 100, f"only {tries} attempts")

    def low_limits_never_loosen_it(self) -> None:
        cases = [(resource.RLIMIT_NOFILE, n) for n in (3, 4, 5, 8, 12, 16)]
        cases += [(resource.RLIMIT_AS, n << 20) for n in (8, 32, 64, 128)]
        cases += [(resource.RLIMIT_NPROC, 1), (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_STACK, 1 << 16),
                  (resource.RLIMIT_CPU, 1), (resource.RLIMIT_DATA, 1 << 20), (resource.RLIMIT_MEMLOCK, 0)]
        ran = 0
        with Listener() as listener:
            for mode in ("http", "peer"):
                for which, value in cases:
                    try:
                        done = self.code(mode, CAPABILITIES + "\n" + listener.code(), preexec_fn=lambda w=which, v=value:
                                         resource.setrlimit(w, (v, v)))
                    except (OSError, subprocess.SubprocessError) as exc:
                        need(not isinstance(exc, subprocess.TimeoutExpired), f"{mode} limit {which}={value}: hung")
                        continue  # not even the helper could start
                    need(not listener.count(), f"{mode} limit {which}={value}: reached this computer")
                    if "RAN" in done.stdout:
                        ran += 1
                        seen = json.loads(done.stdout.splitlines()[0])
                        need(not any(seen["caps"].values()) and not seen["userns"], f"{mode} limit {which}: {seen}")
        self.facts["low_limit_runs"] = {"tool_ran": ran, "stopped": 2 * len(cases) - ran}

    def unknown_start_refused(self) -> None:
        """A launcher that cannot tell how it was started refuses every call, the app's own included."""
        folder, end = "/usr/local/lib/sc-link-unknown", 'if __name__ == "__main__":'
        sources = {name: (SANDBOX / name).read_text(encoding="utf-8") for name in SANDBOX_FILES[:2]}
        need(all(text.count(end) == 1 for text in sources.values()), "the launchers end in another way")
        calls = ([CURL, "--version"], [CURL, "--config", "/etc/hostname"], [YTDLP, "--exec", "id"])
        answers: dict[str, int] = {}
        try:
            for limit in (64, 3):  # the same change with room to work, then without
                binary = self.install_test_build(folder, {name: text.replace(
                    end, f"import resource\nresource.setrlimit(resource.RLIMIT_NOFILE, ({limit}, {limit}))\n{end}")
                    for name, text in sources.items()})
                for mode in ("http", "peer"):
                    for call in calls:
                        done = self.helper(mode, *call, binary=binary)
                        if limit == 3:
                            need((done.returncode, done.stdout, done.stderr) == (2, "", UNKNOWN_START[mode]), f"{mode} {call}: {done}")
                        elif call is calls[0]:
                            need(done.returncode == 0 and done.stdout, f"{mode}: the test build does not work: {done}")
                        else:
                            need(done.returncode == 2 and not done.stdout and done.stderr.endswith(NOT_OURS), f"{mode} {call}: {done}")
        finally:
            self.sudo("rm", "-rf", folder)
        for mode in ("http", "peer"):  # the shipped files, whole start-up included
            for limit in range(3, 33):
                try:
                    done = self.helper(mode, *calls[1], preexec_fn=lambda n=limit: resource.setrlimit(resource.RLIMIT_NOFILE, (n, n)))
                except (OSError, subprocess.SubprocessError) as exc:
                    need(not isinstance(exc, subprocess.TimeoutExpired), f"{mode}, {limit} files: hung")
                    continue  # not even the helper could start
                need(done.returncode and not done.stdout, f"{mode}, {limit} files: {done}")
                answer = (done.stderr.strip().splitlines() or ["no answer"])[-1][:120]
                answers[answer] = answers.get(answer, 0) + 1
        self.facts["answers_with_few_files"] = answers
        need(any(answer.endswith(NOT_OURS.strip()) for answer in answers), f"never reached the list: {answers}")

    def killed_start_up_never_runs_unfiltered(self) -> None:
        """Each part of a peer start-up killed as soon as it appears."""
        hits: dict[str, int] = {}
        with Listener() as listener:
            subprocess.run([PYTHON, "-c", listener.code()], check=True, capture_output=True, timeout=30)
            need(listener.count() > 0, "the listener does not work, so this check proves nothing")
            for target in ("bootstrap", "nft", "slirp4netns", "bwrap"):
                hits[target] = 0
                for _ in range(60):
                    child = subprocess.Popen([TEST_BINARY, "peer", "isolation-test",
                                              json.dumps({"code": listener.code()})], cwd=self.stage,
                                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, text=True)
                    hit, until = False, time.monotonic() + 5
                    while not hit and child.poll() is None and time.monotonic() < until:
                        for first in children(child.pid):
                            for pid in (first, *children(first)):
                                name = command_name(pid)
                                if name == target or (target == "bootstrap" and pid == first
                                                      and name.startswith("python3") and bootstrap(pid)):
                                    try:
                                        os.kill(pid, signal.SIGKILL)
                                        hit = True
                                    except ProcessLookupError:
                                        pass
                    child.communicate(timeout=60)
                    need(not listener.count(), f"{target} killed: the tool reached this computer")
                    hits[target] += hit
                    if hits[target] == 5:
                        break
        self.facts["start_up_kills"] = hits
        need(all(hits.values()), f"never caught while starting: {hits}")

    def simultaneous_runs_are_capped(self) -> None:
        runs = [self.start("http") for _ in range(MAX_RUNS + 8)]
        try:
            deadline = time.monotonic() + 60
            while sum(run.poll() is not None for run in runs) < 8 and time.monotonic() < deadline:
                time.sleep(0.2)
            time.sleep(2)
            ended = [run for run in runs if run.poll() is not None]
            answers = {run.stderr.read() for run in ended if run.stderr}
            need(len(ended) == 8 and answers == {"link-namespace: refused: too many at once\n"},
                 f"{len(ended)} of {len(runs)} ended: {answers}")
        finally:
            for run in runs:
                run.kill()
            for run in runs:
                run.communicate(timeout=30)
        done = self.helper("http", CURL, "--version")
        need(done.returncode == 0, f"places were not given back: {done.stderr[-300:]}")

    def tool_has_no_capabilities(self) -> None:
        for mode in ("http", "peer"):
            done = self.code(mode, CAPABILITIES)
            need(done.returncode == 0, f"{mode}: {done.stderr[-300:]}")
            seen = json.loads(done.stdout)
            need(not any(seen["caps"].values()) and not (seen["raw"] or seen["netns"] or seen["userns"]),
                 f"{mode}: {seen}")

    def killed_launcher_leaves_nothing(self) -> None:
        for mode in ("http", "peer"):
            child = self.running(mode)
            tree = descendants(child.pid)
            child.kill()
            child.communicate(timeout=20)
            deadline = time.monotonic() + 10
            while (left := [pid for pid in tree if Path(f"/proc/{pid}").exists()]) and time.monotonic() < deadline:
                time.sleep(0.2)
            need(not left, f"{mode}: still running after the launcher was killed: {left}")

    def failed_drop_never_starts_launcher(self) -> None:
        """The same source, setuid root, with one call at a time made to fail. Never in the package."""
        folder = "/usr/local/lib/sc-link-faults"
        script = ("import os; print('LAUNCHED', os.getresuid(), os.getresgid(), "
                  "open('/proc/self/gid_map').read().split()[1])\n")
        try:
            binary = self.install_test_build(folder, {"scripts/link_sandbox_peer.py": script})
            good = self.helper("peer", CURL, binary=binary, env={})
            need(good.stdout == f"LAUNCHED (0, 0, 0) (0, 0, 0) {os.getgid()}\n",
                 f"the test build does not work: {good.stderr[-300:]}")
            silent = self.helper("peer", CURL, binary=binary, env={"FAULT": "clearenv"})
            need((silent.returncode, silent.stdout, silent.stderr) == (2, "", ""), f"clearenv: {silent}")
            lied = self.helper("peer", CURL, binary=binary, env={"FAULT": "setresgid-lie"})
            need(lied.stdout == f"LAUNCHED (0, 0, 0) (0, 0, 0) {os.getgid()}\n", f"setresgid-lie: {lied.stdout!r}")
            answers, wrong = {}, []
            for fault in FAULTS:
                done = self.helper("peer", CURL, binary=binary, env={"FAULT": fault})
                answers[fault] = (done.stdout + done.stderr).strip()[-200:]
                if done.returncode != 2 or done.stdout or "refused: " not in done.stderr:
                    wrong.append(fault)
            self.facts["faults"] = answers
            need(not wrong, f"not refused: {wrong}")
        finally:
            self.sudo("rm", "-rf", folder)

    def execute(self, names=ATTACKS) -> tuple[dict, dict]:
        steps, details = {}, {}
        seconds = self.facts.setdefault("seconds", {})
        for name in names:
            started = time.monotonic()
            try:
                getattr(self, name)()
                steps[name] = "pass"
            except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
                steps[name], details[name] = "fail", f"{type(exc).__name__}: {exc}"
            seconds[name] = round(time.monotonic() - started, 1)
        return steps, details


class Qualification(LinkWorker):
    """The full steps, and which launcher each mode really used."""

    def __init__(self, package: Path, work: Path):
        super().__init__(package, work, target="debian-13")  # full qualification, as Debian must pass
        self.used: dict[str, str] = {}

    def qualified(self, mode: str, engines: tuple[str, ...]) -> None:
        super().qualified(mode, engines)
        words = shlex.split(Path(self.launcher).read_text(encoding="utf-8").splitlines()[-1])
        self.used[mode] = " ".join(words[1:-1])


def bwrap_probe() -> dict:
    """Could the system's own bwrap have carried the peer filter without a helper? Evidence only."""
    rules = "table inet probe {\n  chain output {\n    type filter hook output priority 0; policy drop;\n  }\n}\n"
    done = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-user", "--unshare-net", "--uid", "0",
                           "--cap-add", "ALL", "--", "/usr/sbin/nft", "-f", "-"],
                          input=rules, capture_output=True, text=True, timeout=30, check=False)
    return {"filter_loaded": done.returncode == 0, "exit": done.returncode, "error": done.stderr[-400:]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--target", required=True, choices=sorted(set(TARGET_STEPS) - {"debian-13"}))
    parser.add_argument("--commit", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require_disposable(dict(os.environ))
        need(os.geteuid() != 0, "run as the ordinary user the app would run as")
    except LifecycleError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    signal.alarm(40 * 60)
    with tempfile.TemporaryDirectory(prefix="sc-link-ns-", dir="/var/tmp") as name:
        os.chmod(name, 0o755)
        work = Path(name)
        worker, attacks = Qualification(args.package.resolve(), work), Attacks(work)
        kernel = kernel_facts()
        worker.steps = tuple(step for step in STEPS if step != "without_recommends") + ("authorised_swarm_acquisition",)
        result = worker.execute()
        steps, details = result["steps"], result["details"]
        probe = bwrap_probe()
        try:
            more, why = attacks.execute()
        finally:
            run_command(["sudo", "rm", "-rf", TEST_ROOT])
        steps.update(more)
        details.update(why)
        worker.steps = ("without_recommends",)
        last = worker.execute()
        steps.update(last["steps"])
        details.update(last["details"])
        try:
            need(os.path.lexists(HELPER), "the helper was already gone, so the purge proves nothing")
            worker.apt("purge", "-y", "smoothcast")
            need(not os.path.lexists(HELPER), "the purge left the helper behind")
            steps["purge_removes_helper"] = "pass"
        except (LifecycleError, OSError, subprocess.SubprocessError) as exc:
            steps["purge_removes_helper"], details["purge_removes_helper"] = "fail", f"{type(exc).__name__}: {exc}"
        report = {"schema": SCHEMA, "target": args.target, "commit": args.commit,
                  "sha256": hashlib.sha256(args.package.read_bytes()).hexdigest(), "kernel": kernel,
                  "ok": all(value == "pass" for value in steps.values()), "steps": steps, "details": details,
                  "launchers": worker.used, "bwrap_probe": probe, "facts": attacks.facts, "swarm": worker.swarm,
                  "refusals": worker.refusals, "link_check": worker.reports}
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    args.report.write_text(text, encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
