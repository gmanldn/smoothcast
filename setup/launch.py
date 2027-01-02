"""Portable SmoothCast launcher using the environment created by setup/bootstrap.py.

This module never installs anything or mutates dependency state. It is safe as
the target of native desktop shortcuts and can diagnose incomplete installs.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import bootstrap
import daemon_default
import managed_startup
import native_runtime

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / ".venv"
# Packaging entries (desktop entry, SmoothCast.bat, macOS app) pass this once the launcher
# lists it (setup/web_first.py); the daemon launch drops it, the GTK path ignores it.
WEB_ENTRY_FLAG = "--web"
RUNTIME_CHECK = bootstrap.CAST_DEPENDENCIES_CHECK


def runtime_python() -> Path | None:
    candidates = (
        VENV / "bin" / "python",
        VENV / "Scripts" / "python.exe",
        VENV / "bin" / "python.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def python_path() -> Path:
    managed = managed_target()
    if managed is not None:
        return managed[0]
    candidate = runtime_python()
    if candidate is None:
        raise FileNotFoundError(
            f"SmoothCast is not installed under {VENV}. Run the setup script first."
        )
    return candidate


def runtime_ready() -> bool:
    """True when the selected runtime can start without setup."""
    if managed_target() is not None:
        return True  # the activated generation already passed its health probe
    runtime = runtime_python()
    if runtime is None:
        return False
    try:
        # MSYS2 DLLs and Homebrew typelibs must be available to the probe,
        # not only to the final GUI process. An invalid manifest fails closed.
        env = runtime_environment()
        for check in (RUNTIME_CHECK, bootstrap.PROJECT_DEPENDENCIES_CHECK):
            result = subprocess.run(
                [str(runtime), "-c", check], env=env,
                capture_output=True, text=True, timeout=20,
            )
            if result.returncode != 0:
                return False
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False
    return all(shutil.which(tool, path=env.get("PATH"))
               for tool in ("ffmpeg", "ffprobe", "ffplay"))


def _runtime_environment_for(target: str, initial: dict[str, str]) -> dict[str, str]:
    """Construct a launch environment from the *installed* native runtime prefix."""
    env = dict(initial)
    record = native_runtime.load(VENV, target=target)
    if record is not None:
        native_python = Path(str(record["native_python"]))
        if not native_python.is_file():
            raise RuntimeError(
                f"Selected native Python moved or is missing: {native_python}. "
                "Rerun the platform setup script; another runtime will not be substituted."
            )
    if target == "windows":
        root = (Path(str(record["prefix"])) if record else
                Path(initial.get("MSYS2_ROOT") or
                     initial.get("SystemDrive", "C:") + "\\msys64"))
        ucrt = root / "ucrt64"
        if record and not (ucrt / "bin" / "python.exe").is_file():
            raise RuntimeError(
                f"Selected MSYS2 runtime moved: {root}. Rerun Windows setup."
            )
        env["MSYS2_ROOT"] = str(root)
        env["MSYSTEM"] = "UCRT64"
        env["PATH"] = os.pathsep.join(
            (str(ucrt / "bin"), str(root / "usr" / "bin"), env.get("PATH", "")),
        )
        env["XDG_DATA_DIRS"] = os.pathsep.join(
            (str(ucrt / "share"), env.get("XDG_DATA_DIRS", "")),
        )
    elif target == "macos":
        if record:
            prefix = Path(str(record["prefix"]))
            if not (prefix / "bin" / "brew").is_file():
                raise RuntimeError(
                    f"Selected Homebrew prefix moved: {prefix}. Rerun macOS setup."
                )
        else:
            prefixes = (Path("/opt/homebrew"), Path("/usr/local"))
            installed = [p for p in prefixes if (p / "bin" / "brew").exists()]
            prefix = installed[0] if installed else None
        if prefix is not None:
            env["SMOOTHCAST_NATIVE_PREFIX"] = str(prefix)
            env["PATH"] = os.pathsep.join(
                (str(prefix / "bin"), str(prefix / "sbin"), env.get("PATH", "")),
            )
    return env


def runtime_environment() -> dict[str, str]:
    target = "windows" if os.name == "nt" else (
        "macos" if sys.platform == "darwin" else "linux"
    )
    return _runtime_environment_for(target, dict(os.environ))


# Recognise real URI arguments without mistaking Windows C:\\ paths for schemes.
# The launcher must never turn a web/mesh source into a local checkout path.
_URI_ARGUMENT = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:(?://|[?])")


def media_arguments_from_caller(args: list[str], caller: Path) -> list[str]:
    """Resolve film arguments before switching cwd to the installed checkout.

    Preserve URIs (https://, magnet:?xt=..., file://), flags and --action
    values. A missing relative filename must
    also become caller-absolute, otherwise a same-named checkout file could
    be silently opened instead. No filesystem mutation or GTK interaction.
    """
    result: list[str] = []
    action_value = False
    for argument in args:
        if action_value:
            result.append(argument)
            action_value = False
        elif argument == "--action":
            result.append(argument)
            action_value = True
        elif argument.startswith("-") or _URI_ARGUMENT.match(argument):
            result.append(argument)
        else:
            try:
                candidate = Path(argument).expanduser()
                if not candidate.is_absolute():
                    candidate = caller / candidate
                result.append(str(candidate.resolve()))
            except (OSError, RuntimeError, ValueError):
                result.append(argument)
    return result


# --- Single instance guard --------------------------------------------------
#
# GApplication already forwards a launch to a running primary over D-Bus, but a
# primary that cannot build its window (or that has hung) may keep the app id
# while forwarding later launches to no visible window. Probe the primary;
# a failed activation MUST NOT kill a process by unverified PID or start a
# second competing GUI. The user can resolve a truly hung instance explicitly.

def app_identity() -> tuple[str, str]:
    """Read the application id and D-Bus object path without importing GTK."""
    try:
        with (ROOT / "src" / "smoothcast_assets" / "__init__.py").open("rb") as stream:
            source = stream.read(1 << 20).decode("utf-8")
    except (OSError, ValueError):  # half-installed or corrupt tree: use the default id
        source = ""
    match = re.search(r'^APP_ID\s*=\s*"([A-Za-z0-9_.-]+)"', source, re.MULTILINE)
    app_id = match.group(1) if match else "local.cast-control"
    # GApplication maps dots to path separators and dashes to underscores.
    return app_id, "/" + app_id.replace("-", "_").replace(".", "/")


# Interpreter switches which do not consume a following value. Never skip
# -c, -m, -X, -W or arbitrary options: their operands are not a script path.
_PYTHON_NO_VALUE_SWITCHES = frozenset({
    "-B", "-E", "-I", "-O", "-OO", "-P", "-s", "-S", "-u",
})


# Single-letter switches that take no value may be combined (``-Bu``); -c, -m and any
# unknown letter are absent so they still fail closed.
_COMBINED_NO_VALUE_SWITCHES = re.compile(r"-[BEIOPsSuqvdbRx]+")


def is_gui_python_command(argv: list[str], target: str) -> bool:
    """True only if Python executes target as its actual script argument.

    Bounded parsing avoids treating an arbitrary later file operand as our app.
    Unknown flags and -c/-m invocations deliberately fail closed; -W/-X\n    option values are consumed before identifying the real script operand.
    """
    name = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower() if argv else ""
    if len(argv) < 2 or not re.fullmatch(
            r"pythonw?(?:[0-9]+(?:\.[0-9]+)?)?(?:[a-z])?(?:\.exe)?", name):
        return False
    index = 1
    while index < len(argv):
        option = argv[index]
        if option in _PYTHON_NO_VALUE_SWITCHES or _COMBINED_NO_VALUE_SWITCHES.fullmatch(option):
            index += 1
        elif option in ("-W", "-X"):
            # Python consumes exactly one value after these switches.
            # Never mistake that value for the application's script path.
            if (index + 1 >= len(argv) or not argv[index + 1]
                    or argv[index + 1].startswith("-")):
                return False
            index += 2
        elif (option.startswith("-W") or option.startswith("-X")) and len(option) > 2:
            index += 1
        else:
            break
    return index < len(argv) and argv[index] == target


# The two entries that own a user's receivers: the GTK app and the headless daemon
# (``sc.py --core`` / the web launch run ``sc_core_daemon.py``). Both are "an instance".
GUI_SCRIPT = "cast_control.py"
DAEMON_SCRIPT = "sc_core_daemon.py"
APP_SCRIPTS = (GUI_SCRIPT, DAEMON_SCRIPT)


def _instance_targets(target: str, *, daemon_only: bool = False) -> list[str]:
    """The exact script paths one instance probe matches: the app and its sibling daemon."""
    path = Path(target)
    if path.name == DAEMON_SCRIPT:
        return [target]
    daemon = str(path.with_name(DAEMON_SCRIPT))
    return [daemon] if daemon_only else [target, daemon]


def known_gui_script(candidate: str) -> bool:
    """Recognise a SmoothCast source tree, not just a matching filename."""
    try:
        path = Path(candidate)
        if not path.is_absolute() or path.name not in APP_SCRIPTS or path.parent.name != "src":
            return False
        root = path.parent.parent
        return (path.is_file() and (root / "setup" / "launch.py").is_file()
                and 'name = "smoothcast"' in (root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False


def _test_runtime_environment(env) -> bool:
    """Only positive test markers exclude a process; a worktree alone is not evidence."""
    return env.get("SMOOTHCAST_TEST_CONTEXT") == "1" or bool(env.get("PYTEST_CURRENT_TEST"))


def isolated_test_process(entry: Path) -> bool:
    """Inspect only matching candidates; never log the process environment."""
    try:
        with (entry / "environ").open("rb") as handle:
            raw = handle.read(1024 * 1024)
        return any(part == b"SMOOTHCAST_TEST_CONTEXT=1"
                   or part.startswith(b"PYTEST_CURRENT_TEST=") and len(part) > len(b"PYTEST_CURRENT_TEST=")
                   for part in raw.split(b"\0"))
    except OSError:
        return False  # unknown is not evidence of isolation


def _portable_processes() -> list[tuple[int, list[str]]]:
    """Same-user (pid, argv) pairs where /proc does not exist (macOS, Windows).

    psutil when it is importable, otherwise ``ps`` on macOS. Anything that
    fails yields an empty list: unknown never means "a GUI is running".
    """
    found: list[tuple[int, list[str]]] = []
    try:
        import psutil  # type: ignore[import-not-found]
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            me = psutil.Process(os.getpid()).username()
            for process in psutil.process_iter(["pid", "cmdline", "username"]):
                info = process.info
                if info.get("username") == me and info.get("cmdline"):
                    try:
                        if _test_runtime_environment(process.environ()):
                            continue
                    except (OSError, AttributeError, psutil.Error):
                        pass  # unknown context remains a possible primary
                    found.append((int(info["pid"]), list(info["cmdline"])))
        except Exception:  # AccessDenied and platform errors must not block launch.
            return []
        return found
    if sys.platform == "darwin" and hasattr(os, "getuid"):
        try:
            out = subprocess.run(["ps", "-ww", "-U", str(os.getuid()), "-o", "pid=,command="],
                                 capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0].isdecimal():
                # ps flattens argv; callers match by exact script path tokens.
                found.append((int(parts[0]), ["\0flat", parts[1]]))
    return found


def _flat_argv(command: str, target: str) -> list[str] | None:
    """Rebuild [python, ..., target] from a flattened ps command, or None."""
    index = command.find(target)
    while index > 0:
        end = index + len(target)
        if command[index - 1] == " " and (end == len(command) or command[end] == " "):
            return command[:index].split() + [target] + command[end:].split()
        index = command.find(target, index + 1)
    return None


def gui_instances(proc_root: Path = Path("/proc"),
                  exclude: set[int] | None = None, *,
                  all_installations: bool = False,
                  target: Path | None = None, daemon_only: bool = False,
                  include_self: bool = False) -> list[int]:
    """Same-user instance PIDs (GTK app or headless daemon); optionally other installations.

    ``daemon_only`` narrows the match to ``sc_core_daemon.py`` so callers can tell a
    daemon (stopped by signal, never activated over D-Bus) from a GTK primary.
    """
    target = str((target or ROOT / "src" / "cast_control.py").resolve())
    targets = _instance_targets(target, daemon_only=daemon_only)
    scripts = (DAEMON_SCRIPT,) if daemon_only else APP_SCRIPTS

    def ours(argv: list[str]) -> bool:
        return any(is_gui_python_command(argv, t) for t in targets) or (
            all_installations and any(
                argument.replace("\\", "/").rsplit("/", 1)[-1] in scripts
                and is_gui_python_command(argv, argument) and known_gui_script(argument)
                for argument in argv[1:]))

    skip = ({os.getppid()} if hasattr(os, "getppid") else set()) | (exclude or set())
    if not include_self:
        skip.add(os.getpid())
    found: list[int] = []
    if not proc_root.is_dir():  # not Linux: enumerate through psutil / ps
        listing = _portable_processes()
        if not listing and all_installations and sys.platform not in ("linux", "darwin"):
            # Windows without psutil cannot list command lines. The daemon publishes its pid
            # (core.json) and ipc_platform.pid_alive is Windows-safe, so it is still found.
            endpoint = _daemon_endpoint()
            if endpoint and endpoint["pid"] not in skip:
                found.append(int(endpoint["pid"]))
            return found
        for pid, argv in listing:
            if pid in skip:
                continue
            if argv[:1] == ["\0flat"]:
                argvs = [a for a in (_flat_argv(argv[1], t) for t in targets) if a]
                if all_installations and not argvs:
                    argvs = [a for a in (
                        _flat_argv(argv[1], token) for token in argv[1].split()
                        if token.endswith(scripts)) if a]
                argv_options = argvs
            else:
                argv_options = [argv]
            if any(ours(candidate) for candidate in argv_options):
                found.append(pid)
        return found
    try:
        entries = [entry for entry in proc_root.iterdir() if entry.name.isdecimal()]
    except OSError:
        return found
    for entry in entries:
        if int(entry.name) in skip:
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            argv = [part.decode("utf-8", "replace")
                    for part in (entry / "cmdline").read_bytes().split(b"\0") if part]
        except OSError:
            continue
        if ours(argv) and not isolated_test_process(entry):
            found.append(int(entry.name))
    return found


def activate_existing(timeout: float = 6.0) -> bool | None:
    """Ask the running instance to show its window.

    True when it accepted (window raised), False when it refused or timed out,
    and None when the running instance cannot be probed safely.
    """
    if sys.platform != "linux":
        return None  # no session bus to ask: the caller reports the running copy
    app_id, object_path = app_identity()
    if shutil.which("gdbus") is None:
        return None
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS") and \
            not Path(f"/run/user/{os.getuid()}/bus").exists():
        return None
    try:
        result = subprocess.run(
            ["gdbus", "call", "--session", "--dest", app_id,
             "--object-path", object_path,
             "--method", "org.gtk.Application.Activate", "{}"],
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


# A relaunch of an already-running instance asks the primary to bounce its
# background services in place (room, mesh, library indexer, heartbeat, MPRIS)
# so a changed checkout or settings take effect without interrupting playback.
RELOAD_SERVICES_ARG = "--reload-services"


def _daemon_endpoint() -> dict | None:
    try:
        import daemon_launch
        return daemon_launch.read_endpoint()
    except Exception:  # noqa: BLE001 - discovery must never fail the launch
        return None


def _only_the_daemon(pids: list[int]) -> bool:
    """True when every found instance is the daemon that published its endpoint."""
    endpoint = _daemon_endpoint()
    return bool(endpoint) and set(pids) == {endpoint["pid"]}


def _daemon_url_hint() -> str:
    """`` at <url>`` from the daemon's published endpoint, or an empty string."""
    endpoint = _daemon_endpoint()
    return f" at {endpoint['url']}" if endpoint else ""


def ensure_single_instance(args: list[str], target: Path | None = None,
                           reclaim=None) -> int | None:
    """Exit code to stop launching, or None to start a new instance.

    `reclaim(pids)` may replace a primary that refuses activation (hung); it
    must verify identity itself and return True only when they are all gone.
    """
    pids = gui_instances(all_installations=True)
    if not pids:
        return None
    if _only_the_daemon(pids):
        # A headless daemon owns the receivers. It has no D-Bus window to activate and
        # must never be reclaimed as "hung"; point at its web UI instead (#2007).
        print("SmoothCast is already running as the background service. Open its web UI"
              f"{_daemon_url_hint()} or stop that process first.", file=sys.stderr)
        return 3
    # Do not mistake successful activation of a different source tree for
    # successful startup of the selected installed runtime.
    if target is None:
        managed = managed_target()
        if managed is not None:
            target = managed[1]
    selected = set(gui_instances(target=target))
    activated = activate_existing()
    if activated and set(pids) - selected:
        print(
            "SmoothCast is running from another installation or checkout. "
            "Close that instance to start the selected installed version: "
            f"{ROOT}", file=sys.stderr,
        )
        return 3
    if activated:
        # A confirmed primary owns the application id. Let this launch forward
        # its command line so the running instance bounces its services in
        # place and opens any files; GApplication never starts a second window.
        if RELOAD_SERVICES_ARG not in args:
            args.append(RELOAD_SERVICES_ARG)
        return None
    # A primary can exit normally while the activation request is in flight.
    # Re-scan instead of leaving a false stale-instance failure behind.
    if not gui_instances(all_installations=True):
        return None
    # A D-Bus refusal/timeout is only a hint: PIDs can be reused. `reclaim`
    # re-verifies birth time and argv per process. Without it, or when the
    # probe itself was unavailable (None), preserve a possibly active cast.
    if reclaim is not None and activated is False:
        # One missed 6 s probe can be a busy-but-healthy window or a primary
        # still starting. Confirm with a longer second probe, and only ever
        # replace this installation's own instance.
        if activate_existing(timeout=20.0) is False and reclaim(gui_instances(target=target)):
            return None
    print(
        "SmoothCast is already running but its window could not be activated. "
        "The existing process was left untouched. Close it normally (or use "
        "your system process manager if it is unresponsive), then retry.",
        file=sys.stderr,
    )
    return 3


def managed_target() -> tuple[Path, Path] | None:
    """The activated generation's ``(python, app)``, or None for the flat install.

    Settles any interrupted activation first; every failure falls back so a
    broken managed install can never stop SmoothCast from launching.
    """
    try:
        if not managed_startup.activated(ROOT):
            return None
        managed_startup.settle(ROOT)
        pending = managed_startup.pending(ROOT)
        target = managed_startup.active_launch(ROOT)
        if pending is not None:
            txn, commit = pending
            if target is None:
                managed_startup.rollback_pending(ROOT, txn, commit)
                return None
            managed_startup.adopt_pending(ROOT, txn, commit)
        return target
    except Exception:  # noqa: BLE001 - launch must never depend on the updater
        return None


def systemd_service_cgroup(pid: int) -> str | None:
    """Identify an enclosing service, excluding the user manager itself."""
    if not sys.platform.startswith("linux"):
        return None
    for line in Path(f"/proc/{pid}/cgroup").read_text(
            encoding="utf-8", errors="replace").splitlines():
        hierarchy, _, group = line.partition("::")
        if hierarchy == "0":
            for part in reversed(group.split("/")):
                if part.endswith(".service") and not part.startswith("user@"):
                    return group
    return None


def desktop_command(command: list[str]) -> list[str]:
    """Keep playback workers out of a supervising user service's kill group."""
    try:
        group = systemd_service_cgroup(os.getpid())
    except OSError:
        return command
    if group and group.startswith("/user.slice/") and shutil.which("systemd-run"):
        return ["systemd-run", "--user", "--scope", "--quiet", "--", *command]
    return command


def run_managed(root: Path, command: list[str], env: dict[str, str]) -> int:
    """Start the activated generation and confirm its exact commit.

    The launcher stays resident so it can acknowledge the switch the moment the
    primary publishes the commit it loaded; an idle install that has not yet
    launched adopts a fresh bounded lease before this process starts.
    """
    pending = None
    try:
        pending = managed_startup.pending(root)
    except Exception:  # noqa: BLE001 - a corrupt journal is rolled back on recovery
        pass
    ready_dir = None
    try:
        if pending is not None:
            ready_dir = tempfile.mkdtemp(prefix="smoothcast-activation-")
            os.chmod(ready_dir, 0o700)
            env[managed_startup.READY_ENV] = str(Path(ready_dir) / "ready")
        if os.name != "nt":
            os.chdir(root)
        try:
            process = subprocess.Popen(command, cwd=str(root), env=env)
        except OSError:
            if pending is not None:
                txn, commit = pending
                managed_startup.rollback_pending(root, txn, commit)
            raise
        acknowledged = False
        if pending is not None:
            txn, commit = pending
            acknowledged = managed_startup.await_acknowledgement(
                root, txn, commit, Path(env[managed_startup.READY_ENV]))
        result = process.wait()
        if pending is not None and not acknowledged:
            txn, commit = pending
            managed_startup.rollback_pending(root, txn, commit)
        return result
    finally:
        if ready_dir is not None:
            shutil.rmtree(ready_dir, ignore_errors=True)


def _rollback_failed_daemon(txn, commit, spawned, adopted):
    """Do not switch references while any primary may still use the candidate."""
    import daemon_launch

    if not adopted:
        return
    try:
        if any(process.poll() is None for process in spawned) or daemon_launch.core_running():
            print("SmoothCast: rollback deferred; the failed daemon's exit is not confirmed or "
                  "another daemon owns this profile.", file=sys.stderr, flush=True)
            return
        if managed_startup.rollback_adopted(ROOT, txn, commit):
            print("SmoothCast: failed generation rolled back; next launch uses the previous build.",
                  file=sys.stderr)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"SmoothCast: rollback deferred ({type(exc).__name__}); preserve activation journal.",
              file=sys.stderr)


