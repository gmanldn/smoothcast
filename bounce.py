#!/usr/bin/env python3
"""Bring this checkout to the latest develop build through a safe handoff (#626).

This explicit operator action never runs on ordinary launch, touches ``main``,
or overwrites a dirty or diverged checkout. If the active stream is a qualified
direct/HLS cast with independently verified workers, it stages a trusted build,
asks the primary to quit cooperatively, then restarts the controls. Unknown or
process-owned playback and transfers defer safely. It never kills a process or
sends receiver STOP/LOAD/seek commands. Real-stream continuity remains
unverified; see docs/BOUNCE.md. With no primary running it starts the canonical
launcher (``sc.py``). Installed nodes use setup/auto_update.py instead.

    python3 bounce.py [--dry-run] [--local] [--restart]
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
DEFAULT_CHANNEL = "develop"
FETCH_TIMEOUT = 30.0


def _git(*args: str, timeout: float = 15.0) -> subprocess.CompletedProcess | None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", LC_ALL="C")
    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True,
                              timeout=timeout, env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _out(*args: str) -> str | None:
    done = _git(*args)
    return done.stdout.strip() if done is not None and done.returncode == 0 else None


def _configured_channel() -> str:
    """Read the validated update channel from the user's canonical config."""
    sys.path.insert(0, str(ROOT / "src"))
    try:
        import paths
        import settings

        config = json.loads((paths.config_dir() / "config.json").read_text(encoding="utf-8"))
        return settings.UpdateSettings.from_config(config).channel
    except (OSError, ValueError, TypeError, AttributeError):
        return DEFAULT_CHANNEL


def decide(*, head: str | None, target: str | None, dirty: bool | None,
           ancestor: bool | None, running: bool, restart: bool = False,
           playback: bool = False, handoff: bool = False) -> tuple[str, str]:
    """Pure plan: (action, one-line message). Unknown facts fail closed.

    ``handoff``: the live stream is a qualified direct/HLS cast whose workers outlive the
    primary, so the primary may be asked to quit cooperatively and the stream re-adopted.
    """
    if head is None or target is None:
        return "refuse", "Cannot read the checkout or the latest build; nothing changed."
    if dirty is not False:
        return "refuse", "This checkout has local changes; commit or stash them first. Nothing changed."
    if head != target:
        if ancestor is not True:
            return "refuse", "This checkout has diverged from the latest build; not overwriting it."
        if running and handoff:
            return "handoff", f"Updating to {target[:12]}; preserving playback."
        if running:
            reason = "playback session" if playback else "running SmoothCast"
            return "defer", (
                f"Update ready ({target[:12]}); waiting for the {reason} to finish. "
                "Playback is untouched.")
        return "update", f"Updating to {target[:12]}."
    if running and handoff and restart:
        return "handoff", f"Restarting controls on {head[:12]}; preserving playback."
    if running:
        if restart:
            message = ("Checkout is current; playback is active, so restart was deferred."
                       if playback else
                       "Checkout is current; running build unverified. Quit SmoothCast normally, then rerun bounce.")
            return "defer", message
        if playback:
            return "noop", "A saved playback session is active; no restart was attempted."
        return "noop", f"Checkout is current ({head[:12]}); running build unverified. Quit SmoothCast normally, then rerun bounce."
    return "start", f"Checkout is current ({head[:12]}); starting SmoothCast after install verification."


def _prepare_install(target: str, *, handoff: bool = False) -> bool:
    """Refresh an idle registered install and verify the selected build."""
    import sc
    import checkout_refresh
    import launch
    import managed_startup

    platform = sc._target()
    if platform is None:
        return False
    installed = sc._installed_root(platform)
    if installed is None or installed == ROOT.resolve():
        return True  # Canonical launcher owns first-time setup.
    def running():
        return launch.gui_instances(all_installations=True)
    if running() or (_saved_playback() and not handoff):
        print("SmoothCast became active; update deferred.")
        return False
    selected = installed
    if managed_startup.activated(installed):
        active = managed_startup.active_launch(installed)
        if active is None:
            print("Managed activation could not be verified; use its update controls.")
            return False
        selected = active[1].parents[1]
    elif checkout_refresh.refresh(ROOT, installed, platform, running):
        return False
    if (checkout_refresh.installed_revision(selected) != target
            or checkout_refresh.read_version(selected) != checkout_refresh.read_version(ROOT)):
        print("Installed build does not match the requested checkout; not launching stale code.")
        return False
    print(f"Verified installed build {target[:12]}.")
    return True


def _launch() -> None:
    subprocess.Popen([sys.executable, str(ROOT / "sc.py")], cwd=str(ROOT), start_new_session=True,
                     stdin=subprocess.DEVNULL,
                     env={**os.environ, "SMOOTHCAST_UPDATE_APPLIED": "1", "SMOOTHCAST_NO_BROWSER": "1"})


