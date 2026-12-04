"""Receiver discovery and selection for the windowless core (#2007, #3239). GTK-free.

``ReceiverDirectory`` is the daemon's equivalent of the desktop Devices tab. It owns:

* a catalogue of discovered Cast and DLNA receivers, refreshed by a bounded background scan
  (one in flight, one queued) that reuses ``device_discovery_core`` and never runs on the
  owner scheduler;
* the rows published in the portal status (``receivers``);
* selection: switch ``HeadlessOwner`` to a chosen Cast receiver (refused while a cast is
  running) and persist it (``device``/``device_uuid``) so a restart reconnects.

The scan source is injected: tests pass a fake, production uses ``default_scan_source``
(mDNS plus SSDP), and the sandbox harness may point ``SMOOTHCAST_DISCOVERY_FIXTURE`` at a
JSON file (only honoured under ``SMOOTHCAST_TEST_CONTEXT=1``, where the real LAN is never
scanned). A failed or empty scan degrades quietly: the last known rows are kept.
"""
from __future__ import annotations

import ipaddress
import json
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

import cast_contract
import device_discovery_core
import error_log
import headless_owner
from portal_errors import PortalRequestError

DEFAULT_CAST_PORT = 8009
STALE_AFTER = 60.0  # seconds before a ``list`` request triggers a fresh scan
DLNA_NOTE = "Listed from the network; casting to DLNA receivers from the web-first core is not available yet."
OPS = frozenset({"list", "select"})

ScanSource = Callable[[], Any]  # returns (cast_devices | None, dlna_renderers | None)
PortFactory = Callable[[str], Any]


def no_scan() -> tuple[list, list]:
    return [], []


def default_scan_source() -> ScanSource:
    """Cast mDNS and DLNA/SSDP, both bounded; one failing protocol keeps the other's rows."""
    import castctl
    import dlna
    import task_runtime

    def source():
        return device_discovery_core.scan_receivers(
            lambda: castctl._passive_cast_scan(5.0), dlna.discover, task_runtime.shared())
    return source


def fixture_scan_source(path: str) -> ScanSource:
    """Devices from a JSON file ``{"cast": [...], "dlna": [...]}``, re-read each scan (tests)."""
    def source():
        import dlna
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return [], []
        cast = [cast_contract.Device(**item) for item in data.get("cast", [])]
        renderers = [dlna.Renderer(location="", transport_url="", transport_service="", **item)
                     for item in data.get("dlna", [])]
        return cast, renderers
    return source


def scan_source_from_env(env: Mapping[str, str]) -> ScanSource:
    """The production source, or a hermetic one under the test context (never the real LAN)."""
    if env.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        fixture = env.get("SMOOTHCAST_DISCOVERY_FIXTURE", "")
        return fixture_scan_source(fixture) if fixture else no_scan
    return default_scan_source()


def _background(work, *, done, failed, domain: str = "") -> None:
    def run() -> None:
        try:
            result = work()
        except Exception as exc:  # noqa: BLE001 - discovery must never crash the daemon
            failed(str(exc))
            return
        done(result)
    threading.Thread(target=run, name="sc-core-discovery", daemon=True).start()


def cast_address(host: str, port: int) -> str:
    return f"{host}:{port or DEFAULT_CAST_PORT}"


def _private_ipv4(value: str) -> str | None:
    try:
        address = ipaddress.IPv4Address(value.strip())
    except ValueError:
        return None
    return str(address) if address.is_private and not address.is_loopback else None


