"""Durable direct peer pulls for Smart Share pool entries.

Control tickets are issued by the pnode; this module owns the direct data path.
The receiver commits each bounded range before acknowledging its offset and
publishes only after validating the complete SHA-256.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
from typing import Callable

import mesh_acquisition_transfer
import mesh_model
import portal_upload_identity
import store

CHUNK = 1 << 20
MAX_BYTES = (1 << 53) - 1
_JOB = re.compile(r"[A-Za-z0-9_-]{8,64}\Z")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_NODE = re.compile(r"[0-9a-f]{32}\Z")
_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)\Z")


class ShareTransferError(RuntimeError):
    """The peer transfer is invalid, interrupted or not verifiable."""


class ShareSender:
    """Issue and revoke recipient-IP-scoped tickets on the existing sender."""

    def __init__(self, sender: mesh_acquisition_transfer.TransferServer) -> None:
        self.sender = sender

    def issue(self, job: str, path: Path, size: int, digest: str,
              recipient_node: str, recipient_ip: str, *,
              verified_stat: tuple[int, int, int] | None = None) -> dict:
        if (not _JOB.fullmatch(job or "") or type(size) is not int or not 0 < size <= MAX_BYTES
                or not _SHA.fullmatch(digest or "") or not _NODE.fullmatch(recipient_node or "")
                or not mesh_model.is_lan_address(recipient_ip)):
            raise ShareTransferError("invalid peer share identity")
        source = Path(path)
        try:
            identity = portal_upload_identity._content_stat(source)
        except (OSError, ValueError) as exc:
            raise ShareTransferError("shared source is not available") from exc
        if identity[0] != size or (verified_stat is not None and identity != verified_stat):
            raise ShareTransferError("shared source changed before the peer ticket was issued")
        if verified_stat is None:
            sha = hashlib.sha256()
            counted = 0
            try:
                with source.open("rb") as stream:
                    while block := stream.read(CHUNK):
                        sha.update(block)
                        counted += len(block)
            except OSError as exc:
                raise ShareTransferError("shared source is not available") from exc
            if counted != size or sha.hexdigest() != digest:
                raise ShareTransferError("shared source changed before the peer ticket was issued")
        token = self.sender.register(job, source, size, recipient_ip=recipient_ip)
        return {"job": job, "port": self.sender.port, "token": token,
                "size": size, "sha256": digest, "recipient_node": recipient_node}

    def issue_source(self, job: str, source, size: int, digest: str,
                     recipient_node: str, recipient_ip: str) -> dict:
        """Issue a direct ticket backed by a live authenticated browser range source."""
        if (not _JOB.fullmatch(job or "") or type(size) is not int or not 0 < size <= MAX_BYTES
                or not _SHA.fullmatch(digest or "") or not _NODE.fullmatch(recipient_node or "")):
            raise ShareTransferError("invalid browser share identity")
        try:
            token = self.sender.register_source(job, source, size, recipient_ip=recipient_ip)
        except ValueError as exc:
            raise ShareTransferError("browser share source is unavailable") from exc
        return {"job": job, "port": self.sender.port, "token": token,
                "size": size, "sha256": digest, "recipient_node": recipient_node}

    def revoke(self, job: str) -> None:
        self.sender.revoke(job)


class ShareReceiver:
    """Persist acknowledged chunks and atomically publish an exact verified file."""

    def __init__(self, directory: Path, *, connect=http.client.HTTPConnection,
                 on_ack: Callable[[int, int], None] | None = None) -> None:
        self.directory = Path(directory)
        self.connect = connect
        self.on_ack = on_ack or (lambda _offset, _total: None)

    def receive(self, host: str, port: int, job: str, token: str, destination: Path, *,
                size: int, sha256: str, timeout: float = 10.0,
                cancelled: Callable[[], bool] = lambda: False) -> Path:
        if (not mesh_model.is_lan_address(host) or type(port) is not int or not 1 <= port <= 65535
                or not _JOB.fullmatch(job or "") or not _TOKEN.fullmatch(token or "")
                or type(size) is not int or not 0 < size <= MAX_BYTES
                or not _SHA.fullmatch(sha256 or "")):
            raise ShareTransferError("invalid peer transfer ticket")
        destination = Path(destination)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Keep the private partial beside the destination so final publication
        # is one same-filesystem atomic rename.
        part = destination.with_name(destination.name + ".part")
        metadata = part.with_suffix(".json")
        identity = {"job": job, "size": size, "sha256": sha256}
        state = self._load(part, metadata, identity)
        offset = state["offset"]
        while offset < size:
            if cancelled():
                raise ShareTransferError("peer transfer cancelled")
            conn = self.connect(host, port, timeout=timeout)
            try:
                headers = {"Range": f"bytes={offset}-"} if offset else {}
                conn.request("GET", f"/acq/{job}/{token}", headers=headers)
                reply = conn.getresponse()
                expected_status = 206 if offset else 200
                if reply.status != expected_status:
                    raise ShareTransferError(f"source refused range at {offset} ({reply.status})")
                length = reply.getheader("Content-Length")
                if not isinstance(length, str) or not length.isdecimal() or int(length) != size - offset:
                    raise ShareTransferError("source returned an invalid chunk length")
                if offset:
                    match = _RANGE.fullmatch(reply.getheader("Content-Range") or "")
                    if (match is None or tuple(map(int, match.groups())) !=
                            (offset, size - 1, size)):
                        raise ShareTransferError("source returned an invalid resume range")
                with part.open("ab" if offset else "wb") as output:
                    while offset < size:
                        if cancelled():
                            raise ShareTransferError("peer transfer cancelled")
                        wanted = min(CHUNK, size - offset)
                        block = self._read_exact(reply, wanted)
                        if len(block) != wanted:
                            raise ConnectionError("source disconnected before the next durable chunk")
                        output.write(block)
                        output.flush()
                        os.fsync(output.fileno())
                        state["chunks"].append(hashlib.sha256(block).hexdigest())
                        offset += len(block)
                        state["offset"] = offset
                        state["updated_at"] = identity
                        store.replace_bytes(metadata, json.dumps(state, separators=(",", ":")).encode(),
                                            durable=True)
                        self.on_ack(offset, size)
                break
            except (OSError, http.client.HTTPException, ValueError) as exc:
                raise ShareTransferError("peer transfer interrupted; retry resumes at the saved offset") from exc
            finally:
                conn.close()
        if cancelled():
            raise ShareTransferError("peer transfer cancelled")
        digest = hashlib.sha256()
        with part.open("rb") as stream:
            while block := stream.read(CHUNK):
                digest.update(block)
        if part.stat().st_size != size or digest.hexdigest() != sha256:
            part.unlink(missing_ok=True)
            metadata.unlink(missing_ok=True)
            raise ShareTransferError("received file does not match its advertised SHA-256")
        store.promote_file(part, destination)
        metadata.unlink(missing_ok=True)
        return destination

    @staticmethod
    def _read_exact(reply, count: int) -> bytes:
        blocks = []
        remaining = count
        while remaining:
            block = reply.read(remaining)
            if not block:
                break
            blocks.append(block)
            remaining -= len(block)
        return b"".join(blocks)

    @staticmethod
    def _load(part: Path, metadata: Path, identity: dict) -> dict:
        try:
            state = json.loads(metadata.read_text("utf-8"))
            offset = state.get("offset")
            chunks = state.get("chunks")
            if (any(state.get(key) != value for key, value in identity.items())
                    or type(offset) is not int or not 0 <= offset <= identity["size"]
                    or not isinstance(chunks, list) or len(chunks) != (offset + CHUNK - 1) // CHUNK
                    or any(not isinstance(value, str) or not _SHA.fullmatch(value) for value in chunks)
                    or not part.is_file() or part.stat().st_size < offset):
                raise ValueError("invalid resume record")
            with part.open("rb") as stream:
                for index, expected in enumerate(chunks):
                    block = stream.read(min(CHUNK, offset - index * CHUNK))
                    if hashlib.sha256(block).hexdigest() != expected:
                        raise ValueError("durable chunk changed")
            if part.stat().st_size != offset:
                with part.open("r+b") as stream:
                    stream.truncate(offset)
                    stream.flush()
                    os.fsync(stream.fileno())
            return state
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            part.unlink(missing_ok=True)
            metadata.unlink(missing_ok=True)
            state = {**identity, "offset": 0, "chunks": []}
            store.replace_bytes(metadata, json.dumps(state, separators=(",", ":")).encode(), durable=True)
            return state
