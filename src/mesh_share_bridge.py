"""Authenticated, boot-fenced mesh control for Smart Share tickets."""
from __future__ import annotations

import threading
from collections.abc import Callable

import mesh_membership as membership
import peer_protocol as protocol
import task_runtime
import mesh_share_rpc

HINT = "share-transfer-v1"
CAPABILITY = "mesh.share.revocation.v1"
RPC_KIND = "share_transfer"
TIMEOUT = 3.0


class ShareBridge:
    def __init__(self, *, clock, rpc, members, record, own, version: str,
                 call_soon: Callable, on_loop: Callable[[], bool] = lambda: False,
                 disabled=lambda _node: frozenset(), worker: mesh_share_rpc.ShareWorker | None = None) -> None:
        self.clock, self.rpc, self.members, self.record, self.own = clock, rpc, members, record, own
        self.call_soon, self.on_loop, self.disabled, self.worker = call_soon, on_loop, disabled, worker
        self.hello = protocol.local_handshake(version, caps=(CAPABILITY,))
        self._closed = False
        self.on_member_up = None
        rpc.register(RPC_KIND, self._answer, protected=True)

    def close(self) -> None:
        self._closed = True

    def on_membership_event(self, event) -> None:
        if isinstance(event, membership.NodeUp) and self.on_member_up is not None:
            self.on_member_up(event.node_id)

    def member(self, node_id: str):
        """Current live membership row, used only to open a ticketed direct pull."""
        return next((m for m in self.members() if m.node_id == node_id
                     and m.status == membership.ALIVE), None)

    def local_node_id(self) -> str:
        return self.own().node_id

    def peer_for_address(self, address: str):
        return next((m for m in self.members() if m.address == address
                     and m.status == membership.ALIVE), None)

    def _agrees(self, hello, node: str) -> bool:
        try:
            remote = protocol.parse_handshake(hello)
            return protocol.negotiate(self.hello, remote, disabled=self.disabled(node)).supports(CAPABILITY)
        except protocol.PeerCompatibilityError:
            return False

    def _envelope(self, reply: dict) -> dict:
        own = self.own()
        return {"hello": self.hello.wire(), "node": own.node_id, "boot": own.boot_id, "reply": reply}

    def _answer(self, source: str, body: object):
        if self._closed or self.worker is None or not isinstance(body, dict):
            return None
        own = self.own()
        if body.get("target") != own.node_id or body.get("target_boot") != own.boot_id:
            return None
        peer = next((m for m in self.members() if m.node_id == body.get("node")
                     and m.boot_id == body.get("boot") and m.address == source
                     and m.status == membership.ALIVE), None)
        if peer is None or not self._agrees(body.get("hello"), peer.node_id):
            return None
        try:
            reply = self.worker.handle(body.get("msg"), sender=peer.node_id, sender_ip=source)
        except Exception:  # noqa: BLE001 - never let a file operation break mesh RPC
            task_runtime.shared().errors.append(("mesh-share-ticket", RuntimeError("share ticket handler failed")))
            reply = {"ok": False, "verdict": "unavailable"}
        return self._envelope(reply)

    def send(self, node_id: str, message: dict) -> dict:
        if self.on_loop():
            raise RuntimeError("share RPC send must not block the mesh loop")
        parsed = mesh_share_rpc.parse(message)
        own = self.own()
        peer = next((m for m in self.members() if m.node_id == node_id
                     and m.status == membership.ALIVE), None)
        record = self.record(node_id)
        if (peer is None or record is None or HINT not in getattr(record, "capabilities", ())
                or record.boot_id != peer.boot_id or self.disabled(node_id) & {CAPABILITY}):
            raise ConnectionError("share source node is not available")
        body = {"hello": self.hello.wire(), "node": own.node_id, "boot": own.boot_id,
                "target": peer.node_id, "target_boot": peer.boot_id, "msg": parsed}
        done = threading.Event()
        outcome: list = []

        def replied(value, error):
            outcome.append((value, error))
            done.set()

        if self.call_soon(lambda: self.rpc.call(peer.endpoint, RPC_KIND, body, replied,
                                                timeout=TIMEOUT)) is False:
            raise ConnectionError("mesh loop refused share dispatch")
        if not done.wait(TIMEOUT + 1.0) or not outcome:
            raise ConnectionError("share source did not answer")
        value, error = outcome[0]
        current = next((m for m in self.members() if m.node_id == node_id
                        and m.status == membership.ALIVE), None)
        if (error or not isinstance(value, dict) or current is None
                or (current.boot_id, current.endpoint) != (peer.boot_id, peer.endpoint)
                or value.get("node") != peer.node_id or value.get("boot") != peer.boot_id
                or not self._agrees(value.get("hello"), peer.node_id)
                or not isinstance(value.get("reply"), dict)):
            raise ConnectionError("share source reply could not be verified")
        return value["reply"]
