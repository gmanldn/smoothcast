"""Local Torznab enrolment. Never serialize these records into shared state."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat
from typing import TYPE_CHECKING

import ipc_platform
import paths
from cache_privacy import ensure_private_directory, write_private_json_atomic

if TYPE_CHECKING:
    from torznab_transport import LocalEndpoint

MAX_ENDPOINTS = 8
MAX_BYTES = 16384


@dataclass(frozen=True)
class Enrollment:
    endpoint: LocalEndpoint
    enabled: bool

    def __post_init__(self):
        from torznab_transport import LocalEndpoint
        if not isinstance(self.endpoint, LocalEndpoint) or type(self.enabled) is not bool:
            raise ValueError("Invalid Torznab enrollment")


def _validate(entries):
    if not isinstance(entries, (tuple, list)) or len(entries) > MAX_ENDPOINTS:
        raise ValueError("Invalid Torznab enrollment")
    seen = set()
    for entry in entries:
        if not isinstance(entry, Enrollment):
            raise ValueError("Invalid Torznab enrollment")
        e = entry.endpoint
        identity = (e.service, e.indexer, e.port)
        if identity in seen:
            raise ValueError("Duplicate Torznab enrollment")
        seen.add(identity)
    return tuple(entries)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Invalid Torznab enrollment")
        result[key] = value
    return result


def _decode(raw):
    from torznab_transport import LocalEndpoint
    if len(raw) > MAX_BYTES:
        raise ValueError("Invalid Torznab enrollment")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if (not isinstance(data, dict) or set(data) != {"schema", "endpoints"}
                or type(data["schema"]) is not int or data["schema"] != 1
                or not isinstance(data["endpoints"], list)
                or len(data["endpoints"]) > MAX_ENDPOINTS):
            raise ValueError
        entries = []
        for row in data["endpoints"]:
            if not isinstance(row, dict) or set(row) != {"service", "indexer", "port", "api_key", "enabled"}:
                raise ValueError
            endpoint = LocalEndpoint(row["service"], row["indexer"], row["port"], row["api_key"])
            entries.append(Enrollment(endpoint, row["enabled"]))
        return _validate(entries)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Invalid Torznab enrollment") from None


def _check_file(metadata):
    if not stat.S_ISREG(metadata.st_mode):
        raise OSError("Unsafe Torznab enrollment storage")
    if os.name != "nt" and (metadata.st_uid != ipc_platform.current_user()
                            or stat.S_IMODE(metadata.st_mode) != 0o600
                            or metadata.st_nlink != 1):
        raise OSError("Unsafe Torznab enrollment storage")


class Registry:
    """Host-local credential storage; callers must enforce host-only admission."""

    def __init__(self, path: Path | None = None):
        self.path = path if path is not None else paths.state_dir() / "private-torznab" / "endpoints.json"

    def read(self):
        """Missing is empty; unsafe, corrupt or inaccessible is not an empty registry."""
        try:
            if self.path.parent.is_symlink() or self.path.is_symlink():
                raise OSError("Unsafe Torznab enrollment storage")
            parent = self.path.parent.stat()
            if not stat.S_ISDIR(parent.st_mode) or (os.name != "nt" and
                    (parent.st_uid != ipc_platform.current_user() or stat.S_IMODE(parent.st_mode) != 0o700)):
                raise OSError("Unsafe Torznab enrollment storage")
            flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
            fd = os.open(self.path, flags)
            # A writer's atomic replace can unlink the file we just opened (link count 0):
            # reopen for the current one rather than call the storage unsafe (#9887).
            metadata = os.fstat(fd)
            for _ in range(20):
                if metadata.st_nlink:
                    break
                os.close(fd)
                fd = os.open(self.path, flags)
                metadata = os.fstat(fd)
        except FileNotFoundError:
            return ()
        except OSError:
            raise OSError("Torznab enrollment unavailable") from None
        try:
            _check_file(metadata)
            with os.fdopen(fd, "rb", closefd=False) as handle:
                raw = handle.read(MAX_BYTES + 1)
        except OSError:
            raise OSError("Torznab enrollment unavailable") from None
        finally:
            os.close(fd)
        return _decode(raw)

    def replace(self, entries):
        """Explicit full replacement; no network requests or implicit enrolment."""
        entries = _validate(entries)
        self.edit(lambda _current: entries)

    def edit(self, change):
        """Serialize a validated read/modify/write against other local writers."""
        from store import Store

        self.read()  # refuse unsafe existing storage before creating a lock
        try:
            ensure_private_directory(self.path.parent)
            transaction = Store(self.path.with_name(self.path.name + ".admin"))
            lock = transaction.path.with_name(transaction.path.name + ".lock")
            if lock.is_symlink():
                raise OSError("Unsafe Torznab enrollment storage")
            if lock.exists():
                _check_file(lock.stat())
            with transaction._lock, transaction._advisory_lock():
                entries = _validate(change(self.read()))
                self._write(entries)
        except OSError:
            raise OSError("Could not save Torznab enrollment") from None

    def _write(self, entries):
        try:
            lock = self.path.with_name(self.path.name + ".lock")
            if lock.is_symlink():
                raise OSError("Unsafe Torznab enrollment storage")
            if lock.exists():
                _check_file(lock.stat())
            write_private_json_atomic(self.path, {"schema": 1, "endpoints": [
                {"service": e.endpoint.service, "indexer": e.endpoint.indexer,
                 "port": e.endpoint.port, "api_key": e.endpoint.api_key, "enabled": e.enabled}
                for e in entries]})
        except OSError:
            raise OSError("Could not save Torznab enrollment") from None

    def show_unverified(self) -> bool:
        """The owner's opt-in (Refs #9754). Missing, unsafe or unreadable is off."""
        path = self.path.with_name("show-unverified.json")
        try:
            if path.parent.is_symlink() or path.is_symlink():
                return False
            _check_file(path.stat())
            with path.open("rb") as handle:
                return json.loads(handle.read(64)) == {"show_unverified": True}
        except (OSError, ValueError, RecursionError):
            return False

    def set_show_unverified(self, enabled: bool):
        """A separate file, so the endpoint list keeps its strict schema."""
        try:
            if self.path.parent.is_symlink():
                raise OSError("Unsafe Torznab enrollment storage")
            write_private_json_atomic(self.path.with_name("show-unverified.json"),
                                      {"show_unverified": enabled is True})
        except OSError:
            raise OSError("Could not save Torznab enrollment") from None

    def active(self):
        return tuple(e.endpoint for e in self.read() if e.enabled)

    def still_enrolled(self, endpoint):
        from torznab_transport import LocalEndpoint
        try:
            return isinstance(endpoint, LocalEndpoint) and endpoint in self.active()
        except (OSError, ValueError):
            return False

    def summary(self):
        """Host status only; no credential or request URL in the response."""
        return tuple({"service": e.endpoint.service, "indexer": e.endpoint.indexer,
                      "port": e.endpoint.port, "enabled": e.enabled} for e in self.read())


def _identity(endpoint):
    return endpoint.service, endpoint.indexer, endpoint.port


def change(entries, action, target):
    """One lifecycle step on the list: enrol, rotate, enable, disable or remove. Pure."""
    matches = [entry for entry in entries if _identity(entry.endpoint) == _identity(target)]
    if action == "enrol":
        if matches:
            raise ValueError("Endpoint already enrolled. Use rotate to change its key.")
        return (*entries, Enrollment(target, True))
    if not matches:
        raise ValueError("Endpoint is not enrolled.")
    if action == "remove":
        return tuple(entry for entry in entries if entry not in matches)
    previous = matches[0]
    replacement = (Enrollment(target, previous.enabled) if action == "rotate" else
                   Enrollment(previous.endpoint, action == "enable"))
    return tuple(replacement if entry == previous else entry for entry in entries)
