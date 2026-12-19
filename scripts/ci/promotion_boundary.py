"""Opt-in owner mailbox admission at the serial coordinator's idle boundary."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import time

import promotion_handoff as handoff
from promotion_mailbox import Mailbox, MailboxError

ENV = "SC_PROMOTION_MAILBOX"
MAX_SCAN = 512
LEASE_WINDOW = 120


def configured(*, environ=None, clock=time.time):
    """Load a provisioned key without exposing it in argv, logs or Git."""
    path = (os.environ if environ is None else environ).get(ENV)
    if not path:
        return None
    box = Mailbox(Path(path), bytes(32), clock=clock)
    with box._directory() as directory:
        fd = os.open("secret", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != 32):
                raise MailboxError("mailbox secret must be a private 32-byte regular file")
            secret = stream.read(33)
    if len(secret) != 32:
        raise MailboxError("mailbox secret changed while reading")
    return Boundary(Mailbox(Path(path), secret, clock=clock), clock=clock)


class Boundary:
    def __init__(self, mailbox, *, clock=time.time):
        self.mailbox = mailbox
        self.clock = clock
        self.inhibited = False
        self.until = 0
        self.grant_sha = None

    def inhibit(self):
        """After an uncertain ticket mutation, require operator reconciliation."""
        self.inhibited = True

    def _pending(self):
        with self.mailbox._directory() as directory:
            names = set()
            with os.scandir(directory) as entries:
                for entry in entries:
                    names.add(entry.name)
                    if len(names) > MAX_SCAN:
                        raise MailboxError("promotion mailbox requires owner cleanup")
            valid = []
            for name in sorted(names):
                request_id, suffix = name[:32], name[32:]
                if (suffix != ".request.json" or f"{request_id}.claim.json" in names
                        or f"{request_id}.ack.json" in names):
                    continue
                try:
                    request = self.mailbox._read(directory, name, "request")
                    handoff._check_request(request, self.clock())
                    if request["request_id"] != request_id:
                        continue
                except (OSError, MailboxError, handoff.HandoffError):
                    continue
                valid.append(request)
                if len(valid) > 1:
                    return None  # owner must resolve competing requests, not pause develop
            return valid[0] if valid else None

    def poll(self, holder, *, acquire, transfer, read_lease, read_base, log=print):
        """True means stand by; only call with no in-flight ticket mutation.

        No request means no remote calls. A failed grant is never retried;
        conservatively stand by through the possible lease lifetime. A successful
        grant may end early when a fresh observation proves its lease changed.
        """
        if self.clock() < self.until:
            if self.grant_sha is None:
                return True
            try:
                sha, data = read_lease()
                if not sha or not data or sha == self.grant_sha:
                    return True
                # A changed ref is not by itself proof that the owner released
                # the handoff. Another live lease still owns the coordinator;
                # follow its expiry and keep this process out of admission.
                expires = data.get("expires") if type(data) is dict else None
                if type(expires) is not int:
                    return True
                if expires > self.clock():
                    self.grant_sha = sha
                    self.until = expires + handoff.CLOCK_SKEW
                    return True
            except Exception:  # noqa: BLE001 - unreadable lease cannot prove release; keep admission parked
                return True
            self.until = 0
            self.grant_sha = None
        if self.inhibited:
            return False
        try:
            request = self._pending()
            if request is None or read_base() != request["base"]:
                return False
            handoff._check_request(request, self.clock())
            if not acquire(holder):
                return False
            handoff._check_request(request, self.clock())
        except Exception as exc:  # noqa: BLE001 - any doubt defers admission (fail closed)
            log(f"promotion admission deferred: {type(exc).__name__}")
            return False
        # Set the conservative deadline before calling the potentially mutating
        # transfer. A lost acknowledgement is not proof that it did not happen.
        self.until = self.clock() + LEASE_WINDOW + handoff.CLOCK_SKEW
        self.grant_sha = None
        try:
            ack = self.mailbox.serve(request["request_id"], holder, transfer=transfer,
                                     read_lease=read_lease, read_base=read_base)
            self.grant_sha = ack["lease_sha"]
            self.until = ack["lease_expires"] + handoff.CLOCK_SKEW
            log("promotion handoff granted; coordinator standing by")
        except Exception as exc:  # noqa: BLE001 - a lost acknowledgement is not proof; stand by (fail closed)
            log(f"promotion handoff uncertain; coordinator standing by: {type(exc).__name__}")
        return True
