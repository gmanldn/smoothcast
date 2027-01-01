"""The Ubuntu packages' setuid helper: what it refuses, and that no half-done drop runs on (#10498).

Nothing here is installed, setuid or run as root. The hosted job does that with the
installed package (scripts/ci/link_namespace_check.py); these tests are not proof for Ubuntu.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys

import pytest

from scripts.ci.build_debian_deb import LINK_HELPER, LINK_HELPER_FLAGS, compile_link_helper

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/usr/bin/cc").exists() or not hasattr(os, "geteuid")
    or os.geteuid() == 0 or not Path("/usr/bin/python3").exists() or not Path("/usr/bin/curl").exists(),
    reason="needs Linux, a C compiler, curl and an ordinary account")
FAULTS = Path(__file__).with_name("fixtures") / "link_namespace_faults.c"
TOOL = "/usr/bin/curl"
MODULES = ("../src/link_egress.py", "../src/task_runtime.py")
REPORT = """import json, os, sys
print(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ), "fds": sorted(map(int, os.listdir("/proc/self/fd"))),
 "map": open("/proc/self/uid_map").read().split(), "ids": [*os.getresuid(), *os.getresgid()], "cwd": os.getcwd(),
 "site": "site" in sys.modules}))
"""


@pytest.fixture(scope="module")
def shipped(tmp_path_factory):
    binary = tmp_path_factory.mktemp("helper") / "link-namespace"
    compile_link_helper(binary)
    return binary


@pytest.fixture
def staged(tmp_path):
    """The same source believing it is installed, with this folder's launchers."""
    scripts = tmp_path / "sandbox" / "scripts"
    scripts.mkdir(parents=True)
    for folder in (tmp_path, scripts.parent, scripts):
        folder.chmod(0o755)
    (scripts.parent / "src").mkdir(mode=0o755)
    (scripts.parent / "src").chmod(0o755)
    for name in ("link_sandbox_peer.py", "link_sandbox_bwrap.py", "link_isolation_test.py", *MODULES):
        (scripts / name).write_text(REPORT, encoding="ascii")
        (scripts / name).chmod(0o644)
    binary = tmp_path / "staged"
    subprocess.run(["/usr/bin/cc", *LINK_HELPER_FLAGS, "-DUNPRIVILEGED", f'-DTEST_ROOT="{tmp_path}"',
                    f'-DSCRIPTS="{scripts}"', f'-DSLOTS="{tmp_path}/runs"', "-o", str(binary), str(FAULTS)], check=True, timeout=60)
    return binary, scripts


def run(binary, *args, env=None, **kwargs):
    return subprocess.run([str(binary), *args], env=env or {}, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=30, check=False, **kwargs)


def refusal(done):
    """The reason given by a clean refusal; anything else comes back whole, so the test shows it."""
    prefix = "link-namespace: refused: "
    clean = done.returncode == 2 and not done.stdout and done.stderr.startswith(prefix)
    return done.stderr[len(prefix):-1] if clean and done.stderr.endswith("\n") else done


def namespaces_work():
    unshare = shutil.which("unshare")
    return bool(unshare) and subprocess.run([unshare, "--user", "--map-root-user", "true"],
                                            capture_output=True, timeout=10, check=False).returncode == 0


@pytest.mark.parametrize("args,reason", [
    ((), "usage: link-namespace http|peer TOOL ARGS..."),
    (("peer",), "usage: link-namespace http|peer TOOL ARGS..."),
    (("shell", TOOL), "unknown mode"), (("peer ", TOOL), "unknown mode"), (("--help", TOOL), "unknown mode"),
    (("", TOOL), "unknown mode"),
    (("peer", "/bin/sh"), "unknown tool"), (("peer", "curl"), "unknown tool"), (("peer", ""), "unknown tool"),
    (("http", "/usr/bin/../bin/curl"), "unknown tool"), (("http", "/usr/bin/python"), "unknown tool"),
    (("http", "/tmp/usr/bin/curl"), "unknown tool"), (("http", "/usr/bin/python3"), "unknown tool"),
    (("peer", str(Path("/usr/bin/python3").resolve())), "unknown tool"),
    (("peer", "isolation-test"), "the isolation test takes one argument"),
    (("peer", "isolation-test", "{}", "-c"), "the isolation test takes one argument"),
])
def test_only_the_two_modes_and_listed_tools_are_accepted(shipped, args, reason):
    assert refusal(run(shipped, *args)) == reason


