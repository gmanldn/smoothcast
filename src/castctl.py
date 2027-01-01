"""Google Cast control boundary with catt and PyChromecast adapters."""
from __future__ import annotations

import command_trace

from concurrent.futures import Future
import inspect
import json
import pathlib
import re
import shutil
import math
import os
import subprocess
import sys
import threading
import time

import errors
import frozen_runtime
import paths
import task_runtime
from typing import Any, Callable, Protocol, cast, runtime_checkable

from cast_contract import (
    COMMAND_TIMEOUT_MESSAGE, NO_DEVICE_MESSAGE, CastError, Device, log_backend_failure,
    validate_manual_target,
)
from progress_model import ReceiverInfo


def _find_catt() -> str:
    """Locate the catt binary, preferring the running interpreter's own scripts.

    The launcher provisions catt inside the running interpreter's environment
    (``pip install -e .``), so that copy is the version setup verified. Search
    it before PATH, which may hold a conflicting, older ambient install.
    """
    scripts = pathlib.Path(sys.executable).parent
    for name in ("catt", "catt.exe"):
        candidate = scripts / name
        if candidate.is_file():
            return str(candidate)
    # 1. PATH (canonical: installed via `pip install -e .` / `pip install smoothcast`)
    found = shutil.which("catt")
    if found:
        return found
    # 2. pipx / user-local (Unix)
    for candidate in (
        paths.home() / ".local" / "bin" / "catt",
        paths.home() / ".local" / "share" / "pipx" / "venvs" / "catt" / "bin" / "catt",
    ):
        if candidate.is_file():
            return str(candidate)
    # 3. Windows user-local (Scripts directory)
    for candidate in (
        paths.home() / "AppData" / "Local" / "pipx" / "venvs" / "catt" / "Scripts" / "catt.exe",
        paths.home() / "AppData" / "Local" / "pipx" / "venvs" / "catt" / "Scripts" / "catt",
    ):
        if candidate.is_file():
            return str(candidate)
    return "catt"  # last resort — will fail with a clear error


CATT = _find_catt()
# No receiver is assumed on first run: a name the user may not own must never
# be commanded. The empty string means "nothing chosen yet" (issue #239).
DEFAULT_DEVICE = ""
def _run(args: list[str], timeout: float = 10) -> subprocess.CompletedProcess:
    return subprocess.run(
        catt_command(args), capture_output=True, text=True, timeout=timeout
    )


_cast_helper: Callable[[list[str]], list[str]] | None = None


def set_cast_helper(builder: Callable[[list[str]], list[str]] | None) -> None:
    """Route the raw ``catt ... cast`` subprocess through another helper (headless core, #2007)."""
    global _cast_helper
    _cast_helper = builder


def catt_command(args: list[str]) -> list[str]:
    # All catt invocations (including the encoder's raw cast subprocess) must
    # use the same receiver route. Keep the public/session identity unchanged.
    if len(args) >= 2 and args[0] == "-d" and isinstance(_backend, CattBackend):
        args = [args[0], _backend.receiver_route(args[1]), *args[2:]]
    if args and _cast_helper is not None and "cast" in args[:3]:
        return _cast_helper(args)
    if args and demo_mode.active() and "cast" in args[:3]:
        return [sys.executable, str(pathlib.Path(__file__).with_name("demo_cast_helper.py")), *args]
    return frozen_runtime.catt_command(str(CATT), args)


def _passive_cast_scan(timeout: float) -> list[Device]:
    """Discover advertisements without waiting for every receiver to connect."""
    from pychromecast.discovery import discover_chromecasts

    records, browser = discover_chromecasts(timeout=min(max(timeout, 0), 5.0))
    try:
        return sorted([
            Device(str(item.friendly_name or item.host), str(item.host),
                   int(item.port), str(item.model_name or ""),
                   str(item.manufacturer or ""), str(item.uuid or ""))
            for item in records
        ], key=lambda device: (device.name.casefold(), device.uuid))
    finally:
        browser.stop_discovery()


def _receiver_identity_at(host: str) -> str | None:
    """Bounded, read-only identity check; an address alone is not ownership."""
    from pychromecast.dial import get_device_info

    info = get_device_info(host, timeout=2.0)
    return str(info.uuid) if info is not None and info.uuid else None