class ReceiverDirectory:
    """Catalogue, status rows, selection and persistence for one headless owner."""

    OPS = OPS

    def __init__(self, owner, cfg: dict, save: Callable[[dict], object], *,
                 scan_source: ScanSource | None = None, port_factory: PortFactory | None = None,
                 run: Callable[..., None] = _background, on_change: Callable[[], None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.owner, self.cfg, self._save = owner, cfg, save
        self._source = scan_source or no_scan
        self._port_factory = port_factory
        self._run, self._on_change, self._clock = run, on_change, clock
        self._lock = threading.RLock()
        self._cast: list = []
        self._dlna: list = []
        self._scanned_at: float | None = None
        # State contract of device_discovery_core.ScanScheduler.
        self.scan_busy = False
        self._scan_again = False
        self._closing = False

    # -- scanning (background; never the owner thread) --------------------------
    def refresh(self) -> None:
        device_discovery_core.ScanScheduler(
            self, self._run, self._source, lambda: None, self._scan_done,
            self._scan_failed, self.refresh).scan()

    def refresh_if_stale(self) -> None:
        with self._lock:
            fresh = self._scanned_at is not None and self._clock() - self._scanned_at < STALE_AFTER
        if not fresh:
            self.refresh()

    def _scan_done(self, devices) -> None:
        with self._lock:
            self.scan_busy = False
            merged = device_discovery_core.merge_scan_result(devices, self._cast, self._dlna)
            self._cast, self._dlna = list(merged.cast_devices), list(merged.dlna_devices)
            self._scanned_at = self._clock()
        self._restore()
        self._changed()

    def _scan_failed(self, message: str) -> None:
        with self._lock:
            self.scan_busy = False  # keep the last known rows; the next scan may succeed
        error_log.log(f"Headless receiver scan failed: {message}", code="discovery.failed")
        self._changed()

    def close(self) -> None:
        self._closing = True

    def _changed(self) -> None:
        if self._on_change is not None and not self._closing:
            self._on_change()

    # -- published rows -------------------------------------------------------------
    def _bound(self) -> str:
        return str(self.owner.snapshot()["receiver"] or "")

    def rows(self) -> list[dict]:
        bound = self._bound()
        with self._lock:
            cast, dlna_rows = list(self._cast), list(self._dlna)
        rows = []
        for device in cast:
            if not device.host:
                continue
            address = cast_address(device.host, device.port)
            rows.append({"id": f"cast:{address}", "name": device.name, "kind": "cast",
                         "host": device.host, "model": device.model, "selectable": True,
                         "selected": address == bound})
        for renderer in dlna_rows:
            rows.append({"id": f"dlna:{renderer.host}:{renderer.name}", "name": renderer.name,
                         "kind": "dlna", "host": renderer.host, "model": renderer.model,
                         "selectable": False, "selected": False, "note": DLNA_NOTE})
        return rows

    def discovered(self) -> tuple[list, list]:
        """The raw last-known ``(cast_devices, dlna_renderers)``: a feed for other daemon parts."""
        with self._lock:
            return list(self._cast), list(self._dlna)

    def view(self) -> dict:
        return {"receivers": self.rows(), "receivers_scanning": self.scan_busy}

    # -- selection ---------------------------------------------------------------------
    def _make_port(self, address: str):
        if self._port_factory is not None:
            return self._port_factory(address)
        import cast_receiver_port  # engine imports stay out of a receiver-less daemon
        return cast_receiver_port.CastReceiverPort(address)

    def _switch(self, address: str, name: str, uuid: str) -> None:
        if address == self._bound():
            self._persist(name, uuid)
            return
        port = self._make_port(address)
        previous = self._swap(port)
        self._persist(name, uuid)
        if previous is not None and hasattr(previous, "close"):
            try:
                previous.close()
            except Exception:  # noqa: BLE001 - a failed release of the old receiver must not undo the switch
                error_log.log("Headless receiver close failed", exc_info=True, code="cast.backend_failure")

    def _swap(self, port):
        """Replace the bound receiver; 409 while this core owns a running cast. Returns the old one.

        Host operations share the one owner scheduler with play, so check-then-swap is serial.
        """
        playback = self.owner.room.snapshot()["playback"]
        if playback["owner"] == headless_owner.OWNER_ID and playback["status"] != "idle":
            raise PortalRequestError(409, "Stop this cast before switching receivers.")
        previous = getattr(self.owner, "_port", None)
        self.owner.detach()  # releases a stale idle claim; the queue is kept
        self.owner.attach(port)
        return previous

    def _persist(self, name: str, uuid: str) -> None:
        self.cfg["device"], self.cfg["device_uuid"] = name, uuid
        self._save(self.cfg)

    def select(self, row_id: object) -> dict:
        with self._lock:
            device = next((d for d in self._cast
                           if f"cast:{cast_address(d.host, d.port)}" == row_id), None)
            dlna_known = any(f"dlna:{r.host}:{r.name}" == row_id for r in self._dlna)
        if device is None:
            if dlna_known:
                raise PortalRequestError(409, DLNA_NOTE)
            raise PortalRequestError(404, "That receiver is not available. Scan again.")
        self._switch(cast_address(device.host, device.port), device.name, device.uuid)
        self._changed()
        return {"selected": device.name}

    def sync_manual_target(self) -> None:
        """Follow ``cfg["device"]`` when the host added a private IPv4 target (Add receiver)."""
        host = _private_ipv4(str(self.cfg.get("device") or ""))
        if host is not None:
            self._switch(cast_address(host, DEFAULT_CAST_PORT), host, "")
            self._changed()

    def apply(self, op: str, payload: dict) -> dict:
        if op == "select":
            return self.select(payload.get("id"))
        self.refresh_if_stale()
        return self.view()

    # -- restart reconnect -----------------------------------------------------------------
    def restore(self) -> None:
        """At start: reconnect the saved receiver (an IPv4 target now, a named one after a scan)."""
        if self.owner.has_receiver:
            return
        host = _private_ipv4(str(self.cfg.get("device") or ""))
        if host is not None:
            self.owner.attach(self._make_port(cast_address(host, DEFAULT_CAST_PORT)))
        self.refresh()

    def _restore(self) -> None:
        """After a scan: bind the saved receiver by uuid, else by a unique name."""
        saved_uuid, saved = str(self.cfg.get("device_uuid") or ""), str(self.cfg.get("device") or "")
        if self.owner.has_receiver or not (saved_uuid or saved):
            return
        with self._lock:
            matches = [d for d in self._cast if d.host and saved_uuid and d.uuid == saved_uuid]
            if not matches:
                matches = [d for d in self._cast if d.host and d.name == saved]
        if len(matches) == 1:
            self.owner.attach(self._make_port(cast_address(matches[0].host, matches[0].port)))
