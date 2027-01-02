"""GTK-free construction of the one-click update runner (#711, #2007).

Moved unchanged from ``cast_portal_host._attach_update_runner`` so a headless
owner can attach the same runner to the portal server without a window: the
caller injects the checkout/installation ``root``, a ``busy`` probe and a
``quit_app`` callback instead of the runner reaching into a ``MainWindow``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import link_acquisition
import media_activity
import settings
import update_action
from portal_persistent_update import PersistentStageRunner as PersistentStageRunner
from update_runner_wrappers import IdleDaemonRunner, RetryableInitRunner  # noqa: F401 - re-exported


PORTABLE_UPDATE_MESSAGE = (
    "SmoothCast is running from its temporary portable cache, not a registered installation. "
    "Run the original sc.py launcher normally on this computer to restore or install SmoothCast; "
    "do not update the cache in place."
)

NO_UPDATER_MESSAGE = (
    "This copy cannot update itself. Update it the way it was installed; "
    "for a container, build the image again."
)


def is_portable_root(root: Path, env) -> bool:
    """A temporary downloaded tree must never become an installed update target."""
    try:
        resolved = root.resolve()
        marker = env.get("SMOOTHCAST_PORTABLE_TREE")
        if marker and Path(marker).resolve() == resolved:
            return True
        # Also recognise a cache child launched independently of its parent environment.
        return (resolved.parent.name == "trees" and resolved.parent.parent.name == "portable"
                and len(resolved.name) == 12
                and all(c in "0123456789abcdef" for c in resolved.name))
    except (OSError, ValueError, RuntimeError):
        return True  # an unverifiable source root is not an update target


def build_runner(cfg: dict, *, root: Path, busy: Callable[[], bool],
                 quit_app: Callable[[], None], idle_only: bool = False,
                 page_open: Callable[[], bool] | None = None):
    """Pick the frozen, installed or checkout updater for *root*."""
    channel = settings.UpdateSettings.from_config(cfg).channel
    import os
    import paths
    import restart_intent
    import version
    import update_managed
    intent = (lambda: restart_intent.write(paths.cache_dir(), os.getpid()),
              lambda: restart_intent.clear(paths.cache_dir()))
    if is_portable_root(root, os.environ):
        return update_action.UnavailableRunner(channel, PORTABLE_UPDATE_MESSAGE)
    frozen = update_action.frozen_runner(channel)
    if frozen is not None:               # MSI build: a newer installer, never git (#533)
        return frozen
    if not (root / ".git").exists():     # installed copy: stage from GitHub, install on click (#138)
        # Load the updater's setup/ modules by path instead of mutating
        # sys.path (#690). The deps are auto_update's transitive sibling
        # imports; none runs code on import.
        try:
            auto_update = update_managed._load_setup_module(
                root / "setup", "auto_update", "bootstrap", "checkout_refresh",
                "install_location", "install_summary", "launch",
                "managed_activation", "managed_archive", "managed_generations",
                "managed_fetch", "managed_probe", "managed_source", "managed_startup", "native_runtime",
                "daemon_default", "managed_retire", "restart_scope")
            import update_installed
            install_location = update_managed._load_setup_module(root / "setup", "install_location")
            # A loaded release directory is immutable. The scheduler and
            # manual update must lock and activate the same installation.
            install_root = version.installation_root(root)
            persistent = idle_only and install_location.boot_service_registered(install_root)
            if persistent and os.environ.get("SMOOTHCAST_PNODE_STAGE_OWNER") != "1":
                return update_action.UnavailableRunner(channel, "Restart the registered SmoothCast service "
                                                       "to enable service-owned update checks.")
            from contextlib import nullcontext
            stage_root = auto_update.service_stage_root() if persistent else paths.cache_dir() / "staged-develop"
            import applied_identity

            def applied_revision():
                identity = applied_identity.confirmed_identity(root, cache=paths.cache_dir())
                return identity["revision"] if identity else None

            def effective_revision():
                return applied_revision() or version.RUNNING_REVISION

            def preflight(tip):
                candidate = stage_root / tip[:12]
                if not auto_update.validate_staged(candidate, tip, effective_revision()):
                    raise update_installed.PreflightRefused("revision")
                if not auto_update.health_probe(candidate, installed=install_root):
                    raise update_installed.PreflightRefused("health")
                return True

            runner = update_installed.InstalledRunner(
                install_root, stage_root=stage_root,
                channel=channel,
                installed_rev=lambda _root: effective_revision(), applied_revision=applied_revision,
                latest=lambda: auto_update.update_tip(install_root, stage_root, version.RUNNING_REVISION),
                stage=auto_update.stage_installed, busy=busy, intent=intent, quit_app=quit_app,
                transaction=nullcontext if persistent else lambda: install_location.update_lock(install_root),
                outcome_path=paths.state_dir() / "last-manual-update.json",
                preserve=(lambda: False) if idle_only else lambda: auto_update.qualified_handoff(install_root),
                qualified=lambda tip: auto_update.update_eligible(install_root, tip),
                preflight=preflight,
                classify_scope=lambda tip: auto_update.scope_for_stage(install_root, stage_root / tip[:12]),
                spawn_apply=lambda tip, pid: update_installed.spawn_apply(
                    install_root, tip, pid, code_root=root))
            if persistent:
                def restart_required(tip):
                    return auto_update.service_restart_proof(install_root, stage_root / tip[:12], tip)

                return PersistentStageRunner(
                    runner, lambda: auto_update.setting_enabled(install_root),
                    bounce=lambda tip: auto_update.claim_service_bounce(install_root, stage_root, tip),
                    bounce_asked=lambda tip: auto_update.claim_service_bounce(
                        install_root, stage_root, tip, asked=True),
                    grouped=lambda tip: auto_update.automatic_install_waits(install_root, stage_root, tip),
                    release_bounce=lambda tip: auto_update.release_unused_service_bounce(stage_root, tip),
                    prepare=lambda tip: auto_update.prepare_service_candidate(install_root, stage_root, tip),
                    baseline=lambda: auto_update.selected_revision(install_root),
                    settle=lambda tip: auto_update.settle_generation(
                        install_root, stage_root / tip[:12], tip, service_owner=True),
                    busy=busy, quit_app=quit_app, restart_required=restart_required,
                    page_open=page_open)
            return runner
        except Exception as exc:  # noqa: BLE001 - never fall back to checkout mutation
            import error_log
            # A module name/type is useful; raw exceptions can contain private paths.
            reason = type(exc).__name__
            if isinstance(exc, ModuleNotFoundError) and isinstance(exc.name, str):
                if exc.name.replace(".", "").replace("_", "").isalnum() and len(exc.name) <= 80:
                    reason += f": {exc.name}"
            error_log.log_throttled("installed_update_init", f"Installed updater initialization failed ({reason})",
                                    code="app.update_init_failed")
            return RetryableInitRunner(channel, reason, lambda: build_runner(
                cfg, root=root, busy=busy, quit_app=quit_app, idle_only=idle_only, page_open=page_open),
                service_owned=idle_only and os.environ.get("SMOOTHCAST_PNODE_STAGE_OWNER") == "1")
    repo, bounce = root, None

    def preserve() -> bool:
        import importlib.util
        spec = importlib.util.spec_from_file_location("sc_bounce", repo / "bounce.py")
        if spec is None or spec.loader is None:
            return False
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return bool(mod.qualified_handoff())

    return update_action.UpdateRunner(
        repo, channel=channel,
        verify=settings.UpdateSettings.from_config(cfg).verify_updates, busy=busy, quit_app=quit_app,
        preserve=preserve, intent=intent, bounce=bounce)



WATCHING_STATES = frozenset({"loading", "playing", "paused", "buffering"})
IDLE_SCREEN_STATES = frozenset({"idle", "ended", "error"})


def room_viewers_active(server) -> bool:
    """Somebody is watching or pulling media from this room without a cast (#5600).

    A room screen says so itself (a paused screen is still somebody's film). Browser
    playback and a mesh peer's read have no such report, so the stream itself is the
    evidence. Unknown or unreadable evidence counts as watching: never restart on a guess."""
    try:
        screens = getattr(server, "screens", None)
        rows = screens.snapshot() if screens is not None else []
        if not isinstance(rows, list) or any(
                not isinstance(row, dict) or row.get("state") not in IDLE_SCREEN_STATES for row in rows):
            return True
        return media_activity.shared.busy() is not False
    except Exception:  # noqa: BLE001 - unknown activity must not permit a restart
        return True


def room_page_open(server) -> bool:
    """A joined web page or a room screen is connected, even an idle one (#9009).

    Kept apart from ``room_transfers_active``: that fence has no time limit, this one does."""
    try:
        screens = getattr(server, "screens", None)
        return (screens is not None and bool(screens.snapshot())) or server.page_open() is not False
    except Exception:  # noqa: BLE001 - an unreadable room counts as open, up to the limit
        return True


def room_transfers_active(server) -> bool:
    """A link download, mesh copy, browser upload or media stream is still in flight.

    A restart for an update loses it: the job journal marks it interrupted and the
    staging directory is removed, so the guest's download vanishes (#588). A viewer's
    stream is cut the same way (#5600)."""
    if room_viewers_active(server):
        return True
    try:
        jobs = getattr(server, "link_jobs", None)
        if jobs is not None:
            rows = jobs.snapshot()
            idle = link_acquisition.TERMINAL | {"blocked"}  # a blocked row has no transfer to lose
            if not isinstance(rows, list) or any(row.get("stage") not in idle for row in rows):
                return True
        uploads = getattr(server, "uploads", None)
        if uploads is None:
            return False
        if uploads.transfers_active() is not False:
            return True
        pending = getattr(uploads, "room_transfers", None)
        if pending is None:
            return False
        rows = pending()
        return not isinstance(rows, list) or bool(rows)
    except Exception:  # noqa: BLE001 - unreadable transfer evidence must never read as idle
        return True


def attach_daemon(hosted, owner, stop, env, *, root=None, build=None):
    """Attach on the profile owner; isolated tests never contact update services."""
    if env.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return
    import sys
    root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    cfg = hosted.host.cfg
    channel = settings.UpdateSettings.from_config(cfg).channel
    if is_portable_root(root, env):
        runner = update_action.UnavailableRunner(channel, PORTABLE_UPDATE_MESSAGE)
    elif (root / ".git").exists() or not sys.platform.startswith("linux"):
        runner = update_action.UnavailableRunner(channel, "Update this copy through its installer.")
    elif build is None and update_action.frozen_runner(channel) is None and not (root / "setup").is_dir():
        runner = update_action.UnavailableRunner(channel, NO_UPDATER_MESSAGE)   # pip or a container image
    else:
        def busy():
            # External observation does not own receiver playback. Shutdown
            # stops only the room owner's dispatched LOAD.
            return owner.update_busy() is not False or room_transfers_active(hosted.server)

        def quit_when_idle():
            if busy() or owner.reserve_idle_update_shutdown() is not True:
                raise RuntimeError("Playback started or owner is busy")
            stop.set()

        runner = IdleDaemonRunner((build or build_runner)(
            cfg, root=root, busy=busy, quit_app=quit_when_idle, idle_only=True,
            page_open=lambda: room_page_open(hosted.server)))
    hosted.server.update_runner = runner
