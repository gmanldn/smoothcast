"""Light, polite sweep of this computer's own subnet for the room survey (#710). GTK-free.

Owner decision (5 December 2026): a low-rate active look at the local network is allowed
when the host leaves it on (default on). Collected per device: IP, hostname, an inferred
device type. Nothing else.

Bounds, all enforced here:

* only the private RFC1918 IPv4 subnet of this computer's own address, never wider than a /24;
* an ICMP echo (``ping -c 1``, fixed argv, no shell) at most ``RATE`` per second with jitter,
  in shuffled order, spread across the sweep; no TCP/UDP port is ever opened or probed;
* hostname from reverse DNS of the device's own private address, device type from the
  kernel neighbour table's vendor prefix looked up in a small table in this file. The MAC
  is read, mapped to a type and discarded in the same expression: it is never returned,
  stored, logged or sent anywhere, and no external service is consulted;
* one sweep every ``INTERVAL`` seconds (jittered), a passive neighbour-table read between
  sweeps, doubling back-off while the machine is loaded, skipped while the host is busy
  (a cast starting, a receiver scan in flight);
* runs on a named task-runtime daemon thread under a cancellable scope and a hard
  deadline; ``close()`` cancels it. The UI and the owner thread never wait on it.

Every OS touchpoint (neighbour table, ping, reverse DNS, load, clock, sleep) is injected, so
tests use fakes and never touch a network.
"""
from __future__ import annotations

import ipaddress
import os
import random
import socket
import subprocess
import threading
import time
from collections.abc import Callable

RATE = 3.0               # probes per second at most
JITTER_S = 0.25          # extra random delay per probe
MAX_HOSTS = 254          # a /24
INTERVAL = (300.0, 600.0)
PASSIVE_S = 60.0
FIRST_DELAY = (20.0, 60.0)
SWEEP_DEADLINE_S = 420.0
BUSY_RETRY_S = 60.0
MAX_BACKOFF_S = 1800.0
MAX_RESULTS = 256
_ARP = "/proc/net/arp"

# Vendor prefix (first three octets) -> a device type. A hint only, labelled "inferred".
OUI_TYPES = {
    "b8:27:eb": "Single-board computer", "dc:a6:32": "Single-board computer",
    "e4:5f:01": "Single-board computer", "00:0e:58": "Speaker", "b8:e9:37": "Speaker",
    "48:a6:b8": "Speaker", "3c:5a:b4": "Google device", "f4:f5:d8": "Google device",
    "f8:0f:f9": "Google device", "00:17:88": "Smart-home bridge", "fc:f1:36": "TV or screen",
    "00:09:b0": "TV or screen", "a4:77:33": "Google device", "b0:be:76": "Router or access point",
    "f0:9f:c2": "Router or access point", "24:a4:3c": "Router or access point",
}
DEFAULT_TYPE = "Network device"


def device_type(mac: str) -> str:
    """The inferred type for a MAC's vendor prefix; the MAC itself goes no further."""
    return OUI_TYPES.get(mac.strip().lower()[:8], DEFAULT_TYPE)


def sweep_network(address: str, netmask: str = "") -> ipaddress.IPv4Network | None:
    """This computer's own private subnet, capped to a /24 around its address; else None."""
    try:
        own = ipaddress.IPv4Address(address)
    except ValueError:
        return None
    if not (own.is_private and not own.is_loopback and not own.is_link_local):
        return None
    prefix = 24
    try:
        configured = ipaddress.IPv4Network(f"{address}/{netmask}", strict=False).prefixlen if netmask else 24
        prefix = max(24, configured)
    except ValueError:
        pass
    network = ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
    return network if network.is_private else None


def read_neighbours(path: str = _ARP) -> list[tuple[str, str]]:
    """Resolved ``(ip, mac)`` rows of the kernel neighbour table (Linux); empty elsewhere."""
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            lines = handle.read().splitlines()[1:]
    except OSError:
        return []
    rows = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 4 and parts[2] != "0x0" and parts[3] != "00:00:00:00:00:00":
            rows.append((parts[0], parts[3]))
    return rows