def test_without_its_installed_rights_it_does_nothing(shipped):
    """The same state a traced start or no_new_privs leaves it in."""
    for mode in ("http", "peer"):
        assert refusal(run(shipped, mode, TOOL, "--version")) == "not started with the installed file's own rights"


@pytest.mark.skipif(not namespaces_work(), reason="this Linux system allows no user namespace")
@pytest.mark.parametrize("closing", ["", "<&-", ">&-", "2>&-"])
def test_a_closed_standard_stream_is_refused(staged, closing):
    """With all three open the same call starts the launcher, so only the closed one can stop it."""
    done = subprocess.run(["sh", "-c", f'"$0" peer {TOOL} {closing}', str(staged[0])], timeout=10, check=False,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert done.returncode == (2 if closing else 0)


@pytest.mark.skipif(not namespaces_work(), reason="this Linux system allows no user namespace")
def test_root_and_callers_in_another_namespace_are_refused(staged):
    binary, _ = staged
    for options, reason in ((["--map-root-user"], "run it as an ordinary user"),
                            ([f"--map-user={os.getuid()}"], "already inside another namespace")):
        done = subprocess.run(["unshare", "--user", *options, str(binary), "peer", TOOL],
                              capture_output=True, text=True, timeout=30, check=False)
        assert refusal(done) == reason


@pytest.mark.skipif(not namespaces_work(), reason="this Linux system allows no user namespace")
def test_the_launcher_gets_one_mapped_user_and_nothing_from_the_caller(staged, tmp_path):
    binary, scripts = staged
    secret = os.open(tmp_path, os.O_RDONLY)
    hostile = {name: str(tmp_path) for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PATH", "HOME",
                                                "TMPDIR", "BASH_ENV", "IFS", "GCONV_PATH", "LD_LIBRARY_PATH")}
    try:
        done = run(binary, "peer", TOOL, "--a b", "; true", env=hostile, pass_fds=(secret,),
                   preexec_fn=lambda: (signal.signal(signal.SIGCHLD, signal.SIG_IGN),
                                       signal.pthread_sigmask(signal.SIG_BLOCK, range(1, 32))))
    finally:
        os.close(secret)
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["argv"] == ["--staging", os.getcwd(), TOOL, "--a b", "; true"] and report["cwd"] == "/"
    assert report["site"] is False  # the module that runs .pth, sitecustomize and usercustomize files
    import pwd
    assert report["env"] == {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "HOME": pwd.getpwuid(os.getuid()).pw_dir}
    assert report["map"] == ["0", str(os.getuid()), "1"] and report["ids"] == [0] * 6
    # One holds this run's place in the count, and the last one reads that folder.
    assert len(report["fds"]) == 5 and report["fds"][:3] == [0, 1, 2]


@pytest.mark.skipif(not namespaces_work(), reason="this Linux system allows no user namespace")
def test_the_isolation_test_is_one_fixed_file_with_one_piece_of_data(staged):
    done = run(staged[0], "http", "isolation-test", '{"test": "peer"}')
    assert done.returncode == 0, done.stderr
    python = str(Path("/usr/bin/python3").resolve())
    assert json.loads(done.stdout)["argv"] == ["--staging", os.getcwd(), python, "-I",
                                               str(staged[1] / "link_isolation_test.py"), '{"test": "peer"}']


@pytest.mark.skipif(not namespaces_work(), reason="this Linux system allows no user namespace")
def test_one_user_can_hold_only_so_many_runs(staged, tmp_path):
    import fcntl
    runs = tmp_path / "runs"
    assert run(staged[0], "peer", TOOL).returncode == 0
    held = [open(runs / f"{os.getuid()}.{n}", "a", encoding="ascii") for n in range(32)]
    try:
        for handle in held:
            fcntl.flock(handle, fcntl.LOCK_EX)
        assert refusal(run(staged[0], "peer", TOOL)) == "too many at once"
        held[7].close()
        assert run(staged[0], "peer", TOOL).returncode == 0
    finally:
        for handle in held:
            handle.close()


@pytest.mark.parametrize("change", ["open folder", "linked folder", "linked place", "no folder", "no files left"])
def test_runs_that_cannot_be_counted_are_refused(staged, tmp_path, change):
    runs, limits = tmp_path / "runs", {}
    if change == "open folder":
        runs.mkdir()
        runs.chmod(0o755)
    elif change == "linked folder":
        (tmp_path / "other").mkdir(mode=0o700)
        runs.symlink_to(tmp_path / "other")
    elif change == "linked place":
        runs.mkdir(mode=0o700)
        (runs / f"{os.getuid()}.0").symlink_to(tmp_path / "elsewhere")
    elif change == "no folder":
        runs.write_text("", encoding="ascii")
    else:
        import resource
        limits = {"preexec_fn": lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (4, 4))}
    done = run(staged[0], "peer", TOOL, **limits)
    assert refusal(done) == "cannot count the runs" if not limits else done.returncode and not done.stdout
    assert not (tmp_path / "elsewhere").exists()


