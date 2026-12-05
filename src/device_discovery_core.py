"""GTK-free receiver discovery: parallel scan, scan-again scheduling, merge, add-by-IP (#2007 7a).

Moved verbatim from ``cast_discovery``; the desktop controller is now a thin adapter.
Nothing here imports gi. Network scanners, the task runtime, the background runner and
config persistence are injected, so tests drive it with fakes and never touch a LAN.
"""
from __future__ import annotations

from dataclasses import dataclass
import time

import errors
import settings
from async_jobs import UserFacingError


def scan_receivers(cast_scan, dlna_scan, runtime):
    """Run Cast and DLNA discovery concurrently; return ``(cast, dlna)`` (either may be None)."""
    failures = []
    # These are independent network protocols. Start both while this
    # bounded discovery worker is active, then merge only their
    # results here; GTK state remains owned by the completion callback.
    budget = 31.0
    deadline = time.monotonic() + budget
    scope = runtime.scope(deadline=budget)

    def guarded(scan):
        try:
            return scan(), None
        except Exception as exc:  # noqa: BLE001 - isolate one protocol failure
            return None, exc

    cast_future = dlna_future = None
    try:
        cast_future = runtime.submit("discovery_protocol", scope, lambda _scope: guarded(cast_scan))
        dlna_future = runtime.submit("discovery_protocol", scope, lambda _scope: guarded(dlna_scan))
        for label, future in (("Cast", cast_future), ("DLNA", dlna_future)):
            try:
                if future is None:
                    raise RuntimeError("discovery runtime is unavailable")
                devices, error = future.result(timeout=max(0.0, deadline - time.monotonic()))
                if error is not None:
                    raise error
            except Exception as exc:  # noqa: BLE001 - boundary: other protocol continues
                devices = None
                failures.append(f"{label} discovery: {exc}")
                errors.record("discovery.failed", {"protocol": label.lower()})
            if label == "Cast":
                cast_devices = devices
            else:
                dlna_devices = devices
    finally:
        scope.cancel()
        for future in (cast_future, dlna_future):
            if future is not None:
                future.cancel()
    if cast_devices is None and dlna_devices is None:
        spec = errors.CATALOGUE["discovery.failed"]
        raise UserFacingError(
            spec.message, detail="; ".join(failures), code=spec.code,
        )
    return cast_devices, dlna_devices


@dataclass(frozen=True)
class MergedScan:
    cast_devices: list
    dlna_devices: list
    dlna_by_key: dict
    cast_fresh: bool
    dlna_fresh: bool


def merge_scan_result(devices, current_cast, current_dlna) -> MergedScan:
    """Merge a scan result with the last known rows; a failed protocol keeps its old rows."""
    cast_fresh = dlna_fresh = True
    dlna_devices = current_dlna
    if isinstance(devices, tuple):
        cast_devices, discovered_dlna = devices
        cast_fresh = cast_devices is not None
        dlna_fresh = discovered_dlna is not None
        if cast_devices is None:
            cast_devices = current_cast
        if discovered_dlna is not None:
            dlna_devices = discovered_dlna
    else:
        cast_devices = devices
    return MergedScan(cast_devices, dlna_devices,
                      {renderer.key: renderer for renderer in dlna_devices},
                      cast_fresh, dlna_fresh)


class ScanScheduler:
    """Single in-flight scan with one queued refresh.

    ``state`` carries ``scan_busy``, ``_scan_again`` and ``_closing`` (the window on
    desktop). Ports: ``run(work, done, failed)`` background runner, ``work()`` the scan,
    ``on_start()``, ``publish(devices)``, ``fail(message)`` and ``rescan()``.
    """

    def __init__(self, state, run, work, on_start, publish, fail, rescan) -> None:
        self.state, self.run, self.work = state, run, work
        self.on_start, self.publish, self.fail, self.rescan = on_start, publish, fail, rescan

    def scan(self) -> None:
        w = self.state
        if w.scan_busy:
            # Queue one refresh, rather than publishing the older in-flight
            # result or launching unbounded simultaneous SSDP scans.
            w._scan_again = True
            return
        w._scan_again = False
        w.scan_busy = True
        self.on_start()

        def completed(devices):
            if w._closing:
                w.scan_busy = False
                return
            if w._scan_again:
                w.scan_busy = False
                # Publish the completed snapshot before servicing the queued
                # refresh, so a discovered receiver is never hidden behind
                # successive scan requests.
                self.publish(devices)
                self.rescan()
                return
            self.publish(devices)

        def failed(message):
            if w._closing:
                w.scan_busy = False
                return
            if w._scan_again:
                w.scan_busy = False
                self.rescan()
                return
            self.fail(message)

        self.run(self.work, done=completed, failed=failed, domain="discovery")


def add_manual_target(cfg: dict, text: str, validate, save) -> str:
    """Add-by-IP: validate, remember (last 32), select it and drop any saved UUID.

    Raises ValueError for an invalid address, leaving ``cfg`` untouched.
    """
    target = validate(text)
    targets = list(settings.TargetSettings.from_config(cfg).cast_targets)
    if target not in targets:
        targets.append(target)
    cfg["cast_targets"] = targets[-32:]
    cfg["device"] = target
    cfg["device_uuid"] = ""  # Manual IP does not claim a discovered identity.
    save(cfg)
    return target