def _session_file() -> Path:
    """The streamer's session record, resolved by the shared paths layer (#701)."""
    if str(ROOT / "src") not in sys.path:
        sys.path.insert(0, str(ROOT / "src"))
    import paths
    return paths.hls_cache_dir() / "session.json"


def _saved_playback() -> bool:
    # A saved session can outlive its GUI process (for example during a crash
    # or a delayed shutdown callback). Its receiver/worker ownership may still
    # be live, so never treat an unaccounted session as permission to update.
    # The normal stop path removes this file; stale or unreadable state is a
    # safe defer, not a reason to kill a stream whose owner is uncertain.
    try:
        session = _session_file()
        session.stat()
    except FileNotFoundError:
        return False
    except (OSError, RuntimeError):
        return True
    return True


def _running() -> bool:
    sys.path.insert(0, str(ROOT / "setup"))
    sys.path.insert(0, str(ROOT / "src"))
    try:
        import launch
        return bool(launch.gui_instances(all_installations=True))
    except Exception:  # an unreadable process table must not look like "idle"
        return True


def qualified_handoff() -> bool:
    """True only for a saved Chromecast direct/HLS cast whose workers are proven alive.

    DLNA, local playback, unreadable or unrecognised state all return False (defer).
    """
    try:
        import json
        state = json.loads(_session_file().read_text())
        mode = state.get("mode")
        if mode == "direct":
            return True
        if mode != "transcode":
            return False
        sys.path[:0] = [str(ROOT / "setup"), str(ROOT / "src")]
        import launch
        import startup_cleanup
        kinds = {p.pid: p.kind for p in startup_cleanup.discover()}
        return all(
            kinds.get(pid) == kind and launch.systemd_service_cgroup(pid) is None
            for pid, kind in ((state.get("server_pid"), "server"), (state.get("ffmpeg_pid"), "encoder"))
        )
    except Exception:  # unknown means defer, never guess
        return False


def _handoff_quit(timeout: float = 20.0) -> bool:
    """Ask the single running primary to quit cooperatively, keeping its stream. No signals, no kill."""
    import time
    sys.path[:0] = [str(ROOT / "setup"), str(ROOT / "src")]
    import launch
    import paths
    import restart_intent
    pids = launch.gui_instances(all_installations=True)
    if len(pids) != 1:
        return False
    cache = paths.cache_dir()
    restart_intent.write(cache, pids[0])
    try:
        done = subprocess.run([sys.executable, str(ROOT / "sc.py"), "--action", "quit"], cwd=str(ROOT),
                              capture_output=True, timeout=30, check=False)
    except subprocess.TimeoutExpired:
        # The request may have reached the primary before the caller timed out.
        # Keep its one-use intent and never start a replacement on ambiguity.
        return False
    except OSError:
        # Spawn failed before the authenticated quit request could be delivered.
        restart_intent.clear(cache)
        return False
    deadline = time.monotonic() + timeout
    while done.returncode == 0 and time.monotonic() < deadline:
        if not launch.gui_instances(all_installations=True):
            return True
        time.sleep(0.2)
    restart_intent.clear(cache)  # the old primary keeps running, untouched
    return False


def _trusted_provenance(target: str) -> bool:
    """Verify the selected immutable commit against the existing source trust policy."""
    sys.path.insert(0, str(ROOT / "setup"))
    try:
        import managed_source
        return managed_source.signed_provenance(ROOT, target)
    except Exception:  # noqa: BLE001 - unknown trust state must not update
        return False


def _stage_handoff_target(installed: Path, target: str, runtime: Path) -> bool:
    """Trust, stage and health-check an immutable generation before handoff."""
    try:
        import managed_generations
        import managed_probe
        import managed_source
        stamp = managed_source.commit_display_date(ROOT, target)
        if stamp is None:
            print("The requested build timestamp could not be verified; playback is untouched.")
            return False
        with tempfile.TemporaryDirectory(prefix="smoothcast-bounce-") as scratch:
            entries = managed_source.export_manifest(ROOT, target, Path(scratch))
            managed_source.require_free_space(installed, entries)
            staged = managed_generations.stage_local_snapshot(
                installed, Path(scratch) / "tree", target, entries, commit_date=stamp)
        if staged.name != target:
            print("The staged generation does not match the requested SHA; playback is untouched.")
            return False
        if managed_probe.default_probe(staged, fallback_python=runtime) is not True:
            print("The staged build failed its GUI-free health probe; playback is untouched.")
            return False
        return True
    except Exception as exc:  # noqa: BLE001 - all uncertainty must defer before handoff
        print(f"Could not stage a trusted managed build ({type(exc).__name__}); playback is untouched.")
        return False


