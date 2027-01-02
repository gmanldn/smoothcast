"""One facade that runs the whole mesh inside the app (ticket #405, "M12").

``MeshService`` owns the event loop thread, sockets, beacon, membership,
replication, roles, visibility observer, cache and browser feed, and exposes a
small thread-safe surface: ``start``/``stop``/``status``/``diagnostics``/
``view``/``subscribe``/``set_clients``/``set_screens``. It is **off by default**
(``mesh_enabled`` in config.json) until the Network UI (#403) ships, and with it
off the app behaves exactly as before: no sockets, no threads.

Containment: any failure to start is reported as ``status()['state'] ==
'unavailable'`` and never raises into the caller; exceptions inside mesh
callbacks are counted and the loop keeps running, so playback, the portal and
the GTK thread are never affected. GTK-free.
"""
from __future__ import annotations

from concurrent.futures import Future
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
import json
import math
import platform
from pathlib import Path
import random
import secrets
import threading
import time
from typing import Any

import castctl
import error_log
import mesh_beacon as mb
import mesh_acquisition_activity
import mesh_acquisition_bridge
import mesh_share_bridge
import mesh_cache
import mesh_clients
import mesh_heartbeat
import mesh_http
import mesh_membership as mem
import mesh_metadata_bridge
import mesh_model as mm
import mesh_policy
import mesh_roles
import mesh_state
import mesh_sync
import mesh_udp
import mesh_visibility as mv
import store
from mesh_rpc import RpcRouter
from mesh_state import MeshView, Subscription
import task_runtime

CACHE_SAVE_S = 30.0
MULTICAST_HINT_S = 12.0
RECOVERY_MAX_DELAY_S = 30.0
RECOVERY_STABLE_S = 30.0


def config_path() -> Path:
    import paths  # one place decides where config lives (#701)
    return paths.config_dir() / "config.json"


def load_settings(path: Path | None = None) -> dict[str, Any]:
    """Read mesh settings straight from config.json (no side effects, no GTK)."""
    import config_read  # same BOM-tolerant, size-capped reader as the other policies
    raw = config_read.read_config(path or config_path())
    raw = raw if isinstance(raw, dict) else {}

    def acquisition(key: str) -> bool:
        value = raw.get(key, True)
        if raw.get("acquisition_defaults_applied") is not True and value is False:
            return True  # Retire the legacy default-off setting on upgrade.
        return value is True

    return {"enabled": raw.get("mesh_enabled", True) is True,
            "strict": raw.get("mesh_strict") is True,
            "seeds": mb.parse_seeds(raw.get("mesh_seeds", [])
                                    if isinstance(raw.get("mesh_seeds"), list) else []),
            # Only qualified workers on the trusted mesh may execute requests.
            "remote_acquisition": acquisition("mesh_remote_acquisition"),
            "accept_acquisition": acquisition("mesh_accept_acquisition")}


def load_identity(path: Path) -> str:
    """Persistent node id (0600). Regenerated if missing or malformed."""
    try:
        value = json.loads(path.read_text()).get("node_id")
        if (isinstance(value, str) and len(value) == 32
                and all(c in "0123456789abcdefABCDEF" for c in value)):
            return value.lower()
    except (OSError, ValueError, AttributeError):
        pass
    return new_identity(path)


