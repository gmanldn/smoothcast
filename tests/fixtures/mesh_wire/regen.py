#!/usr/bin/env python3
"""Write the golden mesh wire frames of the current protocol (#9320).

    python3 tests/fixtures/mesh_wire/regen.py          # rewrite v<PROTOCOL_VERSION>/

Read the change rule in docs/MESH_PROTOCOL.md first. Fields may be added within a
protocol version, never repurposed or removed. A breaking change raises
PROTOCOL_VERSION, which writes a new directory: never rewrite an older one.
One file holds exactly the bytes of one message, with no trailing newline.
"""
from __future__ import annotations

from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "src"))
import mesh_acquisition_rpc as job_wire
import mesh_beacon as beacon
import mesh_model as mm
import mesh_rpc
import mesh_share_rpc as share_wire

NODE, BOOT, PEER, PEER_BOOT = "a" * 32, "c" * 32, "b" * 32, "d" * 32
JOB, DIGEST, TOKEN = "j" * 24, "e" * 64, "t" * 32


def beacons() -> dict[str, beacon.Message]:
    base = dict(node_id=NODE, boot_id=BOOT, incarnation=2, rev=7, boot_epoch=1_700_000_000,
                port=8801, nonce="0123456789abcdef")
    return {
        "hello": beacon.Message("hello", **base),
        "welcome": beacon.Message("welcome", **base, echo="fedcba9876543210",
                                  hints=(("192.168.1.30", 47602),)),
        "heartbeat": beacon.Message("heartbeat", **base),
        "goodbye": beacon.Message("goodbye", **base),
    }


def record() -> mm.NodeRecord:
    """One record that carries every type mesh_model puts on the wire."""
    return mm.NodeRecord(
        node_id=NODE, boot_id=BOOT, name="Lounge PC", version="1.2.0", incarnation=2, rev=7,
        boot_epoch=1_700_000_000, capabilities=("room", "screens"), mesh_port=8801,
        room_port=8800, addresses=("192.168.1.20",),
        targets=(mm.TargetObservation("uuid-001", "cast", "Lounge TV", state="busy",
                                      model="Chromecast", formats=("video/mp4",),
                                      age_ms=1200, owner=PEER),),
        clients=(mm.ClientSummary("p1", "controller", name="Sam"),),
        sources=(mm.SourceSummary("video", count=3, formats=("video/mp4",)),),
        edges=(mm.EdgeObservation("node", PEER, last_ok_ms=20, rtt_ms=3),))


def rpc_requests() -> dict[str, tuple[str, dict]]:
    """name -> (rpc kind, body): every kind a RpcRouter registers."""
    hello = {"proto": 1, "min_proto": 1, "app_version": "1.2.0", "caps": ["mesh.records.v1"]}
    wire = record().to_wire()
    envelope = {"node": PEER, "boot": PEER_BOOT, "target": NODE, "target_boot": BOOT}
    return {
        "ping": ("ping", {"from": PEER, "suspect": 2}),
        "pingreq": ("pingreq", {"target": NODE, "boot_id": BOOT}),
        "sync": ("sync", {"hello": hello, "hash": "0" * 64, "digest": {PEER: [PEER_BOOT, 1]}}),
        "push": ("push", {"hello": hello, "records": [wire]}),
        "acquisition-status": ("acquisition_status",
                               {**envelope, "hello": _hello("mesh.acquisition.telemetry.v1")}),
        "acquisition-job": ("acquisition_job", {
            **envelope, "hello": _hello("mesh.acquisition.assign.v1"), "msg": job_messages()["offer"]}),
        "share-transfer": ("share_transfer", {
            **envelope, "hello": _hello("mesh.share.revocation.v1"),
            "msg": share_messages()["ticket"]}),
        "public-metadata": ("public_metadata", {
            **envelope, "hello": _hello("mesh.metadata.public.v1"),
            "msg": {"v": 1, "want": [["apple:movie:123", ["artwork", "description"]]]}}),
    }


def _hello(capability: str) -> dict:
    return {"proto": 1, "min_proto": 1, "app_version": "1.2.0", "caps": [capability]}