def ping(ip: str) -> None:
    """One ICMP echo with a hard timeout. The result is ignored: the neighbour table answers."""
    ipaddress.IPv4Address(ip)  # refuse anything that is not a literal address
    try:
        subprocess.run(["ping", "-c", "1", "-W", "1", "-n", ip], check=False, timeout=3,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def reverse_name(ip: str) -> str:
    try:
        return socket.gethostbyaddr(ip)[0].split(".")[0][:64]
    except (OSError, UnicodeError):
        return ""


def load_high() -> bool:
    try:
        return os.getloadavg()[0] > max(1, os.cpu_count() or 1)
    except (OSError, AttributeError):
        return False


class Sweeper:
    """Periodic, cancellable, rate-limited subnet look. ``results()`` is cheap and non-blocking."""

    def __init__(self, *, network: Callable[[], ipaddress.IPv4Network | None],
                 neighbours: Callable[[], list[tuple[str, str]]] = read_neighbours,
                 probe: Callable[[str], object] = ping, reverse: Callable[[str], str] = reverse_name,
                 busy: Callable[[], bool] = lambda: False, loaded: Callable[[], bool] = load_high,
                 clock: Callable[[], float] = time.monotonic, rng: random.Random | None = None,
                 enabled: bool = True) -> None:
        self._network, self._neighbours, self._probe, self._reverse = network, neighbours, probe, reverse
        self._busy, self._loaded, self._clock = busy, loaded, clock
        self._rng = rng or random.Random()
        self._lock = threading.Lock()
        self._enabled = enabled
        self._rows: dict[str, dict] = {}
        self._swept_at: float | None = None
        self._scope = None
        self.sweeps = 0

    # -- state ---------------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, value: bool) -> None:
        with self._lock:
            self._enabled = bool(value)
            if not value:
                self._rows, self._swept_at = {}, None  # turning it off forgets what it found

    def results(self) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._rows.values()] if self._enabled else []

    def status(self) -> dict:
        with self._lock:
            age = None if self._swept_at is None else max(0, int(self._clock() - self._swept_at))
            return {"enabled": self._enabled, "last_sweep_age_s": age, "devices": len(self._rows)}

    # -- one pass ------------------------------------------------------------------------
    def _gather(self, network: ipaddress.IPv4Network, *, name: bool) -> dict[str, dict]:
        rows: dict[str, dict] = {}
        for ip, mac in self._neighbours():
            try:
                address = ipaddress.IPv4Address(ip)
            except ValueError:
                continue
            if address in network and address.is_private and len(rows) < MAX_RESULTS:
                rows[ip] = {"ip": ip, "hostname": "", "type": device_type(mac)}  # mac dropped here
        if name:
            for ip, row in rows.items():
                known = self._rows.get(ip)
                row["hostname"] = known["hostname"] if known and known["hostname"] else self._reverse(ip)
        return rows

    def passive(self) -> None:
        """Refresh from the neighbour table alone: no packet is sent."""
        network = self._network()
        if network is None or not self._enabled:
            return
        rows = self._gather(network, name=False)
        with self._lock:
            for ip, row in rows.items():
                old = self._rows.get(ip)
                self._rows[ip] = {**row, "hostname": old["hostname"] if old else ""}
            for ip in [i for i in self._rows if i not in rows]:
                del self._rows[ip]

    def sweep(self, scope) -> bool:
        """One bounded sweep. False when skipped or cancelled; the last results are kept."""
        network = self._network()
        if network is None or not self._enabled or self._busy():
            return False
        hosts = list(network.hosts())[:MAX_HOSTS]
        self._rng.shuffle(hosts)
        for host in hosts:
            if scope.wait(1.0 / RATE + self._rng.uniform(0, JITTER_S)) or not self._enabled:
                return False
            if self._busy():
                return False
            self._probe(str(host))
        if scope.wait(1.5):  # let late ARP replies land
            return False
        rows = self._gather(network, name=True)
        with self._lock:
            if self._enabled:
                self._rows, self._swept_at = rows, self._clock()
                self.sweeps += 1
        return True

    # -- schedule ------------------------------------------------------------------------
    def run(self, scope) -> None:
        """The daemon loop: first look after a short delay, then every 5-10 minutes."""
        delay = self._rng.uniform(*FIRST_DELAY)
        backoff = 1.0
        next_sweep = delay
        elapsed = 0.0
        while True:
            step = min(PASSIVE_S, max(1.0, next_sweep - elapsed))
            if scope.wait(step):
                return
            elapsed += step
            if not self._enabled:
                continue
            if elapsed < next_sweep:
                self.passive()
                continue
            elapsed = 0.0
            if self._busy():
                next_sweep = BUSY_RETRY_S
                continue
            if self._loaded():
                backoff = min(backoff * 2, MAX_BACKOFF_S / INTERVAL[0])
                next_sweep = self._rng.uniform(*INTERVAL) * backoff
                continue
            backoff = 1.0
            self.sweep(_Joined(scope))
            next_sweep = self._rng.uniform(*INTERVAL)

    def start(self, runtime=None):
        import task_runtime
        runtime = runtime or task_runtime.shared()
        self._scope = runtime.scope()
        return runtime.spawn_daemon("lan_sweep", self._scope, self.run)

    def close(self) -> None:
        if self._scope is not None:
            self._scope.cancel()


class _Joined:
    """The loop's scope with a hard per-sweep deadline added."""

    def __init__(self, scope, deadline: float = SWEEP_DEADLINE_S) -> None:
        self._scope, self._end = scope, time.monotonic() + deadline

    def wait(self, timeout: float) -> bool:
        return self._scope.wait(max(0.0, min(timeout, self._end - time.monotonic()))) \
            or time.monotonic() >= self._end


def own_address_network(address: str) -> Callable[[], ipaddress.IPv4Network | None]:
    """Subnet of the interface that owns ``address`` (from psutil when present), /24-capped."""
    def find() -> ipaddress.IPv4Network | None:
        import network_conditions
        psutil = network_conditions._load_psutil()
        found = network_conditions._interface_for(psutil, address) if psutil is not None else None
        return sweep_network(address, found[1] if found else "")
    return find