def new_identity(path: Path) -> str:
    node_id = secrets.token_hex(16)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Shared atomic, fsynced, owner-only writer (#701); never leave a torn identity.
    store.replace_bytes(path, json.dumps({"node_id": node_id}).encode("utf-8"))
    return node_id


@dataclass
class MeshConfig:
    bind_ip: str
    name: str = "SmoothCast"
    version: str = "0.0.0"
    room_port: int | None = None
    enabled: bool = True
    strict: bool = False
    seeds: tuple[str, ...] = ()
    state_dir: Path = field(default_factory=lambda: config_path().parent)
    cache_path: Path | None = None
    beacon_port: int = mb.DEFAULT_PORT
    multicast: bool = True
    stand_in_peers: tuple[str, ...] = ()
    discovery: Callable[[], Iterable[mv.Discovered]] = lambda: ()
    prober: mv.Prober | None = None
    on_error: Callable[[BaseException], None] | None = None
    link_acquisition_sources: tuple[str, ...] = ()
    link_activity: Callable[[], list] = lambda: []
    # Remote acquisition (#589). Off unless the app supplies a worker and/or an
    # attach hook; ``acquisition_accept`` is the operator's live opt-in.
    acquisition_worker: object | None = None
    acquisition_accept: Callable[[], bool] = lambda: False
    acquisition_attach: Callable[[object], None] | None = None
    background_diagnostics: Callable[[], dict] | None = None
    share_worker: object | None = None
    share_attach: Callable[[object], None] | None = None
    # Public catalogue facts (#10786). Both are called on a disk worker only.
    metadata_cache: Callable[[], object | None] | None = None
    metadata_consent: Callable[[], bool] = lambda: False


class MeshService:
    def __init__(self, config: MeshConfig) -> None:
        self.config = config
        self._lock = threading.RLock()
        self._input_lock = threading.Lock()
        self._retired = threading.Event()
        # Lifecycle work survives generation teardown: recovery and identity
        # regeneration both stop the old generation before building a new one.
        self._lifecycle_runtime = task_runtime.Runtime()
        self._lifecycle_scope = self._lifecycle_runtime.scope()
        self._recovery_future: Future | None = None
        self._regen_future: Future | None = None
        self._recovery_lock = threading.Lock()
        self._recovery_attempts = 0
        self._recovery_after = 0.0
        self._pending_clients: tuple | None = None
        self._pending_discovery: mesh_udp.MeshLoop | None = None
        self._retired_thread: threading.Thread | None = None
        self._retired_heartbeat: mesh_heartbeat.HeartbeatCoordinator | None = None
        self._regen_loop: mesh_udp.MeshLoop | None = None
        self.state = "stopped"          # stopped | starting | running | stopping | disabled | unavailable
        self.error = ""
        self.errors = 0
        self.primary_listeners: list = []   # called with each PrimaryChanged (#419)
        self.on_rebuilt: Callable[[], None] | None = None   # an identity restart replaced ``feed``
        self.started_at = 0.0
        self.first_peer_after: float | None = None
        self._screens: list[dict[str, Any]] = []
        self._loop: mesh_udp.MeshLoop | None = None
        self.node_id = ""
        self.cache: mesh_cache.MeshCache | None = None
        self._cache_writer: mesh_cache.CacheWriter | None = None
        self._retired_cache_writer: mesh_cache.CacheWriter | None = None
        self._probe_runtime: task_runtime.Runtime | None = None
        self.feed: mesh_clients.MeshFeed | None = None

    # -- lifecycle -----------------------------------------------------------------
    def start(self) -> bool:
        with self._lock:
            if self._retired.is_set():
                return False
            if self.state == "running":
                return True
            if self._retired_thread is not None and self._retired_thread.is_alive():
                self.state, self.error = "unavailable", "Previous mesh generation is still stopping"
                return False
            self._retired_thread = None
            if self._retired_heartbeat is not None:
                if self._retired_heartbeat.running:
                    self.state, self.error = "unavailable", "Previous mesh heartbeat is still stopping"
                    return False
                self._retired_heartbeat = None
            if self._retired_cache_writer is not None:
                if self._retired_cache_writer.thread.is_alive():
                    self.state, self.error = "unavailable", "Previous mesh cache is still stopping"
                    return False
                self._retired_cache_writer = None
            if not self.config.enabled:
                self.state = "disabled"
                return False
            self.state = "starting"
            try:
                self._build()
            except Exception as exc:               # contain every startup failure  # noqa: BLE001 - contain every startup failure
                self._teardown()
                self.state, self.error = "unavailable", f"{type(exc).__name__}: {exc}"[:200]
                return False
            self.state, self.error = "running", ""
            return not self._retired.is_set()

    def _build(self) -> None:
        cfg = self.config
        self._probe_runtime = task_runtime.Runtime()
        identity_path = cfg.state_dir / "mesh_identity.json"
        self.node_id = load_identity(identity_path)
        loop = self._loop = mesh_udp.MeshLoop("smoothcast-mesh", on_error=self._on_error)
        udp = mesh_udp.UdpTransport(loop, cfg.bind_ip, cfg.beacon_port,
                                    multicast=cfg.multicast,
                                    stand_in_peers=list(cfg.stand_in_peers))
        self._udp = udp
        http = self._http = mesh_http.HttpRpc(loop, cfg.bind_ip)
        self._transport = _Composite(udp, http)
        boot_id, epoch = secrets.token_hex(16), int(time.time())
        rng = random.Random(secrets.randbits(64))
        local = mb.LocalState(self.node_id, boot_id, epoch, http.port, rev=1)
        own = mm.NodeRecord(node_id=self.node_id, boot_id=boot_id,
                            name=mm.clean_text(cfg.name, mm.MAX_NAME, fallback="SmoothCast"),
                            version=cfg.version if _valid_version(cfg.version) else "0.0.0",
                            rev=1, boot_epoch=epoch, mesh_port=http.port,
                            room_port=cfg.room_port,
                            platform=platform.system() or "Unknown",
                            capabilities=("room", "screens", mesh_acquisition_activity.HINT,
                                          *((mesh_acquisition_bridge.HINT,)
                                            if cfg.acquisition_worker is not None
                                            or cfg.acquisition_attach is not None else ()),
                                          *((mesh_acquisition_bridge.SEARCH_HINT,)
                                            if cfg.acquisition_worker is not None and cfg.acquisition_accept()
                                            and "youtube" in cfg.link_acquisition_sources else ()), *(
                                "acquire-" + kind + "-local" for kind in ("youtube", "magnet")
                                if kind in cfg.link_acquisition_sources),
                                          *((mesh_share_bridge.HINT,)
                                            if cfg.share_worker is not None or cfg.share_attach is not None else ()),
                                          *((mesh_metadata_bridge.HINT,)
                                            if cfg.metadata_cache is not None else ())),
                            addresses=(cfg.bind_ip,))
        self.beacon = mb.Beacon(clock=loop, transport=self._transport, rng=rng, local=local,
                                on_event=self._on_beacon,
                                config=mb.BeaconConfig(seeds=cfg.seeds))
        self.membership = mem.Membership(
            clock=loop, rpc=self._make_rpc(loop), rng=rng, beacon=self.beacon,
            on_event=self._on_membership, on_regenerate=self._regenerate_identity)
        self.mesh_state = mesh_state.MeshState(own, clock=loop)
        self.publisher = mesh_state.ViewPublisher(
            clock=loop, state=self.mesh_state,
            is_alive=lambda n: self.membership.member(n) is not None,
            schedule_publication=loop.call_later_publication)
        self.replicator = mesh_sync.Replicator(
            clock=loop, rpc=self.rpc, rng=rng, beacon=self.beacon, membership=self.membership,
            state=self.mesh_state, publisher=self.publisher,
            schedule_push=loop.call_later_replication_push,
            schedule_repair=loop.call_later_replication_repair)
        self.acquisition_activity = mesh_acquisition_activity.AcquisitionActivity(
            clock=loop, rpc=self.rpc, members=self.membership.members,
            record=self.mesh_state.get, own=lambda: self.mesh_state.own,
            version=own.version, local_jobs=cfg.link_activity,
            disabled=lambda node: self.replicator.config.disabled_caps_by_peer.get(node, frozenset()))
        self.acquisition_bridge = None
        if cfg.acquisition_worker is not None or cfg.acquisition_attach is not None:
            loop_thread = lambda: threading.current_thread() is getattr(loop, "_thread", None)  # noqa: E731
            self.acquisition_bridge = mesh_acquisition_bridge.AcquisitionBridge(
                clock=loop, rpc=self.rpc, members=self.membership.members,
                record=self.mesh_state.get, own=lambda: self.mesh_state.own,
                version=own.version, call_soon=loop.call_soon_threadsafe, on_loop=loop_thread,
                disabled=lambda node: self.replicator.config.disabled_caps_by_peer.get(node, frozenset()),
                accept=cfg.acquisition_accept, worker=cfg.acquisition_worker)  # type: ignore[arg-type]
            if cfg.acquisition_attach is not None:
                cfg.acquisition_attach(self.acquisition_bridge)
        self.share_bridge = None
        if cfg.share_worker is not None or cfg.share_attach is not None:
            loop_thread = lambda: threading.current_thread() is getattr(loop, "_thread", None)  # noqa: E731
            self.share_bridge = mesh_share_bridge.ShareBridge(
                clock=loop, rpc=self.rpc, members=self.membership.members,
                record=self.mesh_state.get, own=lambda: self.mesh_state.own,
                version=own.version, call_soon=loop.call_soon_threadsafe, on_loop=loop_thread,
                disabled=lambda node: self.replicator.config.disabled_caps_by_peer.get(node, frozenset()),
                worker=cfg.share_worker)  # type: ignore[arg-type]
            if cfg.share_attach is not None:
                cfg.share_attach(self.share_bridge)
        self.metadata_bridge = None
        if cfg.metadata_cache is not None:
            self.metadata_bridge = mesh_metadata_bridge.MetadataBridge(
                clock=loop, rpc=self.rpc, members=self.membership.members,
                record=self.mesh_state.get, own=lambda: self.mesh_state.own,
                version=own.version, call_soon=loop.call_soon_threadsafe,
                cache=cfg.metadata_cache, consent=cfg.metadata_consent,
                disabled=lambda node: self.replicator.config.disabled_caps_by_peer.get(node, frozenset()))
        self.roles = mesh_roles.PrimaryTracker(
            clock=loop, own_id=self.node_id, own_epoch=epoch,
            members=lambda: [(m.node_id, m.boot_id, m.boot_epoch, m.status == mem.SUSPECT)
                             for m in self.membership.members()],
            on_change=self._on_primary)
        self.observer = mv.LocalObserver(
            clock=loop, rng=rng, source=self._observe_source, publish=self.replicator.update,
            node_edges=lambda: [(m.node_id, loop.monotonic() - m.last_heard)
                                for m in self.membership.members()],
            prober=cfg.prober or self._thread_prober)
        self.cache = mesh_cache.MeshCache(cfg.cache_path or cfg.state_dir / "mesh_cache.sqlite")
        self.cache.open()
        timing_generation = secrets.token_hex(8)
        self._cache_writer = mesh_cache.CacheWriter(
            self.cache, self._on_error,
            sample_control=lambda: mesh_cache.persist_control_timing(
                loop.timing_diagnostics, timing_generation))
        self.feed = mesh_clients.MeshFeed(self.publisher, primary=lambda: self.roles.primary)
        self.heartbeat = mesh_heartbeat.HeartbeatCoordinator(
            sample=self._heartbeat_sample, on_error=self._on_error)
        self.started_at = time.monotonic()
        self.first_peer_after = None
        loop.start()
        loop.call_soon_threadsafe(self._start_components)

    def _thread_prober(self, item: mv.Discovered,
                       done: Callable[[mv.ProbeOutcome], None]) -> Future | None:
        """Run a bounded TCP probe; retain terminal evidence if delivery is refused."""
        loop = self._loop
        runtime = self._probe_runtime
        if loop is None or runtime is None:
            done(None)
            return None
        scope = runtime.scope(deadline=mv.PROBE_TIMEOUT_S + 0.5)

        def work(scope: task_runtime.Scope) -> mv.ProbeOutcome:
            result: mv.ProbeOutcome
            try:
                if item.kind == "cast" and item.probe is not None and castctl.passive_reachable(*item.probe):
                    result = (True, None, "")
                else:
                    result = mv.connect_probe(*item.probe) if item.probe is not None else None
            except Exception:  # noqa: BLE001 - unexpected failure is not reachability evidence
                error_log.log_throttled("Mesh probe failed", "Mesh probe failed", code="network.mesh_cleanup_failed")
                return None
            return None if scope.cancelled else result

        future = runtime.submit("network", scope, work)
        if future is None:
            done(None)
            return None

        def finished(completed: Future) -> None:
            def deliver() -> None:
                if self._loop is loop and self.state == "running":
                    done(mv.probe_future_result(completed))
            if self._loop is loop:
                # On refusal the observer still owns the future and reaps it
                # during its next existing probe round.
                loop.call_soon_threadsafe(deliver)

        future.add_done_callback(finished)
        return future

    def _probe_round_now(self) -> None:
        """Run a probe round immediately (tests and the Refresh action)."""
        self.observer._probe_round()

    def _make_rpc(self, loop: mesh_udp.MeshLoop) -> RpcRouter:
        policy = mesh_policy.MeshPolicy(
            strict=self.config.strict,
            member_addresses=lambda: [m.address for m in self.membership.members()],
            is_blocked=lambda a: self.membership.is_blocked_address(a))
        self.policy = policy
        self.rpc = RpcRouter(self._transport, authorize=policy.allow, clock=loop)
        return self.rpc

    def _start_components(self) -> None:
        self.beacon.start()
        self.membership.start()
        self.replicator.start()
        self.roles.start()
        self.observer.start()
        self.acquisition_activity.start()
        if self.metadata_bridge is not None:
            self.metadata_bridge.start()
        self.heartbeat.start()
        assert self._loop is not None
        self._loop.call_later(CACHE_SAVE_S, self._save_cache)

    def stop(self, *, graceful: bool = True) -> None:
        with self._lock:
            if self.state in {"stopped", "disabled", "unavailable"}:
                self.state = "stopped" if self.state == "running" else self.state
                if self._retired.is_set():
                    self._lifecycle_runtime.shutdown(budget=0.0)
                return
            self.state = "stopping"
            loop = self._loop
            if loop is not None:
                done = threading.Event()
                # Snapshot this generation's close methods before enqueueing.
                # A delayed shutdown must never look up replacement components.
                close_steps = [self.heartbeat.stop, self.acquisition_activity.close]
                if self.acquisition_bridge is not None:
                    close_steps.append(self.acquisition_bridge.close)
                if self.share_bridge is not None:
                    close_steps.append(self.share_bridge.close)
                if self.metadata_bridge is not None:
                    close_steps.append(self.metadata_bridge.close)
                close_steps.extend((self.observer.close, self.roles.close,
                                    self.replicator.close, self.membership.close))
                if self.feed is not None:
                    close_steps.append(self.feed.close)
                close_steps.append(self.publisher.close)
                beacon = self.beacon

                def shutdown() -> None:
                    try:
                        for close in close_steps:
                            try:
                                close()
                            except Exception as exc:  # noqa: BLE001 - continue independent cleanup
                                self._on_error(exc)
                        beacon.close(graceful=graceful)
                    finally:
                        done.set()

                thread = loop._thread
                if thread is not None and not thread.is_alive():
                    # The loop has exited: no concurrent callbacks can run.
                    shutdown()
                else:
                    timer = loop.call_later(0.0, shutdown)
                    if not timer.cancelled:
                        done.wait(3.0)
            self._teardown()
            self.state = "stopped"
            if self._retired.is_set():
                # Retirement may race a recovery task that is calling stop()
                # itself; zero wait closes the runtime without self-joining.
                self._lifecycle_runtime.shutdown(budget=0.0)

    def healthy(self) -> bool:
        """Report actual event-loop progress, not merely a live thread."""
        loop = self._loop
        return self.state == "running" and loop is not None and loop.healthy()

    def retire(self) -> None:
        """Fence the owner synchronously before its asynchronous shutdown."""
        self._retired.set()
        self._lifecycle_scope.cancel()

    def request_recovery(self, on_ready: Callable[[], None]) -> bool:
        """Schedule at most one recovery; never wait on the coordinator thread."""
        with self._recovery_lock:
            if self._retired.is_set() or self.state in {"starting", "stopping", "disabled"}:
                return False
            if self._recovery_future is not None and not self._recovery_future.done():
                return False
            now = time.monotonic()
            if self.healthy():
                if now - self.started_at >= RECOVERY_STABLE_S:
                    self._recovery_attempts = 0
                    self._recovery_after = 0.0
                return False
            if now < self._recovery_after:
                return False
            self._recovery_attempts = min(6, self._recovery_attempts + 1)
            self._recovery_after = now + min(RECOVERY_MAX_DELAY_S, 2 ** (self._recovery_attempts - 1))
            future = self._lifecycle_runtime.submit(
                "network", self._lifecycle_scope,
                lambda _scope: self._recover_worker(on_ready),
                on_done=lambda _result, error: self._on_error(error) if error else None,
            )
            if future is None:
                return False
            self._recovery_future = future
            return True

    def _recover_worker(self, on_ready: Callable[[], None]) -> None:
        try:
            with self._lock:
                if self._retired.is_set() or self.healthy():
                    return
                if self.state == "running":
                    # Preserve the peer's membership during a transient outage.
                    self.stop(graceful=False)
                if not self.start():
                    return
            if not self._retired.is_set():
                on_ready()
        except Exception as exc:  # noqa: BLE001 - recovery failure is observable and retried
            self._on_error(exc)
        finally:
            with self._recovery_lock:
                # Backoff starts at completion, not at the beginning of a slow stop.
                self._recovery_after = time.monotonic() + min(
                    RECOVERY_MAX_DELAY_S, 2 ** max(0, self._recovery_attempts - 1))

    def _teardown(self) -> None:
        probe_runtime, self._probe_runtime = self._probe_runtime, None
        if probe_runtime is not None and not probe_runtime.shutdown(budget=mv.PROBE_TIMEOUT_S + 0.5):
            self._on_error(RuntimeError("Mesh probe workers exceeded their shutdown budget"))
        for name in ("_http",):
            obj = getattr(self, name, None)
            if obj is not None:
                try:
                    obj.close()
                except Exception:  # noqa: BLE001 - teardown closes everything best-effort
                    error_log.log("Mesh teardown close failed", exc_info=True, code="network.mesh_cleanup_failed")
        udp = getattr(self, "_udp", None)
        if udp is not None:
            try:
                udp.close()
            except Exception:  # noqa: BLE001 - teardown closes everything best-effort
                error_log.log("Mesh teardown close failed", exc_info=True, code="network.mesh_cleanup_failed")
        writer, self._cache_writer = self._cache_writer, None
        if writer is not None:
            if not writer.stop():
                self._retired_cache_writer = writer
                self._on_error(RuntimeError("Mesh cache exceeded its shutdown budget"))
        elif self.cache is not None:
            # Startup failed before ownership transferred to the writer.
            try:
                self.cache.close()
            except Exception:  # noqa: BLE001 - teardown closes everything best-effort
                error_log.log("Mesh teardown close failed", exc_info=True, code="network.mesh_cleanup_failed")
        self.cache = None
        beat = getattr(self, "heartbeat", None)
        if beat is not None:
            try:
                if not beat.stop():
                    self._retired_heartbeat = beat
                    self._on_error(RuntimeError("Mesh heartbeat exceeded its shutdown budget"))
            except Exception as exc:  # noqa: BLE001 - retain owner on uncertain retirement
                self._retired_heartbeat = beat
                self._on_error(exc)
        if self._loop is not None:
            loop = self._loop
            loop.stop()
            thread = loop._thread
            if thread is not None and thread.is_alive():
                self._retired_thread = thread
                self._on_error(RuntimeError("Mesh generation exceeded its shutdown budget"))
            self._loop = None
        with self._input_lock:
            self._pending_clients = None
            self._pending_discovery = None

    def restart(self, bind_ip: str) -> bool:
        """Serialize stop/start so a competing restart cannot overlap generations."""
        with self._lock:
            self.stop(graceful=True)
            # A cancelled cache writer may still be closing SQLite on a slow disk.
            # Give explicit restart a bounded grace period, without relaxing start's
            # ownership fence or increasing ordinary shutdown latency (#4866).
            writer = self._retired_cache_writer
            if writer is not None and writer.thread.is_alive():
                writer.thread.join(timeout=1.0)
            self.config.bind_ip = bind_ip
            return self.start()

    # -- internal events (loop thread) ----------------------------------------------------
    def _on_error(self, exc: BaseException) -> None:
        self.errors += 1
        self.error = f"{type(exc).__name__}: {exc}"[:200]
        if self.config.on_error is not None:
            try:
                self.config.on_error(exc)
            except Exception:  # noqa: BLE001 - an error callback must not raise
                error_log.log_throttled("Mesh error callback raised", "Mesh error callback raised", code="network.mesh_cleanup_failed")

    def _on_beacon(self, event: mb.BeaconEvent) -> None:
        if isinstance(event, mb.PeerSeen) and self.first_peer_after is None:
            self.first_peer_after = time.monotonic() - self.started_at
        self.membership.on_beacon_event(event)
        self.replicator.on_beacon_event(event)

    def _on_membership(self, event: mem.MembershipEvent) -> None:
        self.replicator.on_membership_event(event)
        if self.share_bridge is not None:
            self.share_bridge.on_membership_event(event)
        self.publisher.changed()

    def _on_primary(self, change: mesh_roles.PrimaryChanged) -> None:
        for listener in list(getattr(self, "primary_listeners", [])):
            try:
                listener(change)
            except Exception as exc:  # noqa: BLE001 - report the failure but continue listeners
                self._on_error(exc)
        writer = self._cache_writer
        if writer is not None and change.new:
            writer.submit(primary=change.new)

    def _regenerate_identity(self) -> None:
        """A clone with an earlier start owns our id: take a fresh one and restart."""
        loop = self._loop
        if loop is None or self._regen_loop is loop:
            return
        self._regen_loop = loop
        future = self._lifecycle_runtime.submit(
            "network", self._lifecycle_scope,
            lambda _scope: self._regenerate_worker(loop),
            on_done=lambda _result, error: self._on_error(error) if error else None,
        )
        if future is None:
            self._regen_loop = None
        else:
            self._regen_future = future

    def _regenerate_worker(self, loop: mesh_udp.MeshLoop) -> None:
        with self._lock:
            try:
                # A worker queued by an earlier generation may wake after an
                # explicit stop or restart. It has no authority over the new one.
                if self._retired.is_set() or self._loop is not loop or self.state != "running":
                    return
                self.stop(graceful=False)
                try:
                    new_identity(self.config.state_dir / "mesh_identity.json")
                except OSError as exc:
                    self._on_error(exc)
                    self.state = "unavailable"
                    return
                if self.start() and self.on_rebuilt is not None:
                    self.on_rebuilt()
            finally:
                if self._regen_loop is loop:
                    self._regen_loop = None

    def _save_cache(self) -> None:
        writer, loop = self._cache_writer, self._loop
        if writer is None or loop is None or self.state != "running":
            return
        writer.submit(view=self.publisher.view)
        loop.call_later(CACHE_SAVE_S, self._save_cache)

    def _observe_source(self) -> list[mv.Discovered]:
        now = self._loop.monotonic() if self._loop is not None else 0.0
        found = list(self.config.discovery())
        for screen in self._screens:
            if isinstance(screen, dict) and str(screen.get("id", "")).isalnum():
                found.append(mv.Discovered(
                    f"screen-{screen['id']}", "screen", str(screen.get("name", "Screen")),
                    now if screen.get("ready") else now - mv.READY_S - 1,
                    model="Browser", busy=screen.get("state") in {"playing", "loading"},
                    formats=("video/mp4", "audio/mpeg") if screen.get("video") else ("audio/mpeg",)))
        return found

    # -- thread-safe inputs ------------------------------------------------------------------
    def set_clients(self, participants: Iterable[dict[str, Any]],
                    screens: Iterable[dict[str, Any]]) -> None:
        """Portal roster + screens changed (any thread)."""
        loop = self._loop
        if self.state != "running" or loop is None:
            return
        people = list(participants)
        shown = list(screens)

        def apply() -> None:
            with self._input_lock:
                latest = self._pending_clients
                if latest is None or latest[0] is not loop:
                    return
                self._pending_clients = None
            if self._loop is not loop or self.state != "running":
                return
            _, current_people, current_screens = latest
            self._screens = current_screens
            self.replicator.update(clients=mesh_clients.client_summaries(
                current_people, current_screens))
            self.observer.changed()

        with self._input_lock:
            if self._loop is not loop or self.state != "running":
                return
            pending = self._pending_clients
            self._pending_clients = (loop, people, shown)
            if pending is not None and pending[0] is loop:
                return
            # MeshLoop admission never executes inline. Serialize the latch
            # and enqueue so a refusal cannot strand a newer pending roster.
            if loop.call_soon_threadsafe(apply) is False:
                self._pending_clients = None

    def discovery_changed(self) -> None:
        loop = self._loop
        if self.state != "running" or loop is None:
            return

        def apply() -> None:
            with self._input_lock:
                if self._pending_discovery is not loop:
                    return
                self._pending_discovery = None
            if self._loop is loop and self.state == "running":
                self.observer.changed()

        with self._input_lock:
            if self._loop is not loop or self.state != "running":
                return
            if self._pending_discovery is loop:
                return
            self._pending_discovery = loop
            if loop.call_soon_threadsafe(apply) is False:
                self._pending_discovery = None

    # -- reads ----------------------------------------------------------------------------------
    @property
    def view(self) -> MeshView | None:
        return self.publisher.view if self.state == "running" else None

    def subscribe(self, **kwargs: Any) -> Subscription | None:
        return self.publisher.subscribe(**kwargs) if self.state == "running" else None

    def warm_start(self) -> mesh_cache.CachedMesh | None:
        """Remembered peers/targets (call on a worker thread)."""
        return self.cache.load() if self.cache is not None and self.state == "running" else None

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"state": self.state, "error": self.error, "errors": self.errors,
                               "healthy": self.healthy(),
                               "recovery_attempts": self._recovery_attempts}
        if self.state != "running":
            return out
        view = self.publisher.view
        out.update(nodes=len(view.nodes), targets=len(view.targets()),
                   primary=self.roles.primary == self.node_id,
                   has_primary=self.roles.primary is not None)
        return out

    def heartbeat_snapshot(self) -> dict[str, Any] | None:
        """Latest dedicated-heartbeat reading, or None when no heartbeat runs."""
        if self.state != "running":
            return None
        beat = getattr(self, "heartbeat", None)
        if beat is None:
            return None
        try:
            return beat.snapshot()
        except Exception:  # noqa: BLE001 - an unreadable heartbeat means no snapshot
            return None

    def _heartbeat_sample(self) -> dict[str, Any]:
        """Read-only observation fed to the heartbeat thread (never mutates the mesh)."""
        view = self.publisher.view
        primary_id = self.roles.primary
        names = {record.node_id: record.name for record in view.nodes}
        observations = view.targets()
        nodes = len(view.nodes)
        targets = len(observations)
        ready = sum(1 for _node, target in observations if target.state == "ready")
        clients = sum(len(record.clients) for record in view.nodes)
        return {"mesh_state": self.state, "primary_id": primary_id,
                "primary_name": names.get(primary_id) if primary_id else None,
                "primary_self": primary_id == self.node_id,
                "nodes": nodes, "targets": targets, "targets_ready": ready,
                "clients": clients, "generation": view.generation,
                "activities": _heartbeat_activities(primary_id, names, nodes, targets,
                                                    ready, clients)}

    def control_pressure(self) -> bool:
        """Generation-fenced, read-only adverse control-probe signal."""
        membership = getattr(self, "membership", None)
        return (self.state == "running" and not self._retired.is_set()
                and membership is not None and membership.control_pressure()
                and self.membership is membership and self.state == "running"
                and not self._retired.is_set())

    def background_snapshot(self) -> dict | None:
        """Read only the local aggregate counters while this owner is live."""
        if self.state != "running" or self._retired.is_set():
            return None
        return _background_diagnostics(self.config.background_diagnostics)

    def diagnostics(self) -> dict[str, Any]:
        """Redacted health: counts and flags only, no names, addresses or ids."""
        out = self.status()
        if self.state != "running":
            return out
        uptime = time.monotonic() - self.started_at
        peers = len(self.membership.members())
        out.update(
            peers=peers, uptime_s=int(uptime),
            join_latency_s=None if self.first_peer_after is None else round(
                self.first_peer_after, 2),
            multicast_hint=("Multicast may be blocked on this network; add a host by address."
                            if peers == 0 and not self.config.seeds
                            and uptime > MULTICAST_HINT_S else ""),
            beacon=_public(self.beacon.stats),
            membership=_public(self.membership.stats),
            replication=_public(self.replicator.stats),
            rpc={"errors": self.rpc.errors, "denied": self.rpc.denied,
                 "rate_limited": self.rpc.rate_limited, "slow_handlers": self.rpc.timing.slow,
                 "handlers": self.rpc.timing.snapshot(),
                 "queue_delay": self._http.queue_delay.snapshot()},
            bytes={"sent": self._udp.sent_bytes, "received": self._udp.recv_bytes},
            control_timing=self._loop.timing_diagnostics() if self._loop is not None else {},
            cache=self.cache.counts() if self.cache is not None else {},
            background_transfer=self.background_snapshot(),
            threads=sorted(t.name for t in threading.enumerate()
                           if t.name.startswith("smoothcast-mesh")))
        return out


