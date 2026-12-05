"""GTK-free construction of the one-click update runner (#711, #2007).

Moved unchanged from ``cast_portal_host._attach_update_runner`` so a headless
owner can attach the same runner to the portal server without a window: the
caller injects the checkout/installation ``root``, a ``busy`` probe and a
``quit_app`` callback instead of the runner reaching into a ``MainWindow``.
"""
from __future__ import annotations

from pathlib import Path
import threading
from typing import Callable

import link_acquisition
import settings
import update_action
from portal_persistent_update import PersistentStageRunner as PersistentStageRunner
import update_admission
from update_runner_wrappers import IdleDaemonRunner, RetryableInitRunner  # noqa: F401 - re-exported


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
                 quit_app: Callable[[], None], idle_only: bool = False):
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
                classify_scope=lambda tip: auto_update.scope_for_stage(install_root, stage_root / tip[:12]),
                spawn_apply=lambda tip, pid: update_installed.spawn_apply(
                    install_root, tip, pid, code_root=root))
            if persistent:
                def restart_required(tip):
                    return auto_update.service_restart_proof(install_root, stage_root / tip[:12], tip)

                return PersistentStageRunner(
                    runner, lambda: auto_update.setting_enabled(install_root),
                    bounce=lambda tip: auto_update.claim_service_bounce(install_root, stage_root, tip),
                    prepare=lambda tip: auto_update.prepare_service_candidate(install_root, stage_root, tip),
                    baseline=lambda: auto_update.selected_revision(install_root),
                    settle=lambda tip: auto_update.settle_generation(
                        install_root, stage_root / tip[:12], tip, service_owner=True),
                    busy=busy, quit_app=quit_app, restart_required=restart_required)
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
                cfg, root=root, busy=busy, quit_app=quit_app, idle_only=idle_only),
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
                 clock=time.monotonic, min_uptime=MIN_UPTIME_S, prepare=None, settle=None, baseline=None,
                 restart_required=None):
        self.runner, self.enabled = runner, enabled
        self._bounce, self._busy, self._quit = bounce, busy, quit_app
        # Staging, verification and the release export run here, while the previous
        # generation still serves, so the restart window only switches (#4070).
        self._prepare, self._prepared, self._baseline = prepare, None, baseline
        self._settle, self._advance_lock = settle, threading.Lock()
        self._restart_required = restart_required
        # A click during a cast arms the restart for when casting stops (#3987).
        self._restarting = self._armed = False
        self._clock, self._min_uptime = clock, min_uptime
        self._started, self._refuse = clock(), update_admission.RefusalLog(clock)  # last refusal (#4081)

    def _casting(self) -> bool:
        """Playback, a transfer or a watched session is live; an unreadable probe counts as busy."""
        if self._busy is None:
            return False
        try:
            return self._busy() is not False
        except Exception:  # noqa: BLE001 - never report idle when unsure
            return True

    def snapshot(self):
        result = dict(self.runner.snapshot())
        # The supervisor activates a stage only across a service bounce, so
        # only an explicit "none" scope means it can apply without one (#3987).
        needs_restart = result.get("restart_scope") != "none"
        if self._restarting:
            result.update(state="restarting", message="Restarting for the verified update.", can_update=False,
                          needs_restart=True, casting=False)
        elif not self.enabled():
            result.update(state="paused", message="Enable automatic installed updates in Settings.",
                          can_update=False, target_version=None, candidate_label=None, behind=0,
                          needs_restart=False, casting=False)
        elif result.get("state") == "available":
            casting = self._casting()
            result.update(state="deferred", can_update=False, needs_restart=needs_restart, casting=casting,
                          restart_armed=self._armed, bounce_blocked=self._refuse.reason,
                          prepare_blocked=update_admission.prepare_refusal.reason,
                          auto_restart=(self._bounce is not None and self._busy is not None
                                        and self._quit is not None),
                          message=("Restarts when casting and transfers finish; casting is never interrupted."
                                   if casting else "Restarts automatically in a moment."))
        else:
            result.update(needs_restart=False, casting=False)
        return result

    def check(self):
        if not self._advance_lock.acquire(blocking=False):
            return self.snapshot()
        try:
            if self.enabled() and not self._restarting:
                self.runner.check()
                self._advance()
            return self.snapshot()
        finally:
            self._advance_lock.release()

    def _ready_tip(self, tip) -> bool:
        return (bool(tip) and self.enabled() and not self._restarting
                and self.runner.snapshot().get("state") == "available"
                and self.runner.tip == tip)

    def _advance(self) -> bool:
        """With the operation lock held, settle or bounce the same candidate."""
        tip = getattr(self.runner, "tip", None)
        if not self._ready_tip(tip):
            return False
        try:
            if self._settle is not None and self._settle(tip) is True:
                return True
            if not self._ready_tip(tip):
                return self._refuse("candidate_changed")
            if self.runner.snapshot().get("restart_scope") == "none":
                return self._refuse("settlement_pending")
            proof_key = update_admission.prepared_key(tip, self._baseline)
            if self._restart_required is not None and self._restart_required(tip) is not True:
                return self._refuse("restart_unproven")
        except Exception as exc:  # noqa: BLE001 - failed proof cannot authorise restart
            update_admission.log_failure("update_settle", exc)
            return self._refuse("restart_unproven")
        self._try_bounce(tip, proof_key)
        return False

    def _prepare_ahead(self, tip) -> bool:
        """Run the pre-bounce work once per candidate and baseline; never while casting, never raising."""
        key = update_admission.prepared_key(tip, self._baseline)
        if self._prepare is None or self._prepared == key:
            return True
        if not tip or self._casting():  # idle-only: preparation must not compete with playback
            return self._refuse("no_candidate" if not tip else "prepare_busy")
        try:
            if self._prepare(tip) is True:
                self._prepared = key
                return True
        except Exception as exc:  # noqa: BLE001 - an unprepared candidate is simply not bounced
            update_admission.log_failure("update_prepare", exc)
        return self._refuse("prepare_refused")

    def _preparation_current(self, tip, proof_key) -> bool:
        return (self._ready_tip(tip)
                and proof_key == update_admission.prepared_key(tip, self._baseline)
                and (self._prepare is None or self._prepared == proof_key))

    def _try_bounce(self, tip, proof_key):
        if self._bounce is None or self._busy is None or self._quit is None:
            return self._refuse("not_wired")
        if (not self._ready_tip(tip)
                or proof_key != update_admission.prepared_key(tip, self._baseline)):
            return self._refuse("candidate_changed")
        if not self._prepare_ahead(tip):
            return
        if not self._preparation_current(tip, proof_key):
            return self._refuse("preparation_stale")
        if self._clock() - self._started < self._min_uptime:
            return self._refuse("uptime")
        if not update_admission.shared.reserve(self._casting):
            return self._refuse("admission_busy")
        try:
            if self._casting() or not self._preparation_current(tip, proof_key):
                return self._refuse("admission_changed")
            if not self._bounce(tip):
                return self._refuse("claim_refused")
            self._refuse.reason, self._restarting = None, True
            self._quit()
        except Exception:  # noqa: BLE001 - do not force an unsafe or failed bounce
            self._restarting = False
            return self._refuse("bounce_error")
        finally:
            if not self._restarting:
                update_admission.shared.release()

    def apply(self, *, confirmed=False):
        """A click asks for the same gated bounce now; it never overrides a live cast (#3987, #3989)."""
        if not self._advance_lock.acquire(blocking=False):
            return {"ok": True, "restarted": False, "message": "Update check already in progress."}
        try:
            ready = self.enabled() and self.runner.snapshot().get("state") == "available"
            if ready and not self._restarting and self._advance():
                return {"ok": True, "restarted": False, "message": "Update applied without restarting."}
            if self._restarting:
                return {"ok": True, "restarted": True, "message": "Restarting SmoothCast for the update…"}
            # While casting is still in-process (#3989 open) a click never bounces the
            # daemon: it arms the restart, which the next idle check performs.
            if not ready:
                return {"ok": False, "restarted": False, "message": "No prepared update is waiting for a restart."}
            self._armed = True
            return {"ok": True, "restarted": False, "armed": True,
                    "message": ("Restart armed: it happens automatically when casting stops."
                                if self._casting() else "Restart armed: it happens automatically in a moment.")}
        finally:
            self._advance_lock.release()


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
            # Another sender's cast may survive a core exit, but the live
            # WebUI/observation session would not. Do not bounce it speculatively.
            external = getattr(owner, "external", None)
            return (owner.update_busy() or (external is not None and external.active())
                    or room_transfers_active(hosted.server))

        def quit_when_idle():
            if busy() or not owner.reserve_idle_update_shutdown():
                raise RuntimeError("Playback started or owner is busy")
            stop.set()

        runner = IdleDaemonRunner((build or build_runner)(
            cfg, root=root, busy=busy, quit_app=quit_when_idle, idle_only=True))
    hosted.server.update_runner = runner
