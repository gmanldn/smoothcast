"""mDNS for the loopback mesh cluster (#9317): a shared directory stands in for the multicast group.

It replaces only zeroconf's three classes, so ``peer_discovery.PeerDirectory``
runs as shipped. Registering writes a record, unregistering (the goodbye) removes
it, and a SIGKILLed node's record stays behind, as a real cache holds it until
its TTL. A viewer reaches peer *j* at the fault proxy's alias, never directly.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import threading


def install(directory: str, aliases: dict[str, str]) -> None:
    """Patch ``peer_discovery``; *aliases* maps a peer's real address to this node's view of it."""
    import peer_discovery

    group = Path(directory)

    def path(name: str) -> Path:
        return group / f"{name}.json"

    class ServiceInfo:
        def __init__(self, type_, name, *, addresses, port, properties, **_ignored):
            self.name, self.port = name, port
            self.addresses = [socket.inet_ntoa(a) for a in addresses]
            self.properties = dict(properties)

        def parsed_addresses(self):
            return [aliases.get(a, a) for a in self.addresses]

    def load(name: str):
        try:
            data = json.loads(path(name).read_text("utf-8"))
        except (OSError, ValueError):
            return None
        return ServiceInfo(None, name, addresses=[socket.inet_aton(a) for a in data["addresses"]],
                           port=data["port"], properties=data["properties"])

    class Zeroconf:
        def __init__(self, *_args, **_kwargs):
            pass

        def register_service(self, info):
            part = group / f".{os.getpid()}.part"
            part.write_text(json.dumps({"addresses": info.addresses, "port": info.port,
                                        "properties": info.properties}), "utf-8")
            os.replace(part, path(info.name))

        update_service = register_service

        def unregister_service(self, info):
            path(info.name).unlink(missing_ok=True)

        def get_service_info(self, _type, name, timeout=0):
            return load(name)

        def close(self):
            pass

    class ServiceBrowser:
        def __init__(self, zeroconf, service_type, *, listener):
            self._stop = threading.Event()

            def browse():
                seen: dict[str, int] = {}
                while not self._stop.wait(0.2):
                    now = {p.stem: p.stat().st_mtime_ns for p in group.glob("*.json")}
                    for name in seen.keys() - now.keys():
                        listener.remove_service(zeroconf, service_type, name)
                    for name, stamp in now.items():
                        if seen.get(name) != stamp:
                            listener.add_service(zeroconf, service_type, name)
                    seen = now

            self._thread = threading.Thread(target=browse, daemon=True)
            self._thread.start()

        def cancel(self):
            self._stop.set()
            self._thread.join(2)

    peer_discovery.Zeroconf, peer_discovery.ServiceInfo = Zeroconf, ServiceInfo
    peer_discovery.ServiceBrowser = ServiceBrowser
    peer_discovery._PRIVATE_NETWORKS += (peer_discovery.ipaddress.ip_network("127.0.0.0/8"),)