def _background_diagnostics(reader: Callable[[], dict] | None) -> dict | None:
    """Project only known aggregate counters; unavailable is not zero."""
    if reader is None:
        return None
    try:
        sample = reader()
        if not isinstance(sample, dict):
            return None
        active, sent, rate, wait = (sample.get(key) for key in (
            "active_transfers", "bytes_sent", "rate_bytes_s", "pacing_wait_s"))
        if (type(active) is not int or active < 0
                or type(sent) is not int or sent < 0
                or (rate is not None and (type(rate) is not int or rate <= 0))
                or (type(wait) is not int and type(wait) is not float)
                or not math.isfinite(wait) or wait < 0):
            return None
        return {"active_transfers": active, "bytes_sent": sent,
                "rate_bytes_s": rate, "pacing_wait_s": wait}
    except Exception:  # noqa: BLE001 - optional diagnostics must not break health reporting
        return None


def _public(stats: Any) -> dict[str, int]:
    return {k: v for k, v in vars(stats).items() if isinstance(v, int)}


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def _heartbeat_activities(primary_id: str | None, names: dict[str, str], nodes: int,
                          targets: int, ready: int, clients: int) -> list[str]:
    """Short, human-readable lines describing what the mesh is doing right now."""
    out: list[str] = []
    if primary_id is None:
        out.append("Waiting for the first node to come up")
    else:
        who = names.get(primary_id)
        out.append(f"{who} coordinates the mesh" if who else "A node coordinates the mesh")
    out.append(_plural(nodes, "node") + " online")
    if targets:
        out.append(f"{ready} of {_plural(targets, 'receiver')} ready")
    if clients:
        out.append(_plural(clients, "connected client"))
    return out


def _valid_version(value: str) -> bool:
    parts = value.split(".")
    return len(parts) == 3 and all(p.isdigit() and len(p) <= 4 for p in parts)


class _Composite:
    """Transport port: datagrams over UDP, requests over HTTP, one lifecycle."""

    def __init__(self, udp: mesh_udp.UdpTransport, http: mesh_http.HttpRpc) -> None:
        self._udp, self._http = udp, http

    @property
    def address(self) -> str:
        return self._udp.address

    def set_datagram_handler(self, handler: Any) -> None:
        self._udp.set_datagram_handler(handler)

    def set_request_handler(self, handler: Any) -> None:
        self._http.set_handler(handler)

    def send_multicast(self, payload: bytes) -> None:
        self._udp.send_multicast(payload)

    def send_unicast(self, address: str, payload: bytes) -> None:
        self._udp.send_unicast(address, payload)

    def request(self, address: str, payload: bytes, callback: Any, timeout: float = 3.0) -> None:
        self._http.request(address, payload, callback, timeout)

    def close(self) -> None:
        self._udp.close()
        self._http.close()