def _catt_scan(timeout: float = 30) -> list[Device]:
    result = _run(["scan", "-j"], timeout=timeout)
    if result.returncode != 0:
        raise CastError((result.stderr or "device scan failed").strip())
    try:
        data = json.loads(result.stdout or "{}")
    except (ValueError, RecursionError):
        raise CastError("device scan returned invalid output") from None
    if not isinstance(data, dict):
        raise CastError("device scan returned an unexpected payload")
    devices = []
    for name, item in sorted(data.items()):
        if not isinstance(item, dict):
            continue
        try:
            port = int(item.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        devices.append(
            Device(
                name=str(name),
                host=str(item.get("host") or ""),
                port=port if 0 <= port <= 65535 else 0,
                model=str(item.get("model_name") or ""),
                manufacturer=str(item.get("manufacturer") or ""),
                uuid=str(item.get("uuid") or ""),
            )
        )
    return devices


def uniquely_named_device(uuid: str, devices: list[Device]) -> Device | None:
    """Return a discovered physical receiver only with unambiguous identity.

    A friendly name is mutable and may be shared by several TVs. Never
    silently migrate a saved target when its UUID or chosen name collides.
    Devices omitting UUID are deliberately excluded from auto-migration.
    """
    if not isinstance(uuid, str) or not uuid:
        return None
    matches = [d for d in devices if d.uuid == uuid and d.name]
    if len(matches) != 1:
        return None
    match = matches[0]
    return match if sum(d.name == match.name for d in devices) == 1 else None


def unique_discovered_host(name: str, devices: list[Device]) -> str | None:
    """Resolve a current mDNS host only when the friendly name is unique."""
    matches = [device for device in devices if device.name == name and device.host]
    return matches[0].host if len(matches) == 1 else None


_info_failures: dict[str, str] = {}
# A receiver that has just timed out will not answer seconds later, so paying a
# fresh 8 s helper attempt on the next poll is pure cost and log noise (#1872).
# Skip the helper for this long after a timeout; the kept-connection route is
# still tried, and any success clears the backoff immediately.
HELPER_BACKOFF_S = 20.0
_helper_backoff: dict[str, float] = {}
# Passive scan (3 s) + identity check (2 s) must fit before an inline retry.
REDISCOVERY_BUDGET = 5.0


def _helper_backoff_active(device: str, *, now: float | None = None) -> bool:
    deadline = _helper_backoff.get(device)
    if deadline is None:
        return False
    if (time.monotonic() if now is None else now) >= deadline:
        _helper_backoff.pop(device, None)
        return False
    return True


def _note_helper_timeout(device: str, *, now: float | None = None) -> None:
    _helper_backoff[device] = (time.monotonic() if now is None else now) + HELPER_BACKOFF_S


def _clear_helper_backoff(device: str) -> None:
    _helper_backoff.pop(device, None)


def last_info_failure(device: str) -> str:
    """Why the latest status read for ``device`` returned nothing ('' if it worked)."""
    return _info_failures.get(device, "")


_TIMEOUT_VALUE = re.compile(r" after [0-9.]+s\b")


def _info_failed(device: str, reason: str) -> None:
    # Log only when the kind of failure changes so a 40 s poll cannot flood
    # errors.log; callers use different timeouts, which must not count.
    previous = _info_failures.get(device)
    if previous is None or _TIMEOUT_VALUE.sub("", previous) != _TIMEOUT_VALUE.sub("", reason):
        log_backend_failure(f"Receiver status unavailable for {device!r}: {reason}")
    _info_failures[device] = reason


def _catt_info(device: str, timeout: float = 8) -> ReceiverInfo | None:
    """Full device/media status. None when offline or unreachable."""
    if not device.strip():
        return None
    try:
        result = _run(["-d", device, "info", "-j"], timeout=timeout)
    except subprocess.TimeoutExpired:
        _note_helper_timeout(device)
        _info_failed(device, f"status helper timed out after {timeout:g}s")
        return None
    except OSError as exc:
        _info_failed(device, f"status helper could not start: {exc}")
        return None
    if result.returncode != 0:
        tail = " ".join((result.stderr or result.stdout or "").split())[-160:]
        _info_failed(device, f"status helper exited {result.returncode}: {tail}")
        return None
    try:
        payload = json.loads(result.stdout or "{}")
    except (ValueError, RecursionError):
        _info_failed(device, "status helper returned unreadable output")
        return None
    if not isinstance(payload, dict) or not payload:
        _info_failed(device, "status helper returned no data")
        return None
    _info_failures.pop(device, None)
    return cast(ReceiverInfo, payload)


def _record_code(code: str, context: object) -> None:
    """Tag catt failures with the same catalogue codes as the PyChromecast backend (#207)."""
    errors.record(code, context)


def _catt_command(device: str, *args: str, timeout: float = 12) -> tuple[bool, str]:
    if not device.strip():
        return False, NO_DEVICE_MESSAGE
    try:
        result = _run(["-d", device, *args], timeout=timeout)
    except subprocess.TimeoutExpired:
        _record_code("cast.receiver_offline", {"command": args[:1], "timeout": timeout})
        return False, COMMAND_TIMEOUT_MESSAGE
    except OSError:
        log_backend_failure("Could not start the Cast command helper", exc_info=True)
        _record_code("cast.command_failed", {"command": args[:1], "helper": "unavailable"})
        return False, "Could not start the Cast helper. Check the SmoothCast installation."
    if result.returncode != 0:
        tail = " ".join((result.stderr or result.stdout or "").split())[-160:]
        log_backend_failure(f"Cast command helper exited with code {result.returncode}: {tail}")
        _record_code("cast.command_failed", {"command": args[:1], "exit": result.returncode})
        return False, "The receiver command failed. Check the receiver connection and try again."
    return True, (result.stdout or result.stderr or "").strip()


@runtime_checkable
class CastBackend(Protocol):
    """GTK-free receiver boundary used by the existing Cast control helpers.

    ``scan`` returns receiver identities; ``info`` returns a normalized status
    mapping or ``None`` when no usable status is available. ``command`` returns
    ``(success, user_safe_message)`` and must not expose receiver exception
    details. ``subscribe`` returns an unsubscribe callable (or ``None`` when
    the receiver is not connected); callbacks may run on a backend worker
    thread, so UI callers must marshal them to GTK's main context. Backends
    without push status may return a no-op unsubscribe and advertise
    ``supports_push_status = False``. ``close`` releases backend-owned
    discovery and receiver connections and is safe to call during shutdown.

    This is the transitional control/status surface. Media loading and
    connection ownership are not yet part of the protocol; issue #202 tracks
    completing that contract and backend parity.
    """

    supports_push_status: bool

    def scan(self, timeout: float = 30) -> list[Device]: ...

    def info(self, device: str, timeout: float = 8) -> ReceiverInfo | None: ...

    def command(self, device: str, *args: str, timeout: float = 12) -> tuple[bool, str]: ...

    def subscribe(
        self, device: str, listener: Callable[[ReceiverInfo], None]
    ) -> Callable[[], None] | None: ...

    def close(self) -> None: ...


class CattBackend:
    """Compatibility adapter for the current catt command implementation."""

    supports_push_status = False

    def __init__(self) -> None:
        self._advertisements: tuple[Device, ...] = ()
        self._last_refresh: dict[str, float] = {}
        self._route_refresh_lock = threading.Lock()
        self._route_refresh_scopes: dict[str, task_runtime.Scope] = {}
        self._mirror = _StatusMirror()
        self._mirror_routes: dict[str, str] = {}
        self._verified_hosts: dict[str, tuple[str, float]] = {}

    def _direct_host(self, device: str) -> str | None:
        """A private address safe for the direct connection, without discovery.

        An IP target is used as-is; a name only through the identity-checked
        route of the latest scan, cached for a minute so polls skip the check.
        """
        host = _private_ipv4(device)
        if host is not None:
            return host
        now = time.monotonic()
        cached = self._verified_hosts.get(device)
        if cached is not None and now - cached[1] < 60.0:
            return cached[0]
        host = _private_ipv4(self.receiver_route(device))
        if host is not None:
            self._verified_hosts[device] = (host, now)
        return host

    def observe_discovered(self, host: str, timeout: float = 8) -> ReceiverInfo | None:
        """Background observation uses only the shared read-only mirror."""
        target = _private_ipv4(host)
        if target is None or timeout < 0.5:
            return None
        return self._mirror.info(target, min(timeout, 4.0))

    def passive_reachable(self, host: str, port: int) -> bool:
        """Read existing compatibility status evidence, without network I/O."""
        return port == 8009 and self._mirror.passive_reachable(host)

    def reset_status_route(self, device: str) -> None:
        """Forget the kept status connection so the next read reconnects."""
        host = self._mirror_routes.pop(device, None)
        if host is not None:
            self._mirror.forget(host)

    def scan(self, timeout: float = 30) -> list[Device]:
        deadline = time.monotonic() + max(0.0, timeout)
        failed = False
        try:
            devices = _passive_cast_scan(timeout)
        except Exception:  # noqa: BLE001 - compatibility scan on discovery failure
            devices = []
            failed = True
        if devices:
            self._advertisements = tuple(devices)
            return devices
        # Empty multicast results can be transient. Try the existing
        # compatibility route within the original budget, not just on error.
        # Its JSON keys collapse duplicate names: never grant route authority.
        self._advertisements = ()
        remaining = deadline - time.monotonic()
        if remaining > 0:
            return _catt_scan(remaining)
        if failed:
            raise errors.coded(CastError("Cast discovery budget expired"), "discovery.failed")
        return []

    def receiver_route(self, name: str) -> str:
        """Avoid repeated mDNS lookups only for a uniquely verified receiver."""
        matches = [device for device in self._advertisements if device.name == name]
        if len(matches) != 1:
            return name
        selected = matches[0]
        if not selected.uuid or selected.port != 8009:
            return name
        try:
            host = validate_manual_target(selected.host)
            identity = _receiver_identity_at(host)
        except Exception:  # noqa: BLE001 - an unverifiable identity keeps the name route
            return name
        if identity and identity.replace("-", "").casefold() == selected.uuid.replace("-", "").casefold():
            return host
        # A DHCP reassignment or unavailable identity check is not permission
        # to send a command to the cached IP.
        return name

    def refreshed_route(self, name: str) -> str:
        """Re-discover (at most every 15 s per receiver), then return a verified route."""
        return self._refresh_route(name)

    def _refresh_route(self, name: str, scope: task_runtime.Scope | None = None) -> str:
        """Refresh discovery with optional owner cancellation for background probes."""
        if scope is not None:
            scope.check()
        with self._route_refresh_lock:
            pending = self._route_refresh_scopes.get(name)
            if pending is not None and pending is not scope:
                return name
            now = time.monotonic()
            if now - self._last_refresh.get(name, -1e9) < 15.0:
                return name
            self._last_refresh[name] = now
        try:
            advertisements = tuple(_passive_cast_scan(3.0))
        except Exception:  # noqa: BLE001 - a failed refresh keeps the name route
            return name
        if scope is not None:
            scope.check()
        self._advertisements = advertisements
        return self.receiver_route(name)

    def _schedule_route_refresh(self, name: str) -> Future | None:
        """Submit one bounded, cancellable discovery task per receiver."""
        runtime = task_runtime.shared()
        with self._route_refresh_lock:
            if name in self._route_refresh_scopes:
                return None
            scope = runtime.scope(deadline=4.0)
            self._route_refresh_scopes[name] = scope

        def forget(_future) -> None:
            with self._route_refresh_lock:
                if self._route_refresh_scopes.get(name) is scope:
                    self._route_refresh_scopes.pop(name, None)

        def refresh(task_scope: task_runtime.Scope) -> str:
            try:
                return self._refresh_route(name, task_scope)
            except task_runtime.Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - background discovery must not fail a status read
                log_backend_failure(
                    f"cast route refresh failed: {type(exc).__name__}: {exc}")
                raise

        try:
            future = runtime.submit("network", scope, refresh)
        except Exception:  # noqa: BLE001 - opportunistic discovery cannot fail a status read
            future = None
        if future is None:
            scope.cancel()
            forget(None)
            return None
        future.add_done_callback(forget)
        return future

    def info(self, device: str, timeout: float = 8) -> ReceiverInfo | None:
        # The whole call, retry included, stays within the caller's budget:
        # pollers such as the 40 s cast confirmation depend on it.
        deadline = time.monotonic() + timeout
        if timeout < 0.5:
            if device.strip():
                _info_failed(device, "status read exhausted its timeout budget")
            return None
        # Once a direct connection proved itself for this receiver, answer from
        # it: its pushed status is current and costs no helper start-up.
        failed_host = None
        host = self._mirror_routes.get(device)
        if host is not None:
            if self._mirror.connected(host):
                failed_host = host
                status = self._mirror.info(host, min(timeout, 2.0))
                if status:
                    _info_failures.pop(device, None)
                    _clear_helper_backoff(device)
                    return status
            self._mirror_routes.pop(device, None)
            self._mirror.forget(host)
        # catt's start-up alone can take most of the budget on a loaded host,
        # leaving the fallback below no time to prove the direct route. Try a
        # known safe address first with a bounded slice, then catt (#712).
        remaining = deadline - time.monotonic()
        host = None
        if remaining >= 0.5 and device.strip():
            # Verifying a discovered name may itself take two seconds.
            if remaining >= 2.5 or _private_ipv4(device) is not None:
                host = self._direct_host(device)
        remaining = deadline - time.monotonic()
        if host is not None and host != failed_host and remaining >= 0.5:
            status = self._mirror.info(host, min(remaining, 4.0, max(0.5, timeout / 2)))
            if status:
                _info_failures.pop(device, None)
                _clear_helper_backoff(device)
                self._mirror_routes[device] = host
                return status
        remaining = deadline - time.monotonic()
        if remaining < 0.5:
            if device.strip():
                _info_failed(device, "status read exhausted its timeout budget")
            return None
        if _helper_backoff_active(device):
            # This receiver just timed out; do not re-pay the helper budget for
            # an answer that is very unlikely to have changed (#1872).
            return self._mirror_info(device, device, deadline)
        result = _catt_info(device, remaining)
        if result is not None:
            _clear_helper_backoff(device)
            return result
        if not device.strip():
            return result
        # catt's own name lookup can fail where a verified address works.
        route = device
        if deadline - time.monotonic() >= REDISCOVERY_BUDGET:
            route = self.refreshed_route(device)
            remaining = deadline - time.monotonic()
            if route != device and remaining >= 1.0:
                retried = _catt_info(route, remaining)
                if retried is not None:
                    _info_failures.pop(device, None)
                    _clear_helper_backoff(device)
                    return retried
        elif time.monotonic() - self._last_refresh.get(device, -1e9) >= 15.0:
            # No room for discovery plus a retry here; learn the route in the
            # background so the next call (via catt_command) can use it.
            self._schedule_route_refresh(device)
        return self._mirror_info(device, route, deadline)

    def _mirror_info(self, device: str, route: str, deadline: float) -> ReceiverInfo | None:
        """Read status over a persistent read-only connection when catt fails.

        Spawning catt costs seconds of Python start-up on a loaded host; a kept
        connection answers instantly. Only a private IPv4 address that is the
        target itself or passed the receiver identity check is used.
        """
        host = _private_ipv4(route) or _private_ipv4(device)
        if host is None and deadline - time.monotonic() >= 2.5:
            host = _private_ipv4(self.receiver_route(device))
        remaining = deadline - time.monotonic()
        if host is None or remaining < 0.5:
            return None
        status = self._mirror.info(host, remaining)
        if status:
            _info_failures.pop(device, None)
            self._mirror_routes[device] = host
        return status

    def command(self, device: str, *args: str, timeout: float = 12) -> tuple[bool, str]:
        return _catt_command(device, *args, timeout=timeout)

    def subscribe(
        self, _device: str, _listener: Callable[[ReceiverInfo], None]
    ) -> Callable[[], None]:
        """catt has no push status stream; return a safe no-op cancellation."""
        return lambda: None

    def close(self) -> None:
        with self._route_refresh_lock:
            scopes = list(self._route_refresh_scopes.values())
        for scope in scopes:
            scope.cancel()
        self._advertisements = ()
        self._mirror_routes.clear()
        self._verified_hosts.clear()
        self._mirror.close()


def _private_ipv4(value: str) -> str | None:
    try:
        return validate_manual_target(value)
    except ValueError:
        return None


_CATT_MEDIA_KEYS = (
    "content_type", "stream_type", "media_metadata", "subtitle_tracks",
    "current_subtitle_tracks", "supported_media_commands", "playback_rate",
    "idle_reason", "duration", "media_custom_data",
)


_MEDIA_NAMESPACE = "urn:x-cast:com.google.cast.media"
# How long a freshly joined media app may take to report its session before it counts as idle.
_SESSION_GRACE_S = 1.5


class _StatusMirror:
    """Kept read-only PyChromecast connections, keyed by verified host.

    Never launches apps or sends media commands; catt keeps media ownership.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # A receiver's connection lifecycle is single-flight: wait() starts
        # PyChromecast's SocketClient thread, so disconnect/join must not race
        # that start. Stripes keep lock memory bounded across arbitrary hosts.
        self._host_locks = tuple(threading.RLock() for _ in range(8))
        self._closed = False
        self._casts: dict[str, object] = {}
        self._reachability: dict[str, tuple[object, float]] = {}

    def info(self, host: str, timeout: float) -> ReceiverInfo | None:
        with self._host_lock(host):
            with self._lock:
                if self._closed:
                    return None
            return self._info_locked(host, timeout)

    def _info_locked(self, host: str, timeout: float) -> ReceiverInfo | None:
        deadline = time.monotonic() + timeout
        # A kept connection can go stale without any event (TV standby, app
        # switch, Wi-Fi roam): it keeps answering from a cache that stays UNKNOWN
        # forever. Prove it is alive; if not, drop it and reconnect once.
        for _attempt in (0, 1):
            reused = False
            try:
                import pychromecast

                # Creating the object opens no socket (wait() does), so do it under
                # the lock: concurrent pollers must share one connection, not leak one.
                with self._lock:
                    chromecast = self._casts.get(host)
                    reused = chromecast is not None
                    if chromecast is None:
                        chromecast = pychromecast.get_chromecast_from_host(
                            (host, 8009, None, None, None), tries=1,
                            timeout=max(0.5, min(5.0, timeout)), retry_wait=1)
                        if self._closed:
                            # close() already drained the registry; a connection
                            # stored now would never be disconnected.
                            self._release(chromecast)
                            return None
                        self._casts[host] = chromecast
                status = self._observe(cast(Any, chromecast), deadline, reused=reused)
            except Exception as exc:  # noqa: BLE001 - any connection failure drops the cast and reports no status
                self._drop(host)
                _info_failed(host, f"direct status connection failed: {type(exc).__name__}")
                return None
            if status is not None:
                if reused:
                    with self._lock:
                        if not self._closed and self._casts.get(host) is chromecast:
                            self._reachability[host] = (chromecast, time.monotonic())
                return status
            self._drop(host)
            if deadline - time.monotonic() < 1.0:
                break
        _info_failed(host, "kept status connection stopped answering")
        return None

    @staticmethod
    def _observe(cc: Any, deadline: float, *, reused: bool) -> ReceiverInfo | None:
        """Current status, or None when a *reused* connection proved stale."""
        from pychromecast_backend import PyChromecastBackend, _request_passive_media_status

        cc.wait(timeout=max(0.1, deadline - time.monotonic()))
        client = getattr(cc, "socket_client", None)
        if reused:
            # Ask the receiver for its status and wait for the answer. This both
            # proves the socket is live and refreshes the running-app fields.
            answered = threading.Event()
            try:
                update = client.receiver_controller.update_status
                # PyChromecast 13 names the callback callback_function_param (#9814).
                callback = ("callback_function_param"
                            if "callback_function_param" in inspect.signature(update).parameters
                            else "callback_function")
                update(**{callback: lambda *_args: answered.set()})
            except Exception:  # noqa: BLE001 - a connection that cannot send is stale
                return None
            if not answered.wait(max(0.1, min(1.5, deadline - time.monotonic()))):
                return None
        cast_status = cc.status
        media = cc.media_controller
        app_id = getattr(cast_status, "app_id", None)
        identity = (app_id, getattr(cast_status, "session_id", None))
        previous = getattr(cc, "_sc_observed_app_session", None)
        no_session = getattr(media.status, "media_session_id", None) is None
        namespaces = getattr(client, "app_namespaces", None) or ()
        if (reused and previous is not None and previous != identity
                and app_id and _MEDIA_NAMESPACE in namespaces):
            # A live socket is not proof its cached media belongs to the new app.
            # Rejoin through the existing bounded recovery before publishing it.
            return None
        if app_id and no_session and _MEDIA_NAMESPACE in namespaces:
            # A freshly joined media app reports its session shortly after. Apps
            # without a media channel (backdrop, launcher) never will: do not wait.
            try:
                _request_passive_media_status(cc)
            except Exception as exc:  # noqa: BLE001 - a failed media status refresh is logged; polling continues
                log_backend_failure(f"media status refresh failed: {exc}")
            # A connection that already saw this same app without a session knows
            # the app is idle: waiting again (or reconnecting) every poll gains nothing.
            idle_known = reused and getattr(cc, "_sc_idle_app", None) == app_id
            wait_until = min(deadline, time.monotonic() + (0.0 if idle_known else _SESSION_GRACE_S))
            while (time.monotonic() < wait_until
                   and getattr(media.status, "media_session_id", None) is None):
                time.sleep(0.05)
            if getattr(media.status, "media_session_id", None) is None:
                if reused and not idle_known:
                    # Alive but never joined the running app's media channel: only a
                    # fresh connection can recover it.
                    return None
                cc._sc_idle_app = app_id  # a fresh join that found no session
        # Receiver app evidence wins over stale media-controller cache. Do not
        # reinsert raw CATT fields after the status adapter invalidated media.
        media_status = media.status
        no_app = cast_status is not None and hasattr(cast_status, "app_id") and not app_id
        no_channel = client is not None and hasattr(client, "app_namespaces") and _MEDIA_NAMESPACE not in namespaces
        if no_app or no_channel:
            media_status = None
        status = PyChromecastBackend._status_dict(
            cast(Any, None), media_status, cast_status)
        # A kept connection's last report ages; extrapolate like the receiver.
        adjusted = getattr(media_status, "adjusted_current_time", None)
        if isinstance(adjusted, (int, float)) and "current_time" in status:
            status["current_time"] = adjusted
        # Same media keys as `catt info -j`, so every caller sees one shape.
        for key in _CATT_MEDIA_KEYS:
            value = getattr(media_status, key, None)
            if value is not None and key not in status:
                status[key] = value  # type: ignore[literal-required]
        current = cc.status
        if (getattr(current, "app_id", None), getattr(current, "session_id", None)) != identity:
            return None  # app changed during observation; never publish a mixed sample
        if previous is None or _MEDIA_NAMESPACE in namespaces:
            # An app still starting has no media channel yet, so the cache is still the
            # previous app's. Keep that identity: the fence must fire once the channel appears.
            cc._sc_observed_app_session = identity
        return status

    @staticmethod
    def _release(chromecast: object) -> None:
        try:
            cast(Any, chromecast).disconnect(timeout=1)
        except Exception as exc:  # noqa: BLE001 - a failed disconnect is logged
            log_backend_failure(f"receiver disconnect failed: {exc}")

    def passive_reachable(self, host: str) -> bool:
        """Recent acknowledged status on the current socket, without waiting on I/O."""
        with self._lock:
            evidence = self._reachability.get(host)
            if (self._closed or evidence is None
                    or self._casts.get(host) is not evidence[0]
                    or not 0 <= time.monotonic() - evidence[1] <= 30.0):
                return False
            client = getattr(evidence[0], "socket_client", None)
            return getattr(client, "is_connected", False) is True

    def connected(self, host: str) -> bool:
        """True only while the kept socket is live; stale caches never answer."""
        with self._host_lock(host):
            with self._lock:
                chromecast = self._casts.get(host)
            try:
                client = getattr(chromecast, "socket_client", None)
                return bool(client is not None and client.is_connected)
            except Exception:  # noqa: BLE001 - a broken socket client means not connected
                return False

    def forget(self, host: str) -> None:
        self._drop(host)

    def _drop(self, host: str) -> None:
        with self._host_lock(host):
            with self._lock:
                chromecast = self._casts.pop(host, None)
                self._reachability.pop(host, None)
            if chromecast is not None:
                try:
                    cast(Any, chromecast).disconnect(timeout=1)
                except Exception as exc:  # noqa: BLE001 - a failed disconnect is logged
                    log_backend_failure(f"receiver disconnect failed: {exc}")

    def _host_lock(self, host: str) -> threading.RLock:
        return self._host_locks[hash(host) % len(self._host_locks)]

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._reachability.clear()
            hosts = list(self._casts)
        for host in hosts:
            self._drop(host)


_backend: CastBackend = CattBackend()
_catt_backend = _backend


def set_backend(backend: CastBackend) -> None:
    """Select a backend instance. Intended for startup configuration and tests."""
    global _backend
    if not isinstance(backend, CastBackend):
        raise TypeError("Cast backend does not implement the required contract")
    previous = _backend
    if previous is not backend:
        previous.close()
    _backend = backend


def use_catt_backend() -> None:
    """Select the compatibility backend for one-release fallback/testing."""
    set_backend(_catt_backend)


def use_pychromecast_backend() -> None:
    """Opt in to the persistent PyChromecast backend while parity is verified."""
    from pychromecast_backend import PyChromecastBackend

    set_backend(PyChromecastBackend())


def configure_backend(name: str | None = None) -> None:
    """Select the backend with SMOOTHCAST_CAST_BACKEND or an explicit name."""
    selected = (name or os.environ.get("SMOOTHCAST_CAST_BACKEND", "catt")).strip().lower()
    if selected == "catt":
        use_catt_backend()
    elif selected == "pychromecast":
        use_pychromecast_backend()
    else:
        raise ValueError("SMOOTHCAST_CAST_BACKEND must be 'catt' or 'pychromecast'")


def observe_discovered(host: str, timeout: float = 8) -> ReceiverInfo | None:
    """Read discovered receiver status without compatibility helper fallback."""
    reader = getattr(_backend, "observe_discovered", None)
    if callable(reader):
        return reader(host, timeout=timeout)
    return _backend.info(host, timeout=timeout)


def passive_reachable(host: str, port: int) -> bool:
    """Optional backend-local evidence; never connect or issue a command."""
    reader = getattr(_backend, "passive_reachable", None)
    return callable(reader) and reader(host, port) is True


def supports_push_status() -> bool:
    """Whether the selected backend delivers receiver status changes."""
    return bool(getattr(_backend, "supports_push_status", False))


def subscribe(
    device: str, listener: Callable[[ReceiverInfo], None],
) -> Callable[[], None] | None:
    """Subscribe to status changes without exposing backend implementation details."""
    return _backend.subscribe(device, listener)


def request_status(device: str) -> None:
    """Ask the receiver to report its media status to our subscribers; never waits."""
    request = getattr(_backend, "request_media_status", None)
    if callable(request):
        request(device)


class CastStatusWatch:
    """Keep one status subscription aligned with the currently selected Cast target."""

    def __init__(self, listener: Callable[[ReceiverInfo], None], dispatch=None) -> None:
        self._listener = listener
        self._dispatch = dispatch
        self._target: str | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._generation = 0

    def select(self, target: str, enabled: bool) -> bool:
        if self._target == target and (self._unsubscribe is not None) == enabled:
            return enabled
        self.close()
        if enabled:
            generation = self._generation
            self._target = target

            def deliver(info):
                # Check on the UI context, not only before scheduling an idle.
                # The selected target may change while a callback is queued.
                if generation == self._generation and self._target == target:
                    self._listener(info)
                return False

            def receive(info):
                if generation != self._generation:
                    return
                if self._dispatch is None:
                    deliver(info)
                else:
                    self._dispatch(deliver, info)

            unsubscribe = subscribe(target, receive)
            if unsubscribe is None:
                self.close()
                return False
            self._unsubscribe = unsubscribe
        return enabled

    def close(self) -> None:
        self._generation += 1
        unsubscribe, self._unsubscribe = self._unsubscribe, None
        self._target = None
        if unsubscribe is not None:
            unsubscribe()


def watch_status(owner, target: str, eligible: bool, dispatch, listener) -> bool:
    """Keep an owner's selected receiver subscription current and dispatch updates."""
    enabled = eligible and supports_push_status()
    watch = getattr(owner, "_cast_status_watch", None)
    if watch is None and enabled:
        watch = owner._cast_status_watch = CastStatusWatch(listener, dispatch)
    return bool(watch and watch.select(target, enabled))


import demo_mode  # noqa: E402

if demo_mode.active():
    # Demo: only the profile's loopback fake receiver; never mDNS or catt (#454).
    demo_mode.install_network_guard()
    set_backend(demo_mode.backend())
elif os.environ.get("SMOOTHCAST_CAST_BACKEND"):
    configure_backend()


def scan(timeout: float = 30) -> list[Device]:
    """Discover receivers using the active Cast backend."""
    return _backend.scan(timeout)


def info(device: str, timeout: float = 8) -> ReceiverInfo | None:
    """Return receiver status using the active Cast backend."""
    result = _backend.info(device, timeout)
    if result is not None:
        command_trace.stage("status_observed")
        if isinstance(result, dict):
            command_trace.observe_receiver(device, player_state(result))
    return result


def reset_status_route(device: str) -> None:
    """Drop a possibly stale kept status connection; a no-op for other backends."""
    reset = getattr(_backend, "reset_status_route", None)
    if callable(reset):
        reset(device)


def command(device: str, *args: str, timeout: float = 12) -> tuple[bool, str]:
    """Run a receiver command using the active Cast backend."""
    command_trace.clear_receiver_expectation()
    command_trace.stage("receiver_call")
    try:
        accepted, response = _backend.command(device, *args, timeout=timeout)
    except Exception:  # noqa: BLE001 - record the failed stage then re-raise
        command_trace.stage("receiver_failed", code=502)
        raise
    command_trace.stage("receiver_ack" if accepted else "receiver_failed",
                        code=None if accepted else 502)
    if accepted and len(args) == 1:
        expected = {"play": "PLAYING", "pause": "PAUSED", "stop": "IDLE"}.get(args[0])
        if expected is not None:
            command_trace.expect_receiver(device, expected)
    return accepted, response


def _is_idempotent(args: tuple[str, ...]) -> bool:
    # STOP is only idempotent within a particular media session. After a
    # timeout its outcome is unknown; a second STOP could stop a new cast.
    if args in {("play",), ("pause",)}:
        return True
    if len(args) != 2:
        return False
    operation, value = args
    if operation == "seek":
        return value.isdigit()
    if operation == "volume":
        return value.isdigit() and 0 <= int(value) <= 100
    return operation == "volumemute" and value in {"true", "false"}


def idempotent_command(device: str, *args: str) -> tuple[bool, str]:
    """Retry one eligible timed-out command exactly once; never retry STOP."""
    if not device.strip():
        return False, NO_DEVICE_MESSAGE
    retryable = _is_idempotent(args)
    result = command(device, *args)
    if retryable and result == (False, COMMAND_TIMEOUT_MESSAGE):
        return command(device, *args)
    return result


def play(device: str) -> tuple[bool, str]:
    return idempotent_command(device, "play")


def pause(device: str) -> tuple[bool, str]:
    return idempotent_command(device, "pause")


def play_toggle(device: str) -> tuple[bool, str]:
    return command(device, "play_toggle")


def stop(device: str) -> tuple[bool, str]:
    return idempotent_command(device, "stop")


def seek_seconds(seconds: float) -> int:
    """Whole seconds catt accepts (it parses with int()): nearest, half up, >= 0.

    Truncating made a seek to 59.9 s land on 59 s; non-finite input maps to 0.
    """
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(value):
        return 0
    return max(0, math.floor(value + 0.5))


def seek(device: str, seconds: float) -> tuple[bool, str]:
    return idempotent_command(device, "seek", str(seek_seconds(seconds)))


def volume(device: str, percent: float) -> tuple[bool, str]:
    if not math.isfinite(percent):  # int(round(nan)) raises; never send a guessed level
        return False, "Volume must be a number between 0 and 100"
    level = max(0, min(100, int(round(percent))))
    return idempotent_command(device, "volume", str(level))


def set_muted(device: str, muted: bool) -> tuple[bool, str]:
    return idempotent_command(device, "volumemute", "true" if muted else "false")


def subs_on(device: str) -> tuple[bool, str]:
    return command(device, "subs")


def subs_off(device: str) -> tuple[bool, str]:
    return command(device, "subs", "-n")


def player_state(info_dict: ReceiverInfo | None) -> str:
    """Only an explicit receiver IDLE state can prove playback completed.

    Some catt/receiver status payloads contain volume or device identity but
    omit media state. Treating those partial replies as IDLE previously made
    SmoothCast auto-advance, repeat or auto-close a film still playing.
    """
    if not isinstance(info_dict, dict) or not info_dict:
        return "OFFLINE"
    state = str(info_dict.get("player_state") or "").strip().upper()
    return state if state in {"PLAYING", "BUFFERING", "PAUSED", "IDLE"} else "UNKNOWN"


def is_playing(info_dict: ReceiverInfo | None) -> bool:
    return player_state(info_dict) in {"PLAYING", "BUFFERING"}


def is_seekable(info_dict: ReceiverInfo | None) -> bool:
    if not info_dict:
        return False
    return bool(info_dict.get("duration")) and info_dict.get("current_time") is not None


def volume_percent(info_dict: ReceiverInfo | None) -> int | None:
    if not info_dict:
        return None
    raw = info_dict.get("volume_level")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):  # min/max would turn NaN into 100%
        return None
    if value <= 1.0:
        value *= 100.0
    return int(round(max(0.0, min(100.0, value))))


def volume_muted(info_dict: ReceiverInfo | None) -> bool:
    if not info_dict:
        return False
    return bool(info_dict.get("volume_muted"))


def fmt_time(seconds: float | None) -> str:
    """Human display: m:ss below one hour; h:mm:ss afterwards.

    Only seconds and minutes within an hour are padded. Unknown/non-finite
    positions use --:--; negative source positions clamp to zero.
    DLNA's HH:MM:SS protocol time is deliberately a different formatter.
    """
    if seconds is None or not math.isfinite(seconds):
        return "--:--"
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def fmt_remaining(seconds: float | None) -> str:
    """Display remaining source time with a leading minus sign."""
    formatted = fmt_time(seconds)
    return formatted if formatted == "--:--" else "-" + formatted
