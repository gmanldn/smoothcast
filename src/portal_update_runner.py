"""GTK-free construction of the one-click update runner (#711, #2007).

Moved unchanged from ``cast_portal_host._attach_update_runner`` so a headless
owner can attach the same runner to the portal server without a window: the
caller injects the checkout/installation ``root``, a ``busy`` probe and a
``quit_app`` callback instead of the runner reaching into a ``MainWindow``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import settings
import update_action


def build_runner(cfg: dict, *, root: Path, busy: Callable[[], bool],
                 quit_app: Callable[[], None]):
    """Pick the frozen, installed or checkout updater for *root*."""
    channel = settings.UpdateSettings.from_config(cfg).channel
    import os
    import paths
    import restart_intent
    import version
    import update_managed
    intent = (lambda: restart_intent.write(paths.cache_dir(), os.getpid()),
              lambda: restart_intent.clear(paths.cache_dir()))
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
                "managed_fetch", "managed_probe", "managed_source", "managed_startup", "native_runtime")
            import update_installed
            install_location = update_managed._load_setup_module(root / "setup", "install_location")
            # A loaded release directory is immutable. The scheduler and
            # manual update must lock and activate the same installation.
            install_root = version.installation_root(root)
            stage_root = paths.cache_dir() / "staged-develop"
            return update_installed.InstalledRunner(
                install_root, stage_root=stage_root,
                channel=channel,
                installed_rev=lambda _root: version.RUNNING_REVISION,
                latest=lambda: auto_update.update_tip(install_root, stage_root, version.RUNNING_REVISION),
                stage=auto_update.stage_installed, busy=busy, intent=intent, quit_app=quit_app,
                transaction=lambda: install_location.update_lock(install_root),
                outcome_path=paths.state_dir() / "last-manual-update.json",
                preserve=lambda: auto_update.qualified_handoff(install_root),
                qualified=lambda tip: auto_update.update_eligible(install_root, tip),
                preflight=lambda tip: (
                    auto_update.validate_staged(stage_root / tip[:12], tip, version.RUNNING_REVISION)
                    and auto_update.health_probe(stage_root / tip[:12], installed=install_root)),
                spawn_apply=lambda tip, pid: update_installed.spawn_apply(
                    install_root, tip, pid, code_root=root))
        except Exception:  # noqa: BLE001 - failed installed bootstrap must not fall back to checkout mutation
            return update_action.UnavailableRunner(
                channel, "The installed update service is unavailable. Reopen SmoothCast or repair the installation.")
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

