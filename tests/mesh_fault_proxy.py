"""A seeded, loopback-only UDP and TCP relay between mesh nodes that can break links (#9316).

Every ordered pair of nodes has its own loopback address: node *i* knows peer *j*
only as ``alias(i, j)``. A datagram *i* sends there leaves ``alias(j, i)`` for *j*'s
real address, so each side sees one stable peer address for both beacons and RPCs.
The mesh HTTP port is learned from the beacons passing through; each node's web
room port, which carries library replication, is relayed once ``expose`` names it.

``duplicate`` and ``reorder`` apply to datagrams only: TCP is a byte stream, so
for it ``drop`` refuses a whole connection and ``delay`` holds each chunk.

The seed fixes which messages are lost: every link counts each kind of message by itself from
the moment ``drop`` is called. One shared generator would be used up in whatever order the
background traffic arrives, so the same seed would lose something else on every run (#9317).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import random
import threading


@dataclass
class Faults:
    drop: float = 0.0
    delay_ms: float = 0.0
    duplicate: float = 0.0
    reorder: float = 0.0
    partitioned: bool = False


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, proxy: "FaultProxy", src: int, dst: int) -> None:
        self.proxy, self.src, self.dst = proxy, src, dst
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        if addr[0] == self.proxy.real(self.src):   # a gossiped hint may aim others here
            self.proxy.spawn(self.proxy.relay(self.src, self.dst, data))


class FaultProxy:
    def __init__(self, nodes: int, *, octet: int, port: int, seed: int = 0) -> None:
        self.nodes, self.octet, self.port = nodes, octet, port
        self.rng = random.Random(seed)
        self.seed = seed
        self._loss: dict[tuple[int, int, str], random.Random] = {}
        self.links = {(a, b): Faults() for a in range(nodes) for b in range(nodes) if a != b}
        self.forwarded = {link: 0 for link in self.links}
        self.cut_rooms: set[tuple[int, int]] = set()   # (viewer, peer) room polls a partition refused
        self.sent = {link: 0 for link in self.links}   # room bytes each (viewer, peer) received
        self.carried = 0       # every byte passed on, any link: beacons, mesh and room traffic
        self.corrupted = 0
        self._stall: dict[tuple[int, int], int] = {}
        self._corrupt: dict[tuple[int, int], int] = {}
        self._udp: dict[tuple[int, int], _Udp] = {}
        self._tcp: dict[tuple[int, int, int], asyncio.AbstractServer] = {}
        self._held: dict[tuple[int, int], bytes] = {}
        self._tasks: set[asyncio.Task] = set()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="mesh-fault-proxy", daemon=True)

    # -- addressing -------------------------------------------------------------
    def real(self, node: int) -> str:
        return f"127.{self.octet}.0.{node + 1}"

    def alias(self, viewer: int, peer: int) -> str:
        return f"127.{self.octet}.{viewer + 1}.{peer + 101}"

    def seeds(self, node: int) -> list[str]:
        return [f"{self.alias(node, j)}:{self.port}" for j in range(self.nodes) if j != node]

    # -- controls ---------------------------------------------------------------
    def _set(self, name: str, value, a: int | None, b: int | None) -> None:
        """Both directions of the a-b link; every link when *a* and *b* are omitted."""
        for (src, dst), faults in self.links.items():
            if a is None or {src, dst} == {a, b}:
                setattr(faults, name, value)

    def drop(self, rate: float, a=None, b=None) -> None:
        self._loss.clear()
        self._set("drop", rate, a, b)

    def _lost(self, src: int, dst: int, kind: str) -> bool:
        """The fate of the next *kind* of message from *src* to *dst*."""
        rng = self._loss.setdefault((src, dst, kind), random.Random(f"{self.seed}/{src}/{dst}/{kind}"))
        return rng.random() < self.links[src, dst].drop

    def delay(self, ms: float, a=None, b=None) -> None:
        self._set("delay_ms", ms, a, b)

    def duplicate(self, rate: float, a=None, b=None) -> None:
        self._set("duplicate", rate, a, b)

    def reorder(self, rate: float, a=None, b=None) -> None:
        self._set("reorder", rate, a, b)

    def partition(self, a: int, b: int) -> None:
        self._set("partitioned", True, a, b)

    def stall(self, link: tuple[int, int], at: int) -> None:
        """Hold any one room answer on *link* (viewer, peer) once it has carried *at* bytes."""
        self._stall[link] = at

    def release(self, link: tuple[int, int]) -> None:
        self._stall.pop(link, None)

    def corrupt(self, link: tuple[int, int], at: int) -> None:
        """Flip one bit of the byte *at* in the next room answer on *link* that reaches it."""
        self._corrupt[link] = at

    def heal(self) -> None:
        for link in self.links:
            self.links[link] = Faults()

    # -- lifecycle --------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self._open(), self._loop).result(10)

    async def _open(self) -> None:
        for src, dst in self.links:
            _, protocol = await self._loop.create_datagram_endpoint(
                lambda s=src, d=dst: _Udp(self, s, d), local_addr=(self.alias(src, dst), self.port))
            self._udp[src, dst] = protocol

    def expose(self, node: int, port: int) -> None:
        """Relay *node*'s TCP *port* on the alias every other node knows it by."""
        async def serve() -> None:
            for viewer in range(self.nodes):
                if viewer != node:
                    self._tcp[viewer, node, port] = await asyncio.start_server(
                        lambda r, w, s=viewer: self._pipe(s, node, port, r, w, host=True),
                        self.alias(viewer, node), port)

        asyncio.run_coroutine_threadsafe(serve(), self._loop).result(10)

    def close(self) -> None:
        if not self._thread.is_alive():
            return

        async def shut() -> None:
            for server in self._tcp.values():
                server.close()
            for protocol in self._udp.values():
                protocol.transport.close()
            held = list(self._tasks - {asyncio.current_task()})
            for task in held:
                task.cancel()
            await asyncio.gather(*held, return_exceptions=True)   # unwound before the loop stops

        asyncio.run_coroutine_threadsafe(shut(), self._loop).result(10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)
        self._loop.close()

    def spawn(self, coro) -> None:
        task = self._loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- relaying ---------------------------------------------------------------
    async def relay(self, src: int, dst: int, data: bytes) -> None:
        faults = self.links[src, dst]
        try:
            message = json.loads(data)
            port, kind = int(message["p"]), str(message.get("k"))      # port: the sender's mesh (HTTP) one
        except (ValueError, KeyError, TypeError):
            port, kind = 0, ""
        if faults.partitioned or self._lost(src, dst, kind):
            return
        if port and (dst, src, port) not in self._tcp:
            self._tcp[dst, src, port] = None       # reserved: one listener per key
            self._tcp[dst, src, port] = await asyncio.start_server(
                lambda r, w, s=dst, d=src, p=port: self._pipe(s, d, p, r, w),
                self.alias(dst, src), port)
        if self.rng.random() < faults.reorder and (src, dst) not in self._held:
            self._held[src, dst] = data            # leaves after the next datagram
            return
        if faults.delay_ms:
            await asyncio.sleep(faults.delay_ms / 1000)
        copies = [data, data] if self.rng.random() < faults.duplicate else [data]
        late = self._held.pop((src, dst), None)
        for payload in copies + ([late] if late is not None else []):
            self._udp[dst, src].transport.sendto(payload, (self.real(dst), self.port))
            self.forwarded[src, dst] += 1
            self.carried += len(payload)

    async def _pipe(self, src: int, dst: int, port: int, reader, writer, *, host: bool = False) -> None:
        """One connection from *src* to *dst*'s mesh server, or (*host*) its web room.

        The room refuses a ``Host`` that is not its own address, so there the
        request's alias is put back, as a peer on a real LAN would send it.
        """
        self._tasks.add(asyncio.current_task())
        out = None
        try:
            faults = self.links[src, dst]
            if host and faults.partitioned:
                self.cut_rooms.add((src, dst))
            if (faults.partitioned or self._lost(src, dst, "room" if host else "mesh")
                    or writer.get_extra_info("peername") is None):
                return
            upstream, out = await asyncio.open_connection(
                self.real(dst), port, local_addr=(self.alias(dst, src), 0))

            async def copy(source, sink, a: int, b: int) -> None:
                carried = 0
                while data := await source.read(65536):
                    if host and a == dst:       # the room's answer to the viewer
                        link = (src, dst)
                        at = self._corrupt.get(link)
                        if at is not None and carried <= at < carried + len(data):
                            del self._corrupt[link]
                            spot = at - carried
                            data = data[:spot] + bytes([data[spot] ^ 1]) + data[spot + 1:]
                            self.corrupted += 1
                        while (carried >= self._stall.get(link, carried + 1)
                               and not self.links[a, b].partitioned):
                            await asyncio.sleep(0.05)
                        carried += len(data)
                    faults = self.links[a, b]
                    if faults.partitioned:
                        break
                    if faults.delay_ms:
                        await asyncio.sleep(faults.delay_ms / 1000)
                    if host and a == src:
                        data = data.replace(f"Host: {self.alias(a, b)}:{port}".encode(),
                                            f"Host: {self.real(b)}:{port}".encode())
                    sink.write(data)
                    await sink.drain()
                    self.carried += len(data)
                    if host and a == dst:
                        self.sent[src, dst] += len(data)
                sink.close()

            await asyncio.gather(copy(reader, out, src, dst), copy(upstream, writer, dst, src))
        except OSError:
            pass                                   # a killed node: the peer sees a closed connection
        finally:
            self._tasks.discard(asyncio.current_task())
            writer.close()
            if out is not None:
                out.close()