def start_managed_daemon(command, *, cwd, env, opener, quiet, pending, **options):
    """A detached daemon must publish its own exact activation receipt."""
    import daemon_launch

    txn, commit = pending
    adopted = managed_startup.adopt_pending(ROOT, txn, commit)
    with tempfile.TemporaryDirectory(prefix="smoothcast-activation-") as directory:
        ready = Path(directory) / "ready"
        child_env = dict(env)
        child_env[managed_startup.READY_ENV] = str(ready)
        spawned = []
        try:
            result = daemon_launch.start(command, cwd=cwd, env=child_env, opener=opener,
                                         quiet=quiet, on_started=spawned.append, **options)
        except (OSError, RuntimeError):
            _rollback_failed_daemon(txn, commit, spawned, adopted)
            raise
        if result:
            if result != daemon_launch.ALREADY_RUNNING:
                _rollback_failed_daemon(txn, commit, spawned, adopted)
            return result
        # A lost singleton race can return success by attaching to another
        # process. That is not proof that our selected generation was loaded.
        process = spawned[0] if spawned else None
        if process is None or process.poll() is not None:
            print("SmoothCast: activation not acknowledged by our daemon.", file=sys.stderr)
            if process is not None and process.poll() != daemon_launch.ALREADY_RUNNING:
                _rollback_failed_daemon(txn, commit, spawned, adopted)
            return 1
        try:
            if managed_startup.await_acknowledgement(ROOT, txn, commit, ready):
                return 0
        except (OSError, RuntimeError) as exc:
            print(f"SmoothCast: daemon activation receipt failed ({type(exc).__name__}).",
                  file=sys.stderr)
        print("SmoothCast: daemon activation unconfirmed; stopping the unverified child.",
              file=sys.stderr)
        if process.poll() is None:
            try:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                print("SmoothCast: could not confirm child exit; preserve activation journal.",
                      file=sys.stderr)
        _rollback_failed_daemon(txn, commit, spawned, adopted)
        return 1


