"""The house's single address: ``smoothcast.local`` (issue #419).

Only the primary node claims the name; when the primary changes the new one
registers it and the old one lets go, so one stable address keeps working as
computers sleep and wake. On a name conflict (another device already owns it)
the node falls back to ``smoothcast-2.local`` ... ``smoothcast-5.local``.
Registration is best effort and never raises.
"""
from __future__ import annotations

import socket
import threading
from typing import Any, Callable

import error_log
import lan_guard
import superquiz_name

SERVICE_TYPE = "_http._tcp.local."
MAX_ALTERNATES = 5
REDIRECT_RETRY_S = 2.0
REDIRECT_MAX_RETRY_S = 30.0


def candidate_names(base: str = lan_guard.ENTRY_NAME) -> list[str]:
    """``smoothcast.local`` first, then deterministic numbered alternatives."""
    stem = base[:-len(".local")] if base.endswith(".local") else base
    return [base] + [f"{stem}-{n}.local" for n in range(2, MAX_ALTERNATES + 1)]


class EntryName:
    def __init__(self, bind_ip: str, port: int, *,
                 zeroconf_factory: Callable[[str], object] | None = None,
                 info_factory: Callable[..., object] | None = None,
                 redirect_factory: Callable[..., object] | None = None,
                 superquiz: superquiz_name.SuperQuizName | None = None) -> None:
        self.bind_ip, self.port = bind_ip, port
        self._zc_factory = zeroconf_factory
        self._info_factory = info_factory
        self._redirect_factory = redirect_factory
        self._redirect: Any = None
        self._superquiz = superquiz
        self._make_info: Callable[..., object] | None = None
        self._retry_scope: Any = None
        self._primary = False
        self._claim_failure: str | None = None
        self._zc: object | None = None
        self._info: object | None = None
        self._lock = threading.Lock()
        self._queue_lock = threading.Lock()   # never held across mDNS I/O, unlike _lock
        self._wanted: bool | None = None      # latest role asked for by follow()
        self._following = False               # a follow() worker owns the queue
        self.name: str | None = None          # the name currently held, if any

    # -- public -----------------------------------------------------------
    def apply(self, is_primary: bool) -> None:
        """Claim the name when primary, release it otherwise."""
        with self._lock:
            self._primary = is_primary
            if is_primary:
                if self.name is None:
                    self._claim()
                # A failed name claim needs a retry just as much as a failed
                # port-80 bind. Do not require successful initial discovery.
                if self._zc_factory is None and self._info_factory is None:
                    self._start_redirect_retry()
            else:
                self._release()

    def follow(self, is_primary: bool) -> None:
        """Ask for the role without blocking: registration and release do network I/O.

        A mesh control-loop callback must not wait on mDNS (seconds on a bad network),
        so one ordered worker applies the latest request; intermediate flips collapse.
        """
        import task_runtime
        with self._queue_lock:
            self._wanted = is_primary
            if self._following:
                return
            self._following = True
        runtime = task_runtime.shared()

        def drain(_scope) -> None:
            while True:
                with self._queue_lock:
                    wanted, self._wanted = self._wanted, None
                    if wanted is None:
                        self._following = False
                        return
                self.apply(wanted)

        try:
            started = runtime.spawn_daemon("entry-follow", runtime.scope(), drain,
                                           thread_name="smoothcast-entry-follow",
                                           run_after_cancel=True)
        except (OSError, RuntimeError):
            started = None
        if started is None:
            with self._queue_lock:
                wanted, self._wanted = self._wanted, None
                self._following = False
            if wanted is not None:
                self.apply(wanted)

    def close(self) -> None:
        self.begin_close()()

    def begin_close(self) -> Callable[[], None]:
        """Send the name's goodbye now; return the blocking rest of the close.

        ``zeroconf.close`` waits out the spaced goodbye packets (about 250 ms), so
        a caller closing several instances runs the returned call alongside them.
        """
        with self._queue_lock:
            self._wanted = None
        with self._lock:
            self._primary = False
            return self._withdraw()

    @property
    def url(self) -> str | None:
        if not self.name:
            return None
        if self.port == 80 or getattr(self._redirect, "active", False):
            return f"http://{self.name}/"
        return f"http://{self.name}:{self.port}/"

    # -- internals --------------------------------------------------------
    def _factories(self) -> tuple[Callable[[str], object], Callable[..., object]] | None:
        if self._zc_factory is not None and self._info_factory is not None:
            return self._zc_factory, self._info_factory
        try:
            from zeroconf import ServiceInfo, Zeroconf
        except ImportError:
            return None
        # Only the real network path looks names up: injected fakes never do.
        if self._superquiz is None:
            self._superquiz = superquiz_name.SuperQuizName(self.bind_ip, self.port)
        return (lambda ip: Zeroconf(interfaces=[ip]), ServiceInfo)

    def _report_claim_failure(self, reason: str, message: str) -> None:
        # One diagnostic per failure transition, not a new error every retry.
        # No hostnames, IPs or exception details in exported reason codes.
        if self._claim_failure != reason:
            self._claim_failure = reason
            error_log.log(message, code=f"entry.mdns.{reason}")

    def _claim(self) -> None:
        if not self._primary or self.name is not None:
            return
        factories = self._factories()
        if factories is None:
            self._report_claim_failure("unavailable", "mDNS discovery dependency unavailable")
            return
        make_zc, make_info = factories
        try:
            zeroconf = make_zc(self.bind_ip)
        except Exception:  # noqa: BLE001 - keep numeric fallback on discovery failure
            self._report_claim_failure("init_failed", "mDNS discovery could not initialise")
            return
        for name in candidate_names():
            try:
                info = make_info(
                    SERVICE_TYPE, f"SmoothCast house ({name}).{SERVICE_TYPE}",
                    addresses=[socket.inet_aton(self.bind_ip)], port=self.port,
                    properties={"path": "/", "entry": name}, server=f"{name}.")
                zeroconf.register_service(info)             # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 - name taken or refused: try the next candidate
                continue                                    # taken or refused: try the next name
            self._zc, self._info, self.name = zeroconf, info, name
            self._make_info = make_info
            self._claim_failure = None
            self._try_redirect()
            return
        self._report_claim_failure("registration_failed", "No SmoothCast mDNS entry name could be registered")
        try:
            zeroconf.close()                                # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - best-effort close of a registration that failed
            error_log.log("Entry name zeroconf close failed", exc_info=True,
                          code="discovery.cleanup_failed")

    def _try_redirect(self) -> None:
        """Called under the name lock; never bind without the current lease."""
        if not self._primary or not self.name or self.port == 80 or getattr(self._redirect, "active", False):
            return
        factory = self._redirect_factory
        if factory is None:
            if self._zc_factory is not None or self._info_factory is not None:
                return
            import entry_redirect
            factory = entry_redirect.start
        old, self._redirect = self._redirect, None
        if old is not None:
            try:
                old.close()
            except (OSError, RuntimeError):
                error_log.log_throttled("entry.redirect.close", "Inactive LAN redirect could not close",
                                        code="discovery.cleanup_failed")
                return
        try:
            self._redirect = factory(self.bind_ip, self.name, self.port)
        except (OSError, RuntimeError, ValueError):
            self._redirect = None  # explicit room port remains usable

    def _claim_superquiz(self) -> None:
        """Called under the name lock. Off the start-up path: the lookup waits on the LAN."""
        if self._primary and self._zc is not None and self._superquiz is not None:
            self._superquiz.claim(self._zc, self._make_info)    # type: ignore[arg-type]

    def _retry_finished(self) -> bool:
        """A port-80 portal needs no redirect, only its names."""
        return (self.name is not None and self.port == 80
                and (self._superquiz is None or self._superquiz.claimed))

    def _start_redirect_retry(self) -> None:
        if not self._primary or self._retry_scope is not None:
            return
        if self._retry_finished():
            return
        import task_runtime
        runtime = task_runtime.shared()
        scope = runtime.scope()
        self._retry_scope = scope

        def retry(active_scope):
            delay = REDIRECT_RETRY_S
            while not active_scope.wait(delay):
                with self._lock:
                    # Cancellation and lease identity fence a stale worker after
                    # release/reacquisition, even if it was waiting for the lock.
                    if (active_scope.cancelled or self._retry_scope is not active_scope
                            or not self._primary):
                        return
                    if self.name is None:
                        self._claim()
                    else:
                        self._try_redirect()
                    self._claim_superquiz()
                    if self._retry_finished():
                        self._retry_scope = None
                        return
                    healthy = bool(self.name and getattr(self._redirect, "active", False))
                    delay = REDIRECT_RETRY_S if healthy else min(REDIRECT_MAX_RETRY_S, delay * 2)

        try:
            thread = runtime.spawn_daemon("entry-redirect-retry", scope, retry)
        except (OSError, RuntimeError):
            thread = None
        if thread is None:
            scope.cancel()
            self._retry_scope = None

    def _release(self) -> None:
        self._withdraw()()

    def _withdraw(self) -> Callable[[], None]:
        """Called under the name lock: unregister, and hand back the blocking cleanup."""
        scope, self._retry_scope = self._retry_scope, None
        if scope is not None:
            scope.cancel()
        redirect, self._redirect = self._redirect, None
        zeroconf, info = self._zc, self._info
        self._zc = self._info = None
        self.name = None
        self._claim_failure = None
        if self._superquiz is not None:
            self._superquiz.withdraw(zeroconf)
        try:
            if zeroconf is not None and info is not None:
                zeroconf.unregister_service(info)           # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - best-effort unregister during shutdown
            error_log.log("Entry name unregister failed", exc_info=True,
                          code="discovery.cleanup_failed")

        def finish() -> None:
            if redirect is not None:
                try:
                    redirect.close()
                except (OSError, RuntimeError):
                    error_log.log("Entry redirect close failed", exc_info=True,
                                  code="discovery.cleanup_failed")
            if zeroconf is None:
                return
            try:
                zeroconf.close()                            # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 - best-effort close during shutdown
                error_log.log("Entry name zeroconf close failed", exc_info=True,
                              code="discovery.cleanup_failed")

        return finish
