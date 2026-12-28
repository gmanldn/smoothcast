"""Real clock and UDP sockets for the mesh (ticket #396).

``MeshLoop`` is one thread that owns timers and socket readers, so every mesh
callback runs serially on it (no locks inside mesh layers). ``UdpTransport``
implements ``mesh_ports.Transport`` for datagrams on one private LAN interface:
it never binds all interfaces, joins the presence multicast group on that
interface only, and drops nothing silently that could hide a bug (errors are
counted). Request/response (pinned HTTPS sync) arrives with #398 and #358;
``request`` reports ``"unsupported"`` until then.

GTK-free. The simulator in ``tests/mesh_sim.py`` stands in for both in tests.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import deque
from collections.abc import Callable
import heapq
import ipaddress
import itertools
import math
import selectors
import socket
import struct
import sys
import threading
import time
from time import thread_time_ns
from types import FunctionType, MethodType

import mesh_beacon
import mesh_model
import task_runtime
from mesh_ports import Datagram

GROUP = "239.255.83.67"
READ_SIZE = 1024                   # larger than MAX_DATAGRAM so oversize is detectable
MAX_TIMERS_PER_TURN = 64
ROUTINE_SLICE_S = 0.005
MAX_READ_PER_TURN = 64
# One source may be dispatched at most a quarter of a read turn; its excess is drained and
# dropped so a flooding peer cannot monopolise the loop or starve other peers (#1230).
MAX_READ_PER_PEER = MAX_READ_PER_TURN // 4
MAX_URGENT_PENDING = 16
# Reserved overflow for charged RPC completions, not unadmitted requests.
MAX_COMPLETION_PENDING = 16
MAX_COMPLETIONS_PER_TURN = 4
# Pending-timer ceiling (#1230). At the cap, cancelled entries are compacted away first;
# if the heap is still full the new timer is refused (returned already cancelled) and counted.
MAX_PENDING_TIMERS = 8192
MAX_URGENT_PER_TURN = 8
HEALTH_STALL_S = 5.0
_LATENCY_BUCKETS_MS = (10, 50, 100, 250)
_LANES = ("urgent_wait", "normal_lateness", "urgent_run", "normal_run", "reader_run")
SLOW_CALLBACK_MS = 50
_CALLBACK_MODULES = {
    "mesh_udp": "udp", "mesh_http": "rpc", "mesh_rpc": "rpc",
    "mesh_beacon": "beacon", "mesh_membership": "membership",
    "mesh_sync": "replication", "mesh_visibility": "discovery",
    "mesh_roles": "roles", "mesh_state": "publication",
    "mesh_clients": "publication", "mesh_service": "service",
    "mesh_acquisition_bridge": "acquisition",
}
_CALLBACK_KINDS = frozenset(_CALLBACK_MODULES.values()) | {"other"}
_SLOW_FIELDS = frozenset({"count", "wall_ms", "cpu_ms", "max_ms"})


def callback_kind(callback: Callable) -> str:
    """Only source-code allowlisted categories; never repr, args or names."""
    if type(callback) is MethodType:
        callback = callback.__func__
    if type(callback) is FunctionType:
        return _CALLBACK_MODULES.get(callback.__module__, "other")
    return "other"


def valid_slow_callbacks(value) -> bool:
    if not isinstance(value, dict) or not set(value) <= _CALLBACK_KINDS:
        return False
    for stats in value.values():
        if (not isinstance(stats, dict) or set(stats) != _SLOW_FIELDS
                or not all(type(n) is int and 0 <= n < 2**53 for n in stats.values())
                or stats["count"] < 1 or stats["max_ms"] < SLOW_CALLBACK_MS
                or stats["wall_ms"] < stats["max_ms"]
                or stats["cpu_ms"] > stats["wall_ms"]):
            return False
    return True


def valid_timer_admission(value) -> bool:
    """Fixed vocabulary; cumulative counters, not live queue depth."""
    return (isinstance(value, dict) and set(value) == {"refused", "compacted"}
            and all(type(n) is int and 0 <= n < 2**53 for n in value.values()))


class _Timer:
    __slots__ = ("cancelled", "reservation")

    def __init__(self, reservation: str | None = None) -> None:
        self.cancelled = False
        self.reservation = reservation

    def cancel(self) -> None:
        self.cancelled = True


class MeshLoop:
    """Serial event loop: timers plus socket readers on a single daemon thread."""

    def __init__(self, name: str = "smoothcast-mesh",
                 on_error: Callable[[BaseException], None] | None = None) -> None:
        self._name = name
        self._on_error = on_error
        self._lock = threading.Lock()
        self._heap: list[tuple[float, int, _Timer, Callable[[], None]]] = []
        self._counter = itertools.count()
        # Three fixed coalesced slots: publication, push, periodic repair.
        # Same deadline order and execution budget as ordinary timers.
        self._reserved_timers: dict[str, _Timer] = {}
        self._urgent: deque[tuple[float, Callable[[], None]]] = deque()
        self._completions: deque[tuple[float, Callable[[], None]]] = deque()
        # Fixed-size, process-generation counters; no dynamic callback identities.
        # Separate lock keeps diagnostic reads independent.
        self._slow_callbacks: dict[str, dict[str, int]] = {}
        self._timing_lock = threading.Lock()
        self._timing = {lane: [0] * (len(_LATENCY_BUCKETS_MS) + 1) for lane in _LANES}
        self._timing_max = dict.fromkeys(_LANES, 0)
        self._selector = selectors.DefaultSelector()
        self._wake_r, self._wake_w = socket.socketpair()
        self._wake_r.setblocking(False)
        self._wake_w.setblocking(False)
        self._selector.register(self._wake_r, selectors.EVENT_READ, None)
        self._thread: threading.Thread | None = None
        self._scope: task_runtime.Scope | None = None
        self._running = False
        self._closed = False
        self._last_progress = time.monotonic()
        self.errors = 0
        self.timers_refused = 0
        self.timers_compacted = 0

    # -- Clock port ----------------------------------------------------------
    def monotonic(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    def call_later(self, delay: float, callback: Callable[[], None]) -> _Timer:
        return self._schedule_timer(delay, callback)

    def call_later_publication(self, delay: float, callback: Callable[[], None]) -> _Timer:
        """Reserve one timer for this generation's sole view publisher."""
        return self._schedule_timer(delay, callback, reservation="publication")

    def call_later_replication_push(self, delay: float, callback: Callable[[], None]) -> _Timer:
        return self._schedule_timer(delay, callback, reservation="push")

    def call_later_replication_repair(self, delay: float, callback: Callable[[], None]) -> _Timer:
        return self._schedule_timer(delay, callback, reservation="repair")

    def _schedule_timer(self, delay: float, callback: Callable[[], None], *,
                        reservation: str | None = None) -> _Timer:
        timer = _Timer(reservation)
        with self._lock:
            if self._closed or (self._thread is not None and not self._running):
                timer.cancel()
                return timer
            held = self._reserved_timers.get(reservation) if reservation else None
            if held is not None and not held.cancelled:
                timer.cancel()
                return timer
            active = sum(not item.cancelled for item in self._reserved_timers.values())
            limit = MAX_PENDING_TIMERS + active + int(reservation is not None)
            if len(self._heap) >= limit:
                live = [e for e in self._heap if not e[2].cancelled]
                self.timers_compacted += len(self._heap) - len(live)
                heapq.heapify(live)
                self._heap[:] = live
                if len(self._heap) >= limit:
                    self.timers_refused += 1
                    timer.cancel()
                    return timer
            when = time.monotonic() + max(0.0, delay)
            # Only a new earliest deadline can shorten a blocked select().
            # The loop itself will recompute the timeout before selecting again.
            wake = not self._heap or when < self._heap[0][0]
            heapq.heappush(self._heap, (when, next(self._counter), timer, callback))
            if reservation is not None:
                self._reserved_timers[reservation] = timer
        if wake and threading.current_thread() is not self._thread:
            self._wake()
        return timer

    def call_soon_threadsafe(self, callback: Callable[[], None]) -> bool:
        """Return False on admission refusal; callers may safely retry undispatched work."""
        return not self.call_later(0.0, callback).cancelled

    def call_soon_urgent(self, callback: Callable[[], None]) -> bool:
        """Bounded reserved lane; False means not admitted, never silently queued."""
        with self._lock:
            if (self._closed or (self._thread is not None and not self._running)
                    or len(self._urgent) >= MAX_URGENT_PENDING):
                return False
            wake = not self._urgent
            self._urgent.append((time.monotonic(), callback))
        if wake and threading.current_thread() is not self._thread:
            self._wake()
        return True

    def call_soon_completion(self, callback: Callable[[], None]) -> bool:
        """Reserved overflow for already-admitted RPCs; execute on the loop only."""
        with self._lock:
            if (self._closed or (self._thread is not None and not self._running)
                    or len(self._completions) >= MAX_COMPLETION_PENDING):
                return False
            wake = not self._completions
            self._completions.append((time.monotonic(), callback))
        if wake and threading.current_thread() is not self._thread:
            self._wake()
        return True

    # -- readers ---------------------------------------------------------------
    def add_reader(self, sock: socket.socket, callback: Callable[[], None]) -> None:
        with self._lock:
            # SelectSelector can accept registrations even after close().
            # Fence retired generations explicitly on every platform.
            if self._closed:
                raise ValueError("Mesh loop is closed; create a new generation")
            sock.setblocking(False)
            self._selector.register(sock, selectors.EVENT_READ, callback)
        self._wake()

    def remove_reader(self, sock: socket.socket) -> None:
        try:
            self._selector.unregister(sock)
        except (KeyError, ValueError, OSError):
            pass

    # -- lifecycle ---------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("Mesh loop is closed; create a new generation")
            if self._thread is not None:
                return
            self._running = True
            self._last_progress = time.monotonic()
            runtime = task_runtime.shared()
            self._scope = runtime.scope()
            self._thread = runtime.spawn_daemon(self._name, self._scope, lambda _scope: self._run(), thread_name=self._name)
            if self._thread is None:
                self._running = False
                raise RuntimeError("Mesh task runtime is unavailable")

    def healthy(self, max_stall_s: float = HEALTH_STALL_S) -> bool:
        """Cheap, non-blocking progress probe; a live but wedged thread is unhealthy."""
        thread = self._thread
        return (self._running and thread is not None and thread.is_alive()
                and time.monotonic() - self._last_progress <= max_stall_s)

    def stop(self, timeout: float = 3.0) -> None:
        """Fence this generation, discard queued work and release the wake pipe."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._running = False
            thread = self._thread
            for _, _, timer, _ in self._heap:
                timer.cancel()
            self._heap.clear()
            self._reserved_timers.clear()
            self._urgent.clear()
            self._completions.clear()
        if self._scope is not None:
            self._scope.cancel()
        if thread is not None:
            self._wake()
            if thread is not threading.current_thread():
                thread.join(timeout)
        for sock in (self._wake_r, self._wake_w):
            try:
                self._selector.unregister(sock)
            except (KeyError, ValueError, OSError):
                pass
            sock.close()
        try:
            self._selector.close()
        except OSError:
            pass

    def _wake(self) -> None:
        try:
            self._wake_w.send(b"x")
        except (BlockingIOError, OSError):
            pass

    def _run(self) -> None:
        try:
            while self._running:
                with self._lock:
                    while self._heap and self._heap[0][2].cancelled:
                        heapq.heappop(self._heap)
                    timeout = (0.0 if self._urgent or self._completions else
                               max(0.0, self._heap[0][0] - time.monotonic())
                               if self._heap else 1.0)
                try:
                    events = self._selector.select(min(timeout, 1.0))
                except (OSError, ValueError) as exc:
                    # An invalid selector is not a transient callback failure.
                    # Exit instead of spinning a CPU at 100% on a dead socket.
                    if self._running:
                        self._record_error(exc)
                    return
                self._last_progress = time.monotonic()
                # A bounded urgent burst precedes routine socket/timer work.
                # Always give normal work a turn even under continuous probes.
                for _ in range(MAX_URGENT_PER_TURN):
                    with self._lock:
                        if not self._running:
                            return
                        if not self._urgent:
                            break
                        enqueued, callback = self._urgent.popleft()
                    if self._running:
                        self._guard(callback, lane="urgent", due=enqueued)
                # Receipts must not depend on a free routine timer slot.
                # Still give readers and ordinary timers a turn every batch.
                for _ in range(MAX_COMPLETIONS_PER_TURN):
                    with self._lock:
                        if not self._running:
                            return
                        if not self._completions:
                            break
                        enqueued, callback = self._completions.popleft()
                    if self._running:
                        self._guard(callback, lane="normal", due=enqueued)
                for key, _mask in events:
                    if not self._running:
                        return
                    if key.data is None:
                        try:
                            self._wake_r.recv(4096)
                        except (BlockingIOError, OSError):
                            pass
                        continue
                    self._guard(key.data, lane="reader")
                now = time.monotonic()
                # Yield to socket readers between batches of due timers.
                # Leave remaining timers in the heap; their due time forces
                # the next select to be non-blocking, preserving ordering.
                deadline = now + ROUTINE_SLICE_S
                for index in range(MAX_TIMERS_PER_TURN):
                    if not self._running:
                        return
                    with self._lock:
                        # Always allow one routine timer per turn. Yield the
                        # remaining batch on priority admission or time budget.
                        if index and (self._urgent or self._completions or time.monotonic() >= deadline):
                            break
                        if not self._heap or self._heap[0][0] > now:
                            break
                        _when, _n, timer, callback = heapq.heappop(self._heap)
                        if (timer.reservation is not None
                                and self._reserved_timers.get(timer.reservation) is timer):
                            del self._reserved_timers[timer.reservation]
                    if self._running and not timer.cancelled:
                        self._guard(callback, lane="normal", due=_when)
        finally:
            self._running = False

    def _record_error(self, exc: BaseException) -> None:
        self.errors += 1
        if self._on_error is not None:
            try:
                self._on_error(exc)
            except Exception:  # noqa: BLE001 - an error callback must not raise
                pass

    def _observe(self, lane: str, duration: float) -> None:
        ms = max(0.0, duration * 1000)
        bucket = bisect_left(_LATENCY_BUCKETS_MS, ms)
        with self._timing_lock:
            self._timing[lane][bucket] += 1
            self._timing_max[lane] = max(self._timing_max[lane], math.ceil(ms))

    def timing_diagnostics(self) -> dict:
        """Redacted cumulative histograms; reset on each loop generation.

        Normal lateness excludes intentional timer delay. Neither wait metric
        measures network transit or receiver execution.
        """
        with self._lock:
            pending = {"urgent": len(self._urgent), "normal": len(self._heap)}
            timer_admission = {"refused": self.timers_refused,
                               "compacted": self.timers_compacted}
        with self._timing_lock:
            return {"bucket_upper_ms": list(_LATENCY_BUCKETS_MS),
                    "pending": pending,
                    "timer_admission": timer_admission,
                    "histograms": {lane: {"counts": list(counts),
                                          "max_ms": self._timing_max[lane]}
                                   for lane, counts in self._timing.items()},
                    "slow_callbacks": {kind: dict(stats)
                                       for kind, stats in self._slow_callbacks.items()}}

    def _guard(self, callback: Callable[[], None], *, lane: str = "normal",
               due: float | None = None) -> None:
        started = time.monotonic()
        cpu_started = thread_time_ns()
        if due is not None:
            self._observe("urgent_wait" if lane == "urgent" else "normal_lateness",
                          started - due)
        try:
            callback()
        except Exception as exc:  # noqa: BLE001 - one bad callback never stops the loop; counted
            self._record_error(exc)
        finally:
            self._last_progress = time.monotonic()
            duration = self._last_progress - started
            self._observe(lane + "_run", duration)
            if duration * 1000 >= SLOW_CALLBACK_MS:
                wall_ms = math.ceil(duration * 1000)
                cpu_ms = min(wall_ms, max(0, (thread_time_ns() - cpu_started) // 1_000_000))
                kind = callback_kind(callback)
                with self._timing_lock:
                    stats = self._slow_callbacks.setdefault(kind, dict.fromkeys(_SLOW_FIELDS, 0))
                    stats["count"] += 1
                    stats["wall_ms"] += wall_ms
                    stats["cpu_ms"] += cpu_ms
                    stats["max_ms"] = max(stats["max_ms"], wall_ms)


def _split(address: str, default_port: int) -> tuple[str, int]:
    host, _, port = address.partition(":")
    return host, int(port) if port else default_port


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return True


class UdpTransport:
    """Datagram transport on one private IPv4 interface.

    ``stand_in_peers`` replaces multicast with unicast to a fixed list of
    ``ip:port`` strings. It exists for loopback tests on machines without a
    multicast-capable loopback; production passes ``multicast=True``.
    """

    def __init__(self, loop: MeshLoop, bind_ip: str, port: int = mesh_beacon.DEFAULT_PORT,
                 *, multicast: bool = True, group: str = GROUP,
                 stand_in_peers: list[str] | None = None) -> None:
        if not mesh_model.is_lan_address(bind_ip):
            raise ValueError("bind_ip must be a private LAN IPv4 address")
        self._loop = loop
        self._ip = bind_ip
        self._port = port
        self._group = group
        self._multicast = multicast
        self.stand_in_peers = list(stand_in_peers or [])
        self._datagram_handler: Callable[[Datagram], None] | None = None
        self.send_errors = 0
        self.sent_bytes = 0
        self.recv_bytes = 0
        self.fair_drops = 0
        self.closed = False
        self._unicast = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._group_sock: socket.socket | None = None
        try:
            self._unicast.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT") and multicast:
                self._unicast.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            self._unicast.bind((bind_ip, port))
            self._port = self._unicast.getsockname()[1]
            if multicast:
                self._setup_multicast()
        except OSError:
            self._close_sockets()
            raise
        try:
            self._loop.add_reader(self._unicast, lambda: self._read(self._unicast, False))
            if self._group_sock is not None:
                gsock = self._group_sock
                self._loop.add_reader(gsock, lambda: self._read(gsock, True))
        except (OSError, ValueError, KeyError):
            # A stopped loop generation has a closed selector: do not leak the
            # bound sockets (port stays held) when registration is refused.
            self.closed = True
            self._loop.remove_reader(self._unicast)
            self._close_sockets()
            raise

    def _setup_multicast(self) -> None:
        iface = socket.inet_aton(self._ip)
        self._unicast.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, iface)
        self._unicast.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        self._unicast.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        group_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            group_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                group_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            # POSIX: bind the group address so only this group's traffic arrives.
            # Windows cannot bind a multicast address, so it binds the interface.
            group_sock.bind((self._ip if sys.platform.startswith("win") else self._group,
                             self._port))
            membership = struct.pack("4s4s", socket.inet_aton(self._group), iface)
            group_sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        except OSError:
            group_sock.close()
            raise
        self._group_sock = group_sock

    # -- Transport port ---------------------------------------------------------
    @property
    def address(self) -> str:
        return self._ip

    @property
    def port(self) -> int:
        return self._port

    def set_datagram_handler(self, handler: Callable[[Datagram], None] | None) -> None:
        self._datagram_handler = handler

    def set_request_handler(self, handler: Callable[[str, bytes], bytes | None] | None) -> None:
        return None                                  # arrives with #398

    def send_multicast(self, payload: bytes) -> None:
        if self.closed:
            return
        if self._multicast:
            self._send(payload, (self._group, self._port))
        for peer in list(self.stand_in_peers):
            try:
                target = _split(peer, self._port)
            except ValueError:
                self.send_errors += 1                # a bad entry must not stop the fan-out
                continue
            self._send(payload, target)

    def send_unicast(self, address: str, payload: bytes) -> None:
        if self.closed:
            return
        try:
            target = _split(address, self._port)
        except ValueError:
            self.send_errors += 1
            return
        if mesh_model.is_lan_address(target[0]):
            self._send(payload, target)
        else:
            self.send_errors += 1                    # public targets are refused

    def request(self, address: str, payload: bytes,
                callback: Callable[[bytes | None, str | None], None],
                timeout: float = 3.0) -> None:
        self._loop.call_later(0.0, lambda: callback(None, "unsupported"))

    def _send(self, payload: bytes, target: tuple[str, int]) -> None:
        # Numeric hosts only: sendto() on a name would run blocking DNS on the
        # control-plane loop thread (#1230).
        if not _is_ip_literal(target[0]) or not 0 < target[1] < 65536:
            self.send_errors += 1
            return
        try:
            self._unicast.sendto(payload, target)
            self.sent_bytes += len(payload)
        except OSError:
            self.send_errors += 1

    def _read(self, sock: socket.socket, multicast: bool) -> None:
        deadline = time.monotonic() + ROUTINE_SLICE_S
        per_peer: dict[str, int] = {}
        for index in range(MAX_READ_PER_TURN):      # bound count and wall time
            if self.closed or (index and time.monotonic() >= deadline):
                return
            try:
                data, (source, _port) = sock.recvfrom(READ_SIZE)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            self.recv_bytes += len(data)
            seen = per_peer.get(source, 0) + 1
            per_peer[source] = seen
            if seen > MAX_READ_PER_PEER:
                self.fair_drops += 1
                continue
            handler = self._datagram_handler
            if handler is not None:
                try:
                    handler(Datagram(source, data, multicast))
                except Exception as exc:  # noqa: BLE001 - one poison datagram must not forfeit the turn
                    self._loop._record_error(exc)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._datagram_handler = None
        self._loop.remove_reader(self._unicast)
        if self._group_sock is not None:
            self._loop.remove_reader(self._group_sock)
        self._close_sockets()

    def _close_sockets(self) -> None:
        for sock in (self._unicast, self._group_sock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