def launch_daemon(args: list[str]) -> int:
    """Select a matching verified source tree and interpreter for headless boot."""
    import functools

    target = None
    pending = None
    if managed_startup.activated(ROOT):
        managed_startup.settle(ROOT)
        pending = managed_startup.pending(ROOT)
        target = managed_startup.active_launch(ROOT, entry=managed_startup.managed_probe.DAEMON_ENTRY)
        if pending is not None and (target is None or target[1].parents[1].name != pending[1]):
            # Verification failed before any child exists: undo the candidate only
            # under our own exact lease and only when no core owns the profile, or
            # an awaiting_launch journal would refuse every future launch.
            try:
                adopted = managed_startup.adopt_pending(ROOT, *pending)
            except (OSError, RuntimeError):
                adopted = False
            _rollback_failed_daemon(*pending, [], adopted)
            raise RuntimeError("pending activation has no verified matching daemon; recovery required")
    env = runtime_environment()
    if target is None:
        return daemon_default.run(args, python=runtime_python() or Path(sys.executable),
                                  root=ROOT, env=env)
    interpreter, app = target
    for key in ("PYTHONPATH", "PYTHONHOME", managed_startup.READY_ENV):
        env.pop(key, None)
    start = functools.partial(start_managed_daemon, pending=pending) if pending else None
    return daemon_default.run(args, python=interpreter, root=ROOT, app_root=app.parents[1],
                              env=env, start=start)


