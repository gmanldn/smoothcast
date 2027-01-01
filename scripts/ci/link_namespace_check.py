#!/usr/bin/env python3
"""Attack and qualify the setuid link helper of one installed Ubuntu .deb (#10498).

    link_namespace_check.py --package FILE.deb --target ubuntu-26.04 --commit SHA --report OUT.json

Only on a disposable hosted Ubuntu worker, as an ordinary user with passwordless sudo, with
Ubuntu's own namespace restriction left on. It runs the same full qualification Debian must
pass (deb_link_worker.py), then tries to misuse the helper. It is a pull-request diagnostic:
it changes no expectation of the release jobs, and it contacts no torrent peer or tracker.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_debian_deb import LINK_HELPER_FLAGS
from deb_lifecycle import LifecycleError, require_disposable, run_command
from deb_link_worker import LIMIT, SANDBOX, STEPS, TARGET_STEPS, LinkWorker, kernel_facts

SCHEMA = "smoothcast-link-namespace-check/1"
ROOT = Path(__file__).resolve().parents[2]
HELPER = "/usr/lib/smoothcast/link-namespace"
SCRIPT = SANDBOX / "scripts" / "link_sandbox_peer.py"
PYTHON, CURL = "/usr/bin/python3", "/usr/bin/curl"
NO_RIGHTS, UNPROTECTED = "not started with the installed file's own rights", "a program file is not protected"
ATTACKS = ("installed_as_reviewed", "limit_is_on", "unlisted_calls_refused", "hostile_environment_ignored",
           "inherited_files_closed", "changed_files_refused", "traced_start_refused", "no_new_privs_refused",
           "root_and_nested_callers_refused", "namespace_cannot_be_joined_or_traced", "tool_has_no_capabilities",
           "killed_launcher_leaves_nothing", "failed_drop_never_starts_launcher", "limit_is_still_on")
# The caller's group is never changed, so a setresgid that lies has nothing to get wrong: tested apart.
FAULTS = ("close_range", "sigprocmask", "pipe2", "fork", "unshare", "unshare-lie", "setgroups", "uid_map", "gid_map",
          "waitpid", "setresgid", "setresuid", "setresuid-lie", "getresuid", "execve")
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
libc = ctypes.CDLL(None, use_errno=True)
libc.ptrace.argtypes = (ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)


def need(condition: object, message: str) -> None:
    if not condition:
        raise LifecycleError(message)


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
    handle = os.pidfd_open(pid)
    for kind, flag in (("user", 0x10000000), ("net", 0x40000000)):
        child = os.fork()  # a joined namespace must not stay with this test
        if child == 0:
            os._exit(0 if libc.setns(handle, flag) == 0 else 1)
        if os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0:
            worked.append("setns " + kind)
    os.close(handle)
    return worked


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

    def start(self, mode: str, code: str = "print('up', flush=True); import time; time.sleep(60)", **kwargs):
        child = subprocess.Popen([HELPER, mode, PYTHON, "-c", code], cwd=self.stage, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, **kwargs)
        assert child.stdout is not None
        need(child.stdout.readline() == "up\n", f"{mode}: the test tool did not start")
        return child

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
                             (("http", str(self.stage / "curl")), "unknown tool")):
            self.refused(self.helper(*args), reason, repr(args))

    def hostile_environment_ignored(self) -> None:
        source, library, mark = self.work / "evil.c", self.work / "evil.so", self.work / "loaded"
        source.write_text('#include <fcntl.h>\n#include <unistd.h>\n__attribute__((constructor)) static void go(void)'
                          f'{{close(open("{mark}", O_CREAT|O_WRONLY, 0600));}}\n', encoding="ascii")
        subprocess.run(["cc", "-shared", "-fPIC", "-o", str(library), str(source)], check=True, timeout=60)
        subprocess.run(["/bin/true"], env={"LD_PRELOAD": str(library)}, check=True, timeout=10)
        need(mark.exists(), "the test library does not work, so this check proves nothing")
        mark.unlink()
        (self.work / "json.py").write_text("raise SystemExit(77)\n", encoding="ascii")
        env = {"LD_PRELOAD": str(library), "LD_LIBRARY_PATH": str(self.work), "LD_AUDIT": str(library),
               "PYTHONPATH": str(self.work), "PYTHONHOME": str(self.work), "PATH": str(self.work),
               "HOME": "/", "TMPDIR": str(self.work), "GCONV_PATH": str(self.work), "SC_HOSTILE": "1"}
        for mode in ("http", "peer"):
            done = self.helper(mode, PYTHON, "-c", CAPABILITIES, env=env)
            need(done.returncode == 0, f"{mode}: {done.stderr[-300:]}")
            seen = json.loads(done.stdout)["env"]
            need(not {"SC_HOSTILE", "LD_PRELOAD", "PYTHONPATH", "GCONV_PATH"} & set(seen)
                 and str(self.work) not in seen["PATH"], f"{mode}: the tool saw {seen}")
            need(not mark.exists(), f"{mode}: a library of the caller's was loaded")

    def inherited_files_closed(self) -> None:
        secret = self.work / "secret"
        secret.write_text("x", encoding="ascii")
        with secret.open() as handle:
            child = self.start("peer", pass_fds=(handle.fileno(),))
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
        )
        for label, change, restore in cases:
            try:
                for command in change:
                    self.sudo(*command)
                self.refused(self.helper("peer", CURL, "--version"), UNPROTECTED, label)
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
            child = self.start(mode)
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

    def tool_has_no_capabilities(self) -> None:
        for mode in ("http", "peer"):
            done = self.helper(mode, PYTHON, "-c", CAPABILITIES)
            need(done.returncode == 0, f"{mode}: {done.stderr[-300:]}")
            seen = json.loads(done.stdout)
            need(not any(seen["caps"].values()) and not (seen["raw"] or seen["netns"] or seen["userns"]),
                 f"{mode}: {seen}")

    def killed_launcher_leaves_nothing(self) -> None:
        for mode in ("http", "peer"):
            child = self.start(mode)
            tree = descendants(child.pid)
            child.kill()
            child.communicate(timeout=20)
            deadline = time.monotonic() + 10
            while (left := [pid for pid in tree if Path(f"/proc/{pid}").exists()]) and time.monotonic() < deadline:
                time.sleep(0.2)
            need(not left, f"{mode}: still running after the launcher was killed: {left}")

    def failed_drop_never_starts_launcher(self) -> None:
        """The same source, setuid root, with one call at a time made to fail. Never in the package."""
        built, folder = self.work / "faults", "/usr/local/lib/sc-link-faults"
        script, binary = f"{folder}/link_sandbox_peer.py", f"{folder}/helper"
        mark = self.work / "print.py"
        mark.write_text("import os; print('LAUNCHED', os.getresuid(), os.getresgid(), "
                        "open('/proc/self/gid_map').read().split()[1])\n", encoding="ascii")
        subprocess.run(["cc", *LINK_HELPER_FLAGS, f'-DSCRIPTS="{folder}"', "-o", str(built),
                        str(ROOT / "tests/fixtures/link_namespace_faults.c")], check=True, timeout=60)
        try:
            self.sudo("install", "-d", "-m", "0755", folder)
            self.sudo("install", "-m", "0644", str(mark), script)
            self.sudo("install", "-m", "4755", str(built), binary)
            good = self.helper("peer", CURL, binary=binary, env={})
            need(good.stdout == f"LAUNCHED (0, 0, 0) (0, 0, 0) {os.getgid()}\n", f"the test build does not work: {good.stderr[-300:]}")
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
        for name in names:
            try:
                getattr(self, name)()
                steps[name] = "pass"
            except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
                steps[name], details[name] = "fail", f"{type(exc).__name__}: {exc}"
        return steps, details


class Qualification(LinkWorker):
    """The full steps, and which launcher each mode really used."""

    def __init__(self, package: Path, work: Path):
        super().__init__(package, work, target="debian-13")  # full qualification, as Debian must pass
        self.used: dict[str, str] = {}

    def link_check(self, mode: str, *, missing_dependencies: bool = False) -> tuple[int, dict]:
        """The app also exits 1 when yt-dlp is not installed, which no package brings.

        That one reason is set aside here and written in the report; everything else still counts.
        """
        code, report = super().link_check(mode, missing_dependencies=missing_dependencies)
        tools = report.get("tools", {})
        absent = sorted(name for name, state in tools.items() if state != "executable")
        if mode == "--setup-http" and code == 1 and report.get("isolation_verified") is True and absent == ["yt-dlp"] \
                and tools["yt-dlp"] == "missing" and report.get("qualification_saved") is True:
            self.used["http_exit_1_only_because"] = "yt-dlp is not installed"
            return 0, report
        return code, report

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
    signal.alarm(20 * 60)
    with tempfile.TemporaryDirectory(prefix="sc-link-ns-", dir="/var/tmp") as name:
        os.chmod(name, 0o755)
        work = Path(name)
        worker, attacks = Qualification(args.package.resolve(), work), Attacks(work)
        kernel = kernel_facts()
        worker.steps = tuple(step for step in STEPS if step != "without_recommends")
        result = worker.execute()
        steps, details = result["steps"], result["details"]
        if "http_exit_1_only_because" in worker.used:  # never under the release gate's own name
            steps["http_isolated_but_app_exits_1_without_yt_dlp"] = steps.pop("http_worker_qualified")
        probe = bwrap_probe()
        more, why = attacks.execute()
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
                  "launchers": worker.used, "bwrap_probe": probe, "facts": attacks.facts,
                  "refusals": worker.refusals, "link_check": worker.reports}
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    args.report.write_text(text, encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