@pytest.mark.skipif(not namespaces_work(), reason="this Linux system allows no user namespace")
def test_a_starting_folder_that_is_gone_is_refused(staged, tmp_path):
    gone = tmp_path / "gone"
    gone.mkdir()
    done = subprocess.run(["sh", "-c", f'rmdir "$PWD"; exec "$0" peer {TOOL}', str(staged[0])], cwd=gone, env={},
                          capture_output=True, text=True, timeout=10, check=False)
    assert refusal(done) == "no starting folder"


@pytest.mark.skipif(not namespaces_work(), reason="this Linux system allows no user namespace")
@pytest.mark.parametrize("fault,reason", [
    ("mkdir", "cannot count the runs"), ("slot", "cannot count the runs"), ("flock", "cannot count the runs"),
    ("chdir", "cannot leave the starting folder"), ("close_range", "cannot close inherited files"), ("sigprocmask", "cannot reset signals"),
    ("pipe2", "cannot prepare the namespace"), ("fork", "cannot prepare the namespace"),
    ("unshare", "cannot create the namespace"), ("setgroups", "cannot map the user"),
    ("uid_map", "cannot map the user"), ("gid_map", "cannot map the user"), ("waitpid", "cannot map the user"),
    ("setresgid", "cannot give up root"), ("setresuid", "cannot give up root"),
    ("getresuid", "root was not given up"), ("execve", "cannot start the launcher"),
])
def test_a_failed_step_never_reaches_the_launcher(staged, fault, reason):
    assert refusal(run(staged[0], "peer", TOOL, env={"FAULT": fault})) == reason


@pytest.mark.skipif(not namespaces_work(), reason="this Linux system allows no user namespace")
def test_a_namespace_that_was_not_really_made_is_noticed(staged):
    done = run(staged[0], "peer", TOOL, env={"FAULT": "unshare-lie"})
    assert done.returncode == 2 and not done.stdout


@pytest.mark.parametrize("change", ["file writable", "file linked", "folder writable", "folder linked",
                                    "file missing", "other owner", "link_sandbox_bwrap.py",
                                    "link_isolation_test.py", *MODULES])
def test_replaced_linked_or_writable_program_files_are_refused(staged, tmp_path, change):
    binary, scripts = staged
    script, env = scripts / "link_sandbox_peer.py", {}
    args = ("isolation-test", "{}") if "isolation" in change else (TOOL,)
    if change.endswith(".py"):
        (scripts / change).chmod(0o664)
    elif change == "file writable":
        script.chmod(0o664)
    elif change == "file linked":
        script.rename(tmp_path / "other.py")
        script.symlink_to(tmp_path / "other.py")
    elif change == "folder writable":
        scripts.chmod(0o777)
    elif change == "folder linked":
        scripts.rename(tmp_path / "other")
        scripts.symlink_to(tmp_path / "other")
    elif change == "file missing":
        script.unlink()
    else:
        env["STRANGER"] = str(script)  # this account's, not root's
    assert refusal(run(binary, "peer", *args, env=env)) == "a program file is not protected"


def test_the_source_has_no_shell_and_gives_up_root_before_reading_accounts():
    text = LINK_HELPER.read_text(encoding="utf-8")
    assert text.count("#ifndef") == 2  # a test build may move the launchers and the count, nothing else
    assert not [name for name in ("system(", "popen(", "execvp", "execlp", "getenv(") if name in text]
    body = text[text.index("int main("):]
    assert body.index("clearenv()") < body.index("close_range(") < body.index("take_place(uid)") < body.index("enter(uid, gid)") < body.index('chdir("/")') < body.index("getpwuid(") < body.index("execve(")
    assert text.index("unshare(CLONE_NEWUSER)") < text.index("setresuid(0, 0, 0)")


def test_an_environment_that_cannot_be_cleared_stops_it_at_once(staged):
    done = run(staged[0], "peer", TOOL, env={"FAULT": "clearenv"})
    assert (done.returncode, done.stdout, done.stderr) == (2, "", "")
