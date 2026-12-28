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

import json
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

import cast_contract
import device_discovery_core
import error_log
import settings
from portal_errors import PortalRequestError

DEFAULT_CAST_PORT = 8009
STALE_AFTER = 30.0  # maximum age before a background refresh
REFRESH_TICK = 5.0
EMPTY_GRACE = 90.0  # a brief multicast miss is not evidence of departure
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
            lambda: castctl.scan(20.0), dlna.discover, task_runtime.shared())
    return source


def fixture_scan_source(path: str) -> ScanSource:
    """Devices from a JSON file ``{"cast": [...], "dlna": [...]}``, re-read each scan (tests)."""
    def source():
        import dlna
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError, RecursionError):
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
    """Run one scan off-thread on the shared task runtime (ARCH-08, #696).

    The outer scan, protocol probes and nested description requests occupy
    independent bounded pools, so mesh/updater traffic cannot starve them.
    """
    import task_runtime

    def finished(result, error) -> None:
        if error is not None:  # discovery must never crash the daemon
            failed(str(error))
        else:
            done(result)

    runtime = task_runtime.shared()
    if runtime.submit("network_probe", runtime.scope(deadline=60.0), lambda _scope: work(), finished) is None:
        failed("task runtime is closed")


def cast_address(host: str, port: int) -> str:
    return f"{host}:{port or DEFAULT_CAST_PORT}"


