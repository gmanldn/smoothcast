"""GTK-free construction of the one-click update runner (#711, #2007).

Moved unchanged from ``cast_portal_host._attach_update_runner`` so a headless
owner can attach the same runner to the portal server without a window: the
caller injects the checkout/installation ``root``, a ``busy`` probe and a
``quit_app`` callback instead of the runner reaching into a ``MainWindow``.
"""
from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Callable

import link_acquisition
import settings
import update_action
import update_admission


PORTABLE_UPDATE_MESSAGE = (
    "SmoothCast is running from its temporary portable cache, not a registered installation. "
    "Run the original sc.py launcher normally on this computer to restore or install SmoothCast; "
    "do not update the cache in place."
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
                 transfers_active: Callable[[], bool] | None = None):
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
                preflight=lambda tip: (
                    auto_update.validate_staged(stage_root / tip[:12], tip, effective_revision())
                    and auto_update.health_probe(stage_root / tip[:12], installed=install_root)),
                spawn_apply=lambda tip, pid: update_installed.spawn_apply(
                    install_root, tip, pid, code_root=root))
            if persistent:
                return PersistentStageRunner(
                    runner, lambda: auto_update.setting_enabled(install_root),
                    bounce=lambda tip: auto_update.claim_service_bounce(install_root, stage_root, tip),
                    busy=busy, quit_app=quit_app,
                    settle=(lambda tip: auto_update.settle_service_generation(
                        install_root, stage_root / tip[:12], tip, transfers_active=transfers_active))
                    if transfers_active is not None else None)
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
                cfg, root=root, busy=busy, quit_app=quit_app, idle_only=idle_only,
                transfers_active=transfers_active),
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



class RetryableInitRunner:
    """Retry initialization explicitly; a staged marker never authorizes activation."""

    def __init__(self, channel, reason, factory, *, service_owned=False):
        import threading
        self.channel, self.reason, self.factory = channel, reason, factory
        self._runner = None
        self._service_owned = service_owned
        self._lock = threading.Lock()

    @property
    def service_owned(self):
        # This flag only schedules checks; build_runner still enforces actual
        # installation registration and supervisor ownership before staging.
        runner = self._runner
        return self._service_owned if runner is None else getattr(runner, "service_owned", False)

    def snapshot(self):
        runner = self._runner
        if runner is not None:
            return runner.snapshot()
        return {"state": "failed", "message": f"Update service could not start ({self.reason}). Check again.",
                "channel": self.channel, "behind": 0, "can_update": False,
                "target_version": None, "candidate_label": None}

    def check(self):
        if not self._lock.acquire(blocking=False):
            return self.snapshot()
        try:
            if self._runner is None:
                result = self.factory()
                if isinstance(result, RetryableInitRunner):
                    self.reason = result.reason
                    return self.snapshot()
                self._runner = result
            return self._runner.check()
        finally:
            self._lock.release()

    def apply(self, *, confirmed=False):
        if self._runner is None:
            return {"ok": False, "message": "Check for updates first; nothing was changed."}
        return self._runner.apply(confirmed=confirmed)


class PersistentStageRunner:
    """Stage while running; request a voluntary idle exit for the supervisor.

    The supervisor alone holds installation locks and activates the stage.
    """

    service_owned = True
    # Owner ruling 2026-12-05: at most one update bounce per 2 minutes. The claim
    # receipt spaces claims; this spaces a bounce from the daemon's own start, so a
    # freshly restarted service always stays up at least this long.
    MIN_UPTIME_S = 120.0

    def __init__(self, runner, enabled, *, bounce=None, busy=None, quit_app=None,
                 clock=time.monotonic, min_uptime=MIN_UPTIME_S, settle=None):
        self.runner, self.enabled = runner, enabled
        self._bounce, self._busy, self._quit = bounce, busy, quit_app
        self._settle = settle
        self._cycle = threading.Lock()
        self._restarting = False
        self._clock, self._min_uptime = clock, min_uptime
        self._started = clock()

    def snapshot(self):
        result = dict(self.runner.snapshot())
        if self._restarting:
            result.update(state="restarting", message="Restarting for the verified update.", can_update=False)
        elif not self.enabled():
            result.update(state="paused", message="Enable automatic installed updates in Settings.",
                          can_update=False, target_version=None, candidate_label=None, behind=0)
        elif result.get("state") == "available":
            result.update(state="deferred", message="Installs automatically when playback and transfers are idle.",
                          can_update=False)
        return result

    def check(self):
        if not self._cycle.acquire(blocking=False):
            return self.snapshot()
        try:
            if self.enabled() and not self._restarting:
                self.runner.check()
                if self.runner.snapshot().get("state") == "available":
                    if self._settle is None:
                        self._try_bounce()
                    else:
                        tip = self.runner.tip
                        if tip and self.enabled():
                            try:
                                result = self._settle(tip)
                            except Exception:  # noqa: BLE001 - uncertain is never permission to bounce
                                result = False
                            if result is None:
                                self._try_bounce()
            return self.snapshot()
        finally:
            self._cycle.release()

    def _try_bounce(self):
        if self._bounce is None or self._busy is None or self._quit is None:
            return
        if self._clock() - self._started < self._min_uptime:
            return  # too soon after this service started; a later check retries
        if not update_admission.shared.reserve(self._busy):
            return
        try:
            tip = self.runner.tip
            if self.enabled() and tip and self._bounce(tip):
                self._restarting = True
                self._quit()
                return  # admission remains closed until process exit
        except Exception:  # noqa: BLE001 - do not force an unsafe or failed bounce
            self._restarting = False
        update_admission.shared.release()

    def apply(self, *, confirmed=False):
        return {"ok": False, "message": "The persistent service updates automatically when idle."}


class IdleDaemonRunner:
    """Installed updates only: never interrupt or promise handoff of an active cast."""

    def __init__(self, runner):
        self.runner = runner

    @property
    def service_owned(self):
        return getattr(self.runner, "service_owned", False)

    def snapshot(self):
        return self.runner.snapshot()

    def check(self):
        return self.runner.check()

    def apply(self, *, confirmed=False):
        result = self.runner.apply(confirmed=False)
        if result.get("needs_confirmation"):
            return {"ok": False, "message": "Playback is active, or a download is in progress. Update after it finishes."}
        return result


def room_transfers_active(server) -> bool:
    """A link download, mesh copy or browser upload is still in flight on this room.

    A restart for an update loses it: the job journal marks it interrupted and the
    staging directory is removed, so the guest's download vanishes (#588)."""
    jobs = getattr(server, "link_jobs", None)
    if jobs is not None and any(row.get("stage") not in link_acquisition.TERMINAL
                                for row in jobs.snapshot()):
        return True
    uploads = getattr(server, "uploads", None)
    if uploads is None:
        return False
    if uploads.transfers_active():
        return True
    pending = getattr(uploads, "room_transfers", None)
    return bool(pending is not None and pending())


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
    else:
        def busy():
            return owner.update_busy() or room_transfers_active(hosted.server)

        def quit_when_idle():
            if room_transfers_active(hosted.server) or not owner.reserve_idle_update_shutdown():
                raise RuntimeError("Playback started or owner is busy")
            stop.set()

        runner = IdleDaemonRunner((build or build_runner)(
            cfg, root=root, busy=busy, quit_app=quit_when_idle, idle_only=True,
            transfers_active=lambda: room_transfers_active(hosted.server)))
    hosted.server.update_runner = runner