def _activate_handoff_target(installed: Path, target: str, runtime: Path) -> bool:
    """Switch one verified generation after the old primary has yielded."""
    sys.path.insert(0, str(ROOT / "setup"))
    try:
        import managed_activation
        import managed_probe

        managed_activation.activate(
            installed, target,
            probe=lambda release: managed_probe.default_probe(
                release, fallback_python=runtime),
            runtime=runtime)
        return True
    except Exception:  # noqa: BLE001 - activation rolls back or launcher recovery settles it
        return False


def _run_managed_update(target: str, *, handoff: bool) -> tuple[str, Path | None]:
    """Stage and activate a trusted generation under the per-install update lock."""
    sys.path.insert(0, str(ROOT / "setup"))
    try:
        import install_location
        import managed_probe
        import sc

        platform = sc._target()
        installed = sc._installed_root(platform) if platform else None
        if installed is None:
            print("No registered managed install is available for a safe live handoff.")
            return "preflight_failed", None
        installed = Path(installed).resolve()
        with install_location.update_lock(installed):
            if not handoff and (_running() or _saved_playback()):
                print("SmoothCast became active; update deferred.")
                return "busy", installed
            runtime = managed_probe.install_runtime(installed)
            if runtime is None:
                print("No install-owned runtime is available for a safe managed update.")
                return "preflight_failed", installed
            if not _stage_handoff_target(installed, target, runtime):
                return "preflight_failed", installed
            print(f"Prepared {target[:12]}; the active generation is unchanged.")
            if handoff:
                print("Preserving playback…")
                if not _handoff_quit():
                    print("The running SmoothCast did not hand off; it and its playback are untouched.")
                    return "handoff_failed", installed
            elif _running() or _saved_playback():
                print("SmoothCast became active during staging; update deferred.")
                return "busy", installed
            if not _activate_handoff_target(installed, target, runtime):
                return "activation_failed", installed
        return "activated", installed
    except Exception as exc:  # noqa: BLE001 - lock and install uncertainty fail closed
        print(f"Could not prepare the managed handoff ({type(exc).__name__}); playback is untouched.")
        return "preflight_failed", None


def _run_handoff(target: str) -> tuple[str, Path | None]:
    """Compatibility wrapper for the qualified live playback path."""
    return _run_managed_update(target, handoff=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="report the plan; change nothing")
    parser.add_argument("--local", action="store_true", help="use this checkout's HEAD; do not fetch")
    parser.add_argument("--restart", action="store_true", help="restart even when already current")
    args = parser.parse_args(argv)

    print("Checking latest build…")
    channel = _configured_channel()
    if not args.local:
        fetched = _git("fetch", "--quiet", "origin", channel, timeout=FETCH_TIMEOUT)
        if fetched is None or fetched.returncode != 0:
            print("Could not reach the update source; your current SmoothCast is untouched.")
            return 1
    head = _out("rev-parse", "HEAD")
    target = head if args.local else _out("rev-parse", f"origin/{channel}")
    # Refuse ordinary untracked local files too: a fast-forward must not make
    # them look disposable or overwrite a pathname the user has not committed.
    status = _git("status", "--porcelain")
    dirty = None if status is None or status.returncode != 0 else bool(status.stdout.strip())
    ancestor = None
    if head and target:
        probe = _git("merge-base", "--is-ancestor", head, target)
        ancestor = None if probe is None or probe.returncode not in (0, 1) else probe.returncode == 0
    playback = _saved_playback()
    handoff = playback and qualified_handoff()
    action, message = decide(head=head, target=target, dirty=dirty, ancestor=ancestor,
                             running=playback or _running(), restart=args.restart,
                             playback=playback, handoff=handoff)
    print(message)
    if args.dry_run or action in ("refuse", "defer", "noop"):
        return 1 if action == "refuse" else 0
    if action in ("handoff", "update") and not _trusted_provenance(target or ""):
        print("The requested build has no trusted signed provenance; nothing changed.")
        return 1
    if action == "handoff":
        state, _installed = _run_handoff(target or "")
        if state == "preflight_failed" or state == "handoff_failed":
            return 1
        try:
            if state == "activation_failed":
                print("Could not activate the staged build; restarting the current generation.")
                _launch()
                return 1
            print("Restarting controls…")
            _launch()
        except (OSError, ValueError) as exc:
            print(f"SmoothCast could not restart: {exc}. Run sc.py to re-adopt the playing stream.")
            return 1
        print("SmoothCast is starting; it will re-adopt the playing stream.")
        return 0
    if action == "update":
        state, _installed = _run_managed_update(target or "", handoff=False)
        if state != "activated":
            print("Requested build not activated; existing playback is untouched.")
            return 1
        print(f"Activated {(target or '')[:12]}; the checkout was not changed.")
    try:
        if action != "update" and (_running() or _saved_playback() or not _prepare_install(target or "")):
            print("Requested build not started; existing playback is untouched.")
            return 1
        print("Restarting controls…")
        _launch()
    except (OSError, ValueError) as exc:
        print(f"SmoothCast could not prepare or launch the requested build: {exc}")
        return 1
    print("SmoothCast is starting.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
