"""Application lifecycle helpers for CastControlApp.

Activation readiness, GLib guard wrappers, the MPRIS sampler and the runtime
notices were extracted from ``cast_control.py`` unchanged so that module stays
within its INV-011 read budget; the methods run on the same ``CastControlApp``
instance.
"""
from __future__ import annotations

import os
import pathlib
import signal
import sys
from typing import Protocol

import demo_mode
import error_banner_ui
import error_log
import paths
import store
import version
import web_launch


def _sample_developer_commands() -> None:
    """Per-drain command-trace sampler for the activity recorder (#2173).

    Lives here, not in install_store, so install_store never imports the
    diagnostics that read its metadata. Gated on enrolment inside persist().
    """
    import developer_command_telemetry
    import install_store

    developer_command_telemetry.persist(install_store.database_path())

class _StaleRuntimeWindow(Protocol):
    """Window capabilities used by the stale-build notice, without importing the app."""

    _closing: bool
    _installed_version_stale: bool
    update_notice: str | None

    def _update_header_subtitle(self) -> None: ...
    def _console(self, message: str) -> None: ...
    def toast(self, message: str, *, error: bool = False) -> None: ...


class AppLifecycleMixin:
    def run(self, argv: list[str]) -> int:
        if os.name != "posix":
            return super().run(argv)

        from gi.repository import GLib

        interrupted = False

        def interrupt() -> bool:
            nonlocal interrupted
            if not interrupted:
                interrupted = True
                window = self.window
                if window is None:
                    self.quit()
                elif not window._closing:
                    window.close()
            return GLib.SOURCE_CONTINUE  # Let an in-progress close finish on repeated Ctrl+C.

        # Dispatch close on the GTK thread through the same cleanup as window Quit.
        source = GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, interrupt)
        try:
            result = super().run(argv)
            return result or (130 if interrupted else 0)
        finally:
            GLib.source_remove(source)

    def _failure_notice_available(self) -> bool:
        window = self.window
        return bool(window is not None and not window._closing and not self.fatal
                    and hasattr(window, "toasts"))
    def _present_unexpected_failure(self, failure) -> None:
        window = self.window
        if not self._failure_notice_available() or window is None:
            return
        error_banner_ui.present(window, failure, timeout=8)
    def _guard_glib(self, callback):
        bridge = self._failure_bridge
        return bridge.guard_glib(callback) if bridge is not None else callback
    def _mpris_tick(self) -> bool:
        """Push a fresh MPRIS2 snapshot; cheap when nothing changed (#266)."""
        if self._mpris is not None:
            self._mpris.refresh()
        return True
    def _show_launch_window(self, window) -> None:
        """Present per the launch intent (#2100): show, minimise, or leave as is."""
        mode = self._launch_window_mode
        self._launch_window_mode = "show"  # one-shot: a later user launch presents
        if mode == "keep":
            return
        if mode == "web" and (self.selftest or demo_mode.active()):
            mode = "show"  # tests and demo never open a browser
        if mode == "web" and not window.get_visible():
            self._open_web_ui_when_ready(window)
            return
        window.present(minimised=(mode == "minimise"))
        if mode == "minimise":
            # A minimised window may never map or paint, and the updater settles
            # a relaunch on this receipt, so do not wait for a first frame.
            self._publish_live_build()

    def _open_web_ui_when_ready(self, window, waited: float = 0.0) -> None:
        """Web-first launch (#2007): open the browser once the portal is bound.

        The unpresented window still owns receivers and the portal. If the
        portal does not come up in time, fall back to the native window.
        """
        # Nothing paints, so acknowledge the build now (as a minimised launch does).
        if waited == 0.0:
            self._publish_live_build()
        url = web_launch.host_url(getattr(window, "_portal", None))
        if url is not None:
            web_launch.open_web_ui(url)
            return
        if waited >= web_launch.GIVE_UP_S:
            error_log.log("Web UI unavailable; showing the native window",
                          code="app.web_ui_unavailable")
            window.present()
            return
        from gi.repository import GLib

        step = web_launch.POLL_MS / 1000
        GLib.timeout_add(web_launch.POLL_MS, self._guard_glib(
            lambda: (self._open_web_ui_when_ready(window, waited + step), False)[1]))

    def _publish_live_build(self) -> None:
        """Publish this primary's loaded commit for the updater (idempotent)."""
        if not sys.platform.startswith("linux") or self.selftest or demo_mode.active():
            return
        # A managed generation runs from releases/<sha>; its identity is bound
        # to the installation, matching how the updater looks it up.
        if not version.publish_live_revision(
                paths.cache_dir(),
                root=version.installation_root(pathlib.Path(__file__).resolve().parents[1]),
                revision=self._run_revision):
            error_log.log("Could not publish running build identity",
                          code="app.build_identity_unpublished")

    def _publish_activation_ready(self) -> None:
        """Tell a waiting launcher which commit is live."""
        path = os.environ.get("SMOOTHCAST_ACTIVATION_READY")
        commit = version.RUNNING_REVISION
        if not path or not commit:
            return
        try:
            # Exact ASCII commit, not JSON state: Store framing would make
            # acknowledgement fail, so use the shared byte-exact atomic write.
            store.replace_bytes(path, commit.encode("ascii"))
        except (OSError, UnicodeError):
            return
        self._record_activation_success(commit)

    def _record_activation_success(self, commit: str) -> None:
        """Record a confirmed switch off-thread; diagnostics never block or fail it."""
        try:
            import install_store
            import task_runtime
        except Exception:  # noqa: BLE001 - diagnostics are optional
            return

        def work(_scope) -> None:
            try:
                # The launch already recorded application_start; only ensure the store (#2351).
                install_store.initialize(record_start=False)
                install_store.start_activity_recorder(after_drain=_sample_developer_commands)
                install_store.record_successful_activation(build_revision=commit)
            except Exception as exc:  # noqa: BLE001 - a failed store must not undo activation
                print(f"Install state activation record unavailable: {exc}", file=sys.stderr)

        try:
            runtime = task_runtime.shared()
            runtime.submit("disk", runtime.scope(deadline=300.0), work)
        except Exception:  # noqa: BLE001 - scheduling diagnostics is best-effort
            pass
    def _restart_mpris(self) -> None:
        """Re-publish MPRIS2 after a bounce; best-effort like the first start."""
        window = self.window
        current, self._mpris = self._mpris, None
        if current is not None:
            try:
                current.close()
            except Exception:  # noqa: BLE001 - best-effort close during shutdown
                pass
        if window is not None:
            import mpris
            self._mpris = mpris.start(window)
    def _present_update_notice(self, notice: str) -> bool:
        window = self.window
        if window is not None and not window._closing:
            # A remote candidate cannot replace the higher-priority warning
            # that this process is already using an older installed generation.
            if not getattr(window, "_installed_version_stale", False):
                window.update_notice = notice
                window._update_header_subtitle()
            window._console(notice)
            window.toast(notice)
        return False


    def _show_stale_runtime_notice(self, window: _StaleRuntimeWindow) -> None:
        """Do not misrepresent an updated checkout as a restarted process.

        Running Python modules remain from this launch; an on-disk version
        change is only effective after an orderly quit and relaunch.
        """
        if window._closing:
            return
        repo = pathlib.Path(__file__).resolve().parents[1]
        disk = version.read_checkout_version(repo / "src" / "version.py")
        disk_revision = version.read_checkout_revision(repo)
        # The installed copy can remain unchanged after a pull in its source checkout.
        source = version.registered_checkout(repo)
        if source is not None:
            candidate = version.read_checkout_version(source / "src" / "version.py")
            candidate_revision = version.read_checkout_revision(source)
            if (candidate is not None and disk is not None and candidate_revision
                    and tuple(map(int, candidate.split("."))) > tuple(map(int, disk.split(".")))):
                disk, disk_revision = candidate, candidate_revision
        stale_version = disk is not None and disk != version.__version__
        stale_revision = (self._run_revision is not None
                          and disk_revision is not None
                          and disk_revision != self._run_revision)
        if not (stale_version or stale_revision):
            # A checkout can be rolled back while this process remains alive.
            # Do not keep a false restart warning after both identities match.
            self._noticed_runtime_key = None
            if getattr(window, "_installed_version_stale", False):
                window._installed_version_stale = False
                window.update_notice = None
                window._update_header_subtitle()
            return
        key = (disk if stale_version else None,
               disk_revision if stale_revision else None)
        if key == self._noticed_runtime_key and getattr(
                window, "_installed_version_stale", False):
            return
        self._noticed_runtime_key = key
        if stale_version:
            notice = (f"Available local SmoothCast v{disk}; running v{version.__version__}. "
                      "Finish playback, then quit and reopen to apply the available build.")
        else:
            notice = (f"Installed build updated to {disk_revision[:8]}; this SmoothCast "
                      f"process started at {self._run_revision[:8]}. Finish playback, "
                      "then quit and reopen to load the new code.")
        window._installed_version_stale = True
        window.update_notice = notice
        window._update_header_subtitle()
        window.toast(notice, error=True)