def _private_ipv4(value: str) -> str | None:
    try:
        return cast_contract.validate_manual_target(value)
    except ValueError:
        return None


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
        self._selection_lock = threading.Lock()
        self._cast: list = []
        self._dlna: list = []
        self._scanned_at: float | None = None
        self._cast_seen_at: float | None = None
        self._dlna_seen_at: float | None = None
        self._periodic_scope = None
        # Catalogue scan state is exclusively reserved under the directory lock.
        self.scan_busy = False
        self._scan_again = False
        self._scan_ticket: object | None = None
        self._closing = False

    # -- scanning (background; never the owner thread) --------------------------
    def refresh(self) -> None:
        """Explicit scan: reserve one worker and at most one follow-up under lock."""
        self._request_scan(force=True)

    def refresh_if_stale(self) -> None:
        """Automatic refresh never queues behind an active probe or storms after failure."""
        self._request_scan(force=False)

    def _request_scan(self, *, force: bool) -> None:
        with self._lock:
            if self._closing:
                return
            if self.scan_busy:
                if force:
                    self._scan_again = True
                return
            if not force and self._scanned_at is not None and self._clock() - self._scanned_at < STALE_AFTER:
                return
            self.scan_busy = True
        self._launch_scan()

    def _launch_scan(self) -> None:
        # Bind callbacks to this exact reservation. Never hold the lock
        # across dispatch: the runner may complete synchronously.
        with self._lock:
            if self._closing or not self.scan_busy or self._scan_ticket is not None:
                return
            ticket = self._scan_ticket = object()
        try:
            self._run(self._source, done=lambda devices: self._finish_scan(ticket, devices),
                      failed=lambda message: self._finish_scan(ticket, failure=message),
                      domain="discovery")
        except Exception as exc:  # noqa: BLE001 - preserve catalogue on dispatch failure
            self._finish_scan(ticket, failure=type(exc).__name__)

    def _finish_scan(self, ticket, devices=None, *, failure: str | None = None) -> None:
        with self._lock:
            if self._closing or ticket is not self._scan_ticket:
                return
            self._scan_ticket = None
            now = self._clock()
            self._scanned_at = now  # back off even after a failed probe
            if failure is None:
                try:
                    merged = device_discovery_core.merge_scan_result(devices, self._cast, self._dlna)
                    # Validate both protocol results before changing either catalogue.
                    cast_rows, dlna_rows = list(merged.cast_devices), list(merged.dlna_devices)
                    if not all(isinstance(row, cast_contract.Device) for row in cast_rows):
                        raise ValueError("invalid Cast discovery result")
                    if not all(hasattr(row, "key") and hasattr(row, "host")
                               and hasattr(row, "name") and hasattr(row, "model") for row in dlna_rows):
                        raise ValueError("invalid DLNA discovery result")
                except Exception:  # noqa: BLE001 - malformed protocol data is a failed scan, not a lost reservation
                    failure = "invalid receiver discovery result"
                else:
                    for key, fresh, rows in (("cast", merged.cast_fresh, cast_rows),
                                             ("dlna", merged.dlna_fresh, dlna_rows)):
                        if not fresh:
                            continue
                        seen = getattr(self, f"_{key}_seen_at")
                        if rows:
                            setattr(self, f"_{key}_seen_at", now)
                        if rows or seen is None or now - seen >= EMPTY_GRACE:
                            setattr(self, f"_{key}", rows)
            again, self._scan_again = self._scan_again, False
            self.scan_busy = again  # reserve queued work before releasing the lock
        try:
            if failure is not None:
                error_log.log("Headless receiver scan failed", code="discovery.failed")
            else:
                self._restore()
                self._refresh_saved_name()
            self._changed()
        except Exception:  # noqa: BLE001 - publication failure must not strand scan reservations
            error_log.log("Receiver catalogue publication failed", code="discovery.failed")
        finally:
            if again:
                with self._lock:
                    launch_next = not self._closing
                    if not launch_next:
                        self.scan_busy = False
                if launch_next:
                    self._launch_scan()

    def start_periodic(self) -> None:
        """A single bounded, cancellation-aware refresh loop for the served room."""
        import task_runtime
        runtime = task_runtime.shared()
        with self._lock:
            if self._closing or self._periodic_scope is not None:
                return
            scope = runtime.scope()
            self._periodic_scope = scope

        def tick(active_scope):
            while not active_scope.wait(REFRESH_TICK):
                self.refresh_if_stale()

        if runtime.spawn_daemon("receiver-discovery-refresh", scope, tick) is None:
            scope.cancel()
            with self._lock:
                if self._periodic_scope is scope:
                    self._periodic_scope = None

    def close(self) -> None:
        with self._lock:
            self._closing = True
            self.scan_busy = self._scan_again = False
            self._scan_ticket = None
            scope, self._periodic_scope = self._periodic_scope, None
        if scope is not None:
            scope.cancel()

    def _changed(self) -> None:
        if self._on_change is not None and not self._closing:
            self._on_change()

    # -- published rows -------------------------------------------------------------
    def _bound(self) -> str:
        return str(self.owner.snapshot()["receiver"] or "")

    def _manual_hosts(self) -> list[str]:
        targets = settings.TargetSettings.from_config(self.cfg)
        saved = (*targets.cast_targets, targets.device) if not targets.device_uuid else targets.cast_targets
        return list(dict.fromkeys(host for value in saved if (host := _private_ipv4(value))))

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
        seen = {row["id"] for row in rows}
        for host in self._manual_hosts():
            address = cast_address(host, DEFAULT_CAST_PORT)
            row_id = f"cast:{address}"
            if row_id not in seen:
                rows.append({"id": row_id, "name": host, "kind": "cast", "host": host,
                             "model": "", "selectable": True, "selected": address == bound,
                             "note": "Saved manual address; not confirmed by discovery."})
        for renderer in dlna_rows:
            rows.append({"id": f"dlna:{renderer.host}:{renderer.name}", "name": renderer.name,
                         "kind": "dlna", "host": renderer.host, "model": renderer.model,
                         "selectable": True, "selected": renderer.key == bound})
        return rows

    def discovered(self) -> tuple[list, list]:
        """The raw last-known ``(cast_devices, dlna_renderers)``: a feed for other daemon parts."""
        with self._lock:
            return list(self._cast), list(self._dlna)

    def bound_name(self) -> str:
        """The bound receiver's current friendly name (the port only knows its address)."""
        bound = self._bound()
        with self._lock:
            for device in self._cast:
                if device.host and cast_address(device.host, device.port) == bound:
                    return device.name
            for renderer in self._dlna:
                if renderer.key == bound:
                    return renderer.name
        return ""

    def display_name(self) -> str:
        """What people call the bound receiver: discovered name, else saved name, else address.

        A saved value that is itself an address never counts without a UUID: it may be
        another target than the one bound."""
        bound, targets = self._bound(), self._targets()
        named = targets.device_uuid or _private_ipv4(targets.device) is None
        saved = targets.device if bound and named else ""
        return self.bound_name() or saved or bound

    def relabel(self, doc: dict | None) -> dict | None:
        """``doc`` with the bound receiver's address replaced by its name for display."""
        if not doc or doc.get("receiver") != self._bound():
            return doc
        return {**doc, "receiver": self.display_name()}

    def _refresh_saved_name(self) -> None:
        """A receiver keeps its UUID when renamed (Living Room TV -> Google TV): follow it."""
        targets = self._targets()
        name = self.bound_name()
        if not (name and targets.device_uuid and name != targets.device and self.owner.has_receiver):
            return
        with self._lock:
            same = any(d.name == name and d.uuid == targets.device_uuid for d in self._cast)
        if same:
            self._persist(name, targets.device_uuid)

    def default_view(self) -> dict:
        """The saved default receiver and, when its identity vanished, one same-named candidate.

        A replaced device (Chromecast to Google TV) has a new UUID, and a saved UUID never
        falls back to a same-named receiver on its own. The room offers the single
        candidate for the user to confirm instead.
        """
        targets = self._targets()
        saved = targets.device or ""
        if not saved:
            return {"state": "none", "name": ""}
        if self.owner.has_receiver:
            return {"state": "bound", "name": self.bound_name() or saved}
        candidate = None
        if targets.device_uuid:
            with self._lock:
                named = [d for d in self._cast if d.host and d.name == saved and d.uuid != targets.device_uuid]
                found = any(d.host and d.uuid == targets.device_uuid for d in self._cast)
            if len(named) == 1 and not found:
                row = named[0]
                candidate = {"id": f"cast:{cast_address(row.host, row.port)}", "name": row.name,
                             "model": row.model}
        return {"state": "missing", "name": saved, "candidate": candidate}

    def view(self) -> dict:
        return {"receivers": self.rows(), "receivers_scanning": self.scan_busy,
                "receiver_default": self.default_view()}

    # -- selection ---------------------------------------------------------------------
    def _make_port(self, address: str):
        """The port for a spec: ``host:port`` (cast) or a ``DLNA · name · host`` key."""
        if self._port_factory is not None:
            return self._port_factory(address)
        import receiver_ports  # engine imports stay out of a receiver-less daemon
        with self._lock:
            by_key = {r.key: r for r in self._dlna}
        port = receiver_ports.make_receiver_port(address, dlna_by_key=by_key)
        start = getattr(port, "start_polling", None)
        if start is not None:  # DLNA has no event feed: poll its transport state into the room
            start(self.owner.room.observe_receiver_status, self._changed)
        return port

    def _switch(self, address: str, name: str, uuid: str) -> None:
        # Serialize selection and persistence, including local-API interleavings.
        with self._selection_lock:
            if self._closing:
                raise PortalRequestError(409, "Receiver discovery is closing.")
            if address != self._bound():
                port = self._make_port(address)
                if not self.owner.switch_idle(port, self._retire):
                    # The candidate never became the owner. Release its local
                    # resources, including any DLNA poller, without touching
                    # the active receiver.
                    self._retire(port)
                    raise PortalRequestError(409, "Stop this cast before switching receivers.")
            self._persist(name, uuid)

    @staticmethod
    def _retire(previous) -> None:
        close = getattr(previous, "close_idle", None) or getattr(previous, "close", None)
        if close is not None:
            try:
                close()
            except Exception:  # noqa: BLE001 - report cleanup failure; never undo selection
                error_log.log("Headless receiver close failed", exc_info=True, code="cast.backend_failure")

    def _persist(self, name: str, uuid: str) -> None:
        self.cfg["device"], self.cfg["device_uuid"] = name, uuid
        self._save(self.cfg)

    def select(self, row_id: object) -> dict:
        with self._lock:
            device = next((d for d in self._cast
                           if f"cast:{cast_address(d.host, d.port)}" == row_id), None)
            renderer = next((r for r in self._dlna if f"dlna:{r.host}:{r.name}" == row_id), None)
        if device is None and renderer is not None:
            self._switch(renderer.key, renderer.name, "")
            self._changed()
            return {"selected": renderer.name}
        if device is None:
            host = next((h for h in self._manual_hosts()
                         if f"cast:{cast_address(h, DEFAULT_CAST_PORT)}" == row_id), None)
            if host is None:
                raise PortalRequestError(404, "That receiver is not available. Scan again.")
            self._switch(cast_address(host, DEFAULT_CAST_PORT), host, "")
            self._changed()
            return {"selected": host}
        self._switch(cast_address(device.host, device.port), device.name, device.uuid)
        self._changed()
        return {"selected": device.name}

    def _targets(self) -> settings.TargetSettings:
        return settings.TargetSettings.from_config(self.cfg)

    def sync_manual_target(self) -> None:
        """Follow ``cfg["device"]`` when the host added a private IPv4 target (Add receiver)."""
        targets = self._targets()
        host = _private_ipv4(targets.device) if not targets.device_uuid else None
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
        if not self.owner.has_receiver:
            targets = self._targets()
            host = _private_ipv4(targets.device) if not targets.device_uuid else None
            if host is not None:
                self._attach_saved(cast_address(host, DEFAULT_CAST_PORT), targets)
        # An attached receiver does not imply a populated catalogue.
        self.refresh()

    def _restore(self) -> None:
        """After a scan: bind the saved receiver by uuid, else by a unique name."""
        targets = self._targets()
        saved_uuid, saved = targets.device_uuid, targets.device
        if self._closing or self.owner.has_receiver or not (saved_uuid or saved):
            return
        with self._lock:
            matches = [d for d in self._cast if d.host and saved_uuid and d.uuid == saved_uuid]
            if not saved_uuid:
                matches = [d for d in self._cast if d.host and d.name == saved]
            dlna_matches = [] if saved_uuid else [r for r in self._dlna if r.name == saved]
        if len(matches) + len(dlna_matches) != 1:
            return
        if matches:
            self._attach_saved(cast_address(matches[0].host, matches[0].port), targets)
        else:
            self._attach_saved(dlna_matches[0].key, targets)

    def _attach_saved(self, address: str, expected: settings.TargetSettings) -> None:
        with self._lock:
            if self._closing:
                return
        port = self._make_port(address)
        # Adapter creation can block. Recheck the saved identity and directory
        # lifetime before publishing it, serialized with explicit selection.
        with self._selection_lock, self._lock:
            current = self._targets()
            attached = (
                not self._closing
                and (current.device, current.device_uuid) == (expected.device, expected.device_uuid)
                and self.owner.attach(port)
            )
        if not attached:
            self._retire(port)
