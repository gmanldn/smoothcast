"""The daemon's exit through ``lifecycle_core.shutdown`` (#2007, #3070, #3126). GTK-free.

``ShutdownHost`` is the window-shaped host ``lifecycle_core.shutdown`` sequences,
over the windowless ``HeadlessOwner``: its live cast is ``CastSession`` (always a
transcode through the bound ``ReceiverPort``), the saved state is the queue
checkpoint, and the coordinator is ``sc_core``. Owner rulings: a signal
(SIGTERM/SIGINT) stops a live cast cleanly without asking; any other close asks
the ``confirm`` port, which by default never agrees, so a live cast is never
stopped without consent. The portal, MPRIS and the local API are closed by the
daemon after this plan (they own their sockets).
"""
from __future__ import annotations

import sys
import threading

import config_persistence
import lifecycle_core
import shutdown_plan
from headless_owner import OWNER_ID

STOP_WAIT = 5.0  # the receiver STOP and encoder teardown must finish before exit


def _log(message: str) -> None:
    print(f"smoothcast: {message}", file=sys.stderr)


class CastSession:
    """``lifecycle_core``'s view of the owner's cast (mode, ``active``, ``stop``)."""

    mode = "transcode"  # CastReceiverPort always plays through the HLS transcode

    def __init__(self, owner) -> None:
        self.owner = owner
        self.stopped = threading.Event()

    def active(self) -> bool:
        playback = self.owner.room.snapshot()["playback"]
        return playback["owner"] == OWNER_ID and playback["status"] != "idle"

    def stop(self, _device=None) -> None:
        try:
            reply = self.owner.handle("stop", {})
            if not reply.get("accepted"):
                _log(f"Receiver stop at exit was refused: {reply.get('reason')}")
        finally:
            self.stopped.set()


class ShutdownHost:
    """Attribute contract of ``lifecycle_core.shutdown`` for the windowless core."""

    _dlna_cancel = None
    _cast_status_watch = None
    _closing_hold = False

    def __init__(self, owner, *, save_state, stop_core) -> None:
        self.owner = owner
        self.session = CastSession(owner) if owner.has_receiver else None
        self.cfg = {"keep_streaming": False}  # the daemon owns the cast; nothing outlives it
        self._cast_starting = False  # play is accepted at once; a LOAD in flight is a live cast
        self._closing = False
        self._shutdown_refused = ""
        self._save_state = save_state
        self._stop_core = stop_core
        self._plan = shutdown_plan.ShutdownPlan(log=_log)
        # portal_host_core.finish_shutdown reads the plan from this slot: the clean-exit
        # record must report the steps this exit actually ran.
        self._shutdown_plan_obj = self._plan

    def _shutdown_plan(self):
        return self._plan

    def _stop_sc_core(self) -> None:
        self._stop_core()

    def _device(self) -> str:
        return getattr(getattr(self.owner, "_port", None), "name", "") or ""

    # Window-only steps: nothing to do without a window.
    def _stop_ui_timers(self) -> None: ...
    def _cancel_queue_prewarm(self) -> None: ...
    def _stop_portal(self) -> None: ...  # the daemon closes portal/MPRIS/API after the plan
    def _stop_house_services(self) -> None: ...
    def _stop_monitor(self) -> None: ...
    def _unload_local_video(self) -> None: ...

    def _finish_shutdown(self) -> None:
        """Record this exit as clean in the ShutdownLedger, as the desktop does (#465)."""
        import portal_host_core
        portal_host_core.finish_shutdown(self)


def shutdown(owner, *, save_state, stop_core, reason: str = "signal",
             confirm=lifecycle_core.deny_confirm) -> ShutdownHost:
    """Run the ordered exit; with ``reason='signal'`` a live cast is stopped and awaited."""
    host = ShutdownHost(owner, save_state=save_state, stop_core=stop_core)
    session = host.session
    try:
        lifecycle_core.shutdown(host, lifecycle_core.ShutdownPorts(
            confirm=confirm, save_config=lambda _cfg: save_state(),
            # Web settings go through the debounced writer (headless_portal); flush it
            # in the ordered exit like every other host, not only at portal close.
            flush_config=config_persistence.flush_config,
            bounce_granted=lambda: False, bounce_pending=lambda: False), reason=reason)
    except Exception as exc:  # noqa: BLE001 - the daemon's own teardown must still run
        _log(f"Shutdown sequence failed: {type(exc).__name__}: {exc}")
        if reason == "signal":
            save_state()
        return host
    if session is not None and host.session is None and not session.stopped.wait(STOP_WAIT):
        _log("Receiver stop at exit did not finish in time")
    return host