def recovery_web(exit_code: int) -> int:
    """Keep a local, read-only recovery page alive after a desktop crash.

    No GTK, media tools, app imports, LAN advertisement or receiver commands.
    The terminal still owns this process; Ctrl+C stops the recovery server.
    """
    from http.server import BaseHTTPRequestHandler, HTTPServer

    page = (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>SmoothCast recovery</title>"
        "<main><h1>SmoothCast recovery mode</h1>"
        f"<p>Desktop startup failed or the process exited with status {int(exit_code)}.</p>"
        "<p>The casting engine and shared room are unavailable. "
        "This page is local diagnostics only, not an active room.</p>"
        "<p>Read the terminal error, stop recovery with Ctrl+C, "
        "then retry <code>python3 sc.py</code>.</p></main></html>"
    ).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def do_GET(self):
            expected = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != expected:
                self.send_error(403)
                return
            if self.path != "/":
                self.send_error(404)
                return
            self.send_response(503)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *_args):
            pass

    try:
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            print(f"SmoothCast recovery web URL: http://127.0.0.1:{server.server_port}/ "
                  "(local only; casting unavailable). Ctrl+C to stop.",
                  file=sys.stderr, flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        print(f"SmoothCast recovery web unavailable: {exc}", file=sys.stderr, flush=True)
    return exit_code


def _desktop_exit(code: int) -> int:
    if code in (0, 130, -2, -15):
        return code  # normal exit or operator interrupt/termination
    print(f"SmoothCast: desktop failed with status {code}.", file=sys.stderr, flush=True)
    if gui_instances(all_installations=True):
        print("SmoothCast: another primary is still present; not starting recovery.",
              file=sys.stderr, flush=True)
        return code
    return recovery_web(code)


def main(argv: list[str] | None = None, *, prechecked: bool = False) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if any(flag in args for flag in ("--help", "-h")):
        # In a child, like --version below: this module never changes its import path.
        return subprocess.call([sys.executable, "-c", "import cli_help; cli_help.show('smoothcast')"],
                               cwd=ROOT / "src")
    # Direct shortcut/launcher calls reach the same isolated demo as sc.py (#523):
    # before any single-instance check, so a real running SmoothCast is untouched.
    if any(arg == "--demo" or arg.startswith("--demo=") for arg in args):
        if args != ["--demo"]:
            print("smoothcast --demo takes no other arguments; no receiver was contacted.",
                  file=sys.stderr)
            return 2
        try:
            env = runtime_environment()
            src = str(ROOT / "src")
            env["PYTHONPATH"] = os.pathsep.join(
                part for part in (src, env.get("PYTHONPATH", "")) if part
            )
            # Load demo_launch in the selected interpreter. Its source modules
            # are available through this child-only environment, so the
            # launcher process never changes its import path.
            return subprocess.call(
                [str(python_path()), "-c",
                 "import sys; import demo_launch; "
                 "raise SystemExit(demo_launch.run(sys.argv[1:]))", *args],
                cwd=ROOT, env=env,
            )
        except (OSError, RuntimeError) as exc:
            print(f"SmoothCast demo could not start: {exc}", file=sys.stderr)
            return 1
    if args in (["--version"], ["-V"]):
        return subprocess.call([sys.executable, str(ROOT / "src" / "version.py")])
    if args[:1] == ["--link-check"]:
        # Use the recorded native runtime PATH, but never start the application.
        try:
            env = runtime_environment()
        except (OSError, RuntimeError) as exc:
            print(f"SmoothCast native runtime unavailable: {exc}", file=sys.stderr)
            return 1
        return subprocess.call([sys.executable, str(ROOT / "src" / "link_acquisition.py"),
                                *args[1:]], env=env)
    if args[:1] == ["--diagnostics"]:
        # GTK-free support bundle: works even when the runtime is broken.
        return subprocess.call(
            [sys.executable, str(ROOT / "src" / "diagnostics.py"), *args[1:]],
        )
    if args[:1] == ["--core"]:
        # Windowless GTK-free sc-core daemon (#1232): no display, no second receiver owner.
        return subprocess.call([sys.executable, str(ROOT / "src" / "sc_core_daemon.py"), *args[1:]])
    # Never start the service (a LAN-facing portal on the real profile) from a test run.
    if "--self-test" in args or os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        print("Refusing to start the SmoothCast service during testing.", file=sys.stderr)
        return 2
    # The only launch since the GTK cutover (#2007): the supervised GTK-free daemon with the
    # web UI in the browser. No native window, no --gtk, no fallback.
    args = [a for a in args if a not in (daemon_default.FLAG, WEB_ENTRY_FLAG)]
    # The service's cwd is ROOT: resolve the caller's relative media paths first.
    args = media_arguments_from_caller(args, Path.cwd())
    try:
        return launch_daemon(args)
    except (OSError, RuntimeError) as exc:
        print(f"SmoothCast could not start: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
