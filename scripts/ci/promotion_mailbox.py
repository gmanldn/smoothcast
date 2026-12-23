"""Authenticated, one-shot same-host promotion transport; no Git mutation.

The owner provisions a private directory and a shared secret out of band. The
coordinator must only consume a request at a confirmed idle mutation boundary.
Possession of the secret is the trust boundary, not proof of certification.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
from contextlib import contextmanager

import promotion_handoff as handoff

MAX_BYTES = 4096
_POSIX_DIRFD = all(hasattr(os, n) for n in ("O_DIRECTORY", "O_NOFOLLOW", "getuid"))
NONCE = re.compile(r"[0-9a-f]{32}")


class MailboxError(RuntimeError):
    """Invalid, ambiguous or replayed message; do not transfer or retry."""


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _name(request_id, kind):
    if not isinstance(request_id, str) or not NONCE.fullmatch(request_id):
        raise MailboxError("invalid request identity")
    return f"{request_id}.{kind}.json"


class Mailbox:
    def __init__(self, directory, secret, *, clock=time.time):
        self.directory = Path(directory)
        if not self.directory.is_absolute() or not isinstance(secret, bytes) or len(secret) < 32:
            raise MailboxError("absolute private directory and 32-byte secret required")
        self._secret = secret
        self.clock = clock

    @contextmanager
    def _directory(self):
        if not _POSIX_DIRFD:  # no private-directory proof available: fail closed, never degrade
            raise MailboxError("mailbox requires POSIX directory descriptors (unavailable here)")
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise MailboxError("mailbox must be owned by this user with mode 0700")
            yield fd
        finally:
            os.close(fd)

    def _mac(self, kind, payload):
        return hmac.new(self._secret, kind.encode("ascii") + b"\0" + _canonical(payload),
                        hashlib.sha256).hexdigest()

    def _write(self, fd, name, kind, payload):
        raw = _canonical({"payload": payload, "mac": self._mac(kind, payload)})
        if len(raw) > MAX_BYTES:
            raise MailboxError("oversized promotion message")
        tmp = ".tmp-" + secrets.token_hex(16)
        handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except FileExistsError as exc:
                raise MailboxError("message already exists; never overwrite or replay") from exc
            os.fsync(fd)  # durable claim before a caller can transfer the lease
        finally:
            os.unlink(tmp, dir_fd=fd)

    def _read(self, fd, name, kind):
        # NONBLOCK prevents a hostile FIFO from blocking before the type check.
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(handle, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > MAX_BYTES):
                raise MailboxError("unsafe promotion message file")
            raw = stream.read(MAX_BYTES + 1)
        try:
            envelope = json.loads(raw)
            if (len(raw) > MAX_BYTES or type(envelope) is not dict
                    or set(envelope) != {"payload", "mac"}
                    or _canonical(envelope) != raw or not isinstance(envelope["mac"], str)
                    or not hmac.compare_digest(envelope["mac"], self._mac(kind, envelope["payload"]))):
                raise MailboxError("unauthenticated promotion message")
            return envelope["payload"]
        except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
            raise MailboxError("malformed promotion message") from exc

    def submit(self, request):
        handoff._check_request(request, self.clock())
        with self._directory() as fd:
            self._write(fd, _name(request["request_id"], "request"), "request", request)

    def claim(self, request_id):
        """Persist one irreversible claim; even an uncertain grant cannot be retried."""
        with self._directory() as fd:
            request = self._read(fd, _name(request_id, "request"), "request")
            handoff._check_request(request, self.clock())
            if request["request_id"] != request_id:
                raise MailboxError("request identity differs from filename")
            self._write(fd, _name(request_id, "claim"), "claim", request)
            return request

    def acknowledge(self, request, ack):
        handoff._check_request(request, self.clock())
        if (type(ack) is not dict or set(ack) != {"request", "lease_sha", "lease_expires"}
                or ack["request"] != request or not handoff._sha(ack["lease_sha"])
                or type(ack["lease_expires"]) is not int
                or min(ack["lease_expires"], request["deadline"]) - self.clock() < handoff.MIN_BUDGET):
            raise MailboxError("invalid acknowledgement")
        request_id = request["request_id"]
        with self._directory() as fd:
            claimed = self._read(fd, _name(request_id, "claim"), "claim")
            if claimed != request:
                raise MailboxError("acknowledgement differs from durable claim")
            self._write(fd, _name(request_id, "ack"), "ack", ack)

    def read_ack(self, request, *, read_lease, read_base):
        """Authenticate receipt, then verify live remote state without reacquisition."""
        handoff._check_request(request, self.clock())
        with self._directory() as fd:
            ack = self._read(fd, _name(request["request_id"], "ack"), "ack")
        handoff.verify(request, ack, read_lease=read_lease, read_base=read_base, clock=self.clock)
        return ack

    def serve(self, request_id, holder, *, transfer, read_lease, read_base):
        """Coordinator boundary adapter; never invoke with an outstanding mutation."""
        request = self.claim(request_id)
        ack = handoff.grant(request, holder, transfer=transfer, read_lease=read_lease,
                            read_base=read_base, clock=self.clock)
        self.acknowledge(request, ack)
        return ack