def rpc_replies() -> dict[str, dict]:
    hello = _hello("mesh.records.v1")
    identity = {"node": NODE, "boot": BOOT}
    return {
        "ping": {"node_id": NODE, "boot_id": BOOT, "incarnation": 3},
        "pingreq": {"ok": True},
        "sync-same": {"same": True, "hello": hello},
        "sync-diff": {"same": False, "hello": hello, "records": [record().to_wire()],
                      "more": False, "digest": {NODE: [BOOT, 7]}},
        "push": {"accepted": 1, "hello": hello},
        "acquisition-status": {**identity, "hello": _hello("mesh.acquisition.telemetry.v1"),
                               "jobs": [{"id": "0" * 24, "kind": "youtube", "stage": "downloading",
                                         "received": 10, "total": 20, "rate": 5}]},
        "acquisition-job": {**identity, "hello": _hello("mesh.acquisition.assign.v1"),
                            "reply": {"ok": True, "verdict": "accepted"}},
        "share-transfer": {**identity, "hello": _hello("mesh.share.revocation.v1"),
                           "reply": {"ok": True, "verdict": "ticket", "request": TOKEN}},
        "public-metadata": {**identity, "hello": _hello("mesh.metadata.public.v1"),
                            "reply": {"state": "ready", "offers": [["apple:movie:123", (
                                '{"fields":{"description":{"confidence":0.99,"expires_at":1702592000,'
                                '"observed_at":1700000000,"source":"Apple","value":"Public synopsis."}},'
                                '"identity_id":"apple:movie:123","version":1}')]]}},
    }


def job_messages() -> dict[str, dict]:
    """Messages inside an ``acquisition_job`` request."""
    fence = {"job": JOB, "gen": 1}
    source = "abcdefghijk"
    search = "f" * 32
    return {
        "offer": job_wire.build("offer", **fence, kind="youtube", src=source,
                                key=job_wire.core.source_key("youtube", source)),
        "cancel": job_wire.build("cancel", **fence),
        "ticket": job_wire.build("ticket", **fence),
        "report": job_wire.build("report", **fence, stage=job_wire.core.STAGES[2],
                                 received=10, total=20),
        "finished": job_wire.build("finished", **fence, content=DIGEST),
        "failed": job_wire.build("failed", **fence),
        "search_start": {"t": "search_start", "id": search, "q": "paddington"},
        "search_poll": {"t": "search_poll", "id": search},
        "search_cancel": {"t": "search_cancel", "id": search},
    }


def share_messages() -> dict[str, dict]:
    """Messages inside a ``share_transfer`` request."""
    return {
        "ticket": share_wire.ticket_request("s" * 43, TOKEN),
        "revoke": share_wire.revoke_request(JOB, TOKEN),
        "backup": {"v": 1, "t": "backup", "upload": "upload-1", "name": "holiday.mp4",
                   "size": 1024, "sha256": DIGEST, "request": TOKEN},
        "media_revoke": share_wire.media_revocation_request("upload-1", DIGEST, TOKEN),
    }


def frames() -> dict[str, bytes]:
    """File name -> exact wire bytes."""
    out = {f"beacon-{name}.wire": beacon.encode(message) for name, message in beacons().items()}
    out["record.wire"] = mm.encode_record(record())
    for name, (kind, body) in rpc_requests().items():
        out[f"rpc-{name}.request.wire"] = mesh_rpc.encode_request(kind, body)
    for name, body in rpc_replies().items():
        out[f"rpc-{name}.reply.wire"] = mesh_rpc._encode_object(body)
    for prefix, messages in (("job", job_messages()), ("share", share_messages())):
        for name, message in messages.items():
            out[f"{prefix}-{name}.wire"] = mesh_rpc._encode_object(message)
    return out


def main() -> None:
    target = HERE / f"v{beacon.PROTOCOL_VERSION}"
    target.mkdir(exist_ok=True)
    for name, data in frames().items():
        (target / name).write_bytes(data)


if __name__ == "__main__":
    main()
