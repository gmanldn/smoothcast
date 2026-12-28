"""Admit a staged APT repository only if it cannot replay or roll back the last known good (#5167).

Pure text checks over Release and Packages; the caller supplies both the previous and the
candidate pair and decides what to publish. Never signs, fetches or touches apt state.
"""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re

_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


class AdmissionError(ValueError):
    """The candidate repository must not be published."""


def _fields(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and not key.startswith(" "):
            out.setdefault(key.strip(), value.strip())
    return out


def _when(fields: dict[str, str], key: str) -> datetime:
    try:
        stamp = parsedate_to_datetime(fields[key])
    except (KeyError, TypeError, ValueError):
        raise AdmissionError(f"missing or invalid {key}") from None
    if stamp.tzinfo is None:
        raise AdmissionError(f"{key} has no timezone")
    return stamp.astimezone(timezone.utc)


def _version(packages: str) -> tuple[int, int, int]:
    stanzas = [s for s in re.split(r"\n\s*\n", packages.strip()) if s.strip()]
    if len(stanzas) != 1:
        raise AdmissionError("Packages must describe exactly one package")
    value = _fields(stanzas[0]).get("Version", "")
    match = _VERSION.fullmatch(value)
    if not match:
        raise AdmissionError("package version is not strict MAJOR.MINOR.PATCH")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def admit(previous: tuple[str, str] | None, candidate: tuple[str, str], *, now: datetime) -> str:
    """Return the candidate version, or raise :class:`AdmissionError`."""
    release, packages = _fields(candidate[0]), candidate[1]
    date, valid = _when(release, "Date"), _when(release, "Valid-Until")
    if date > now:
        raise AdmissionError("Release Date is in the future")
    if valid <= now:
        raise AdmissionError("Release has expired")
    version = _version(packages)
    if previous is not None:
        old = _fields(previous[0])
        if old.get("Suite") != release.get("Suite"):
            raise AdmissionError("suite changed between releases")
        if date <= _when(old, "Date"):
            raise AdmissionError("replay: Release is not newer than the last known good")
        if version < _version(previous[1]):
            raise AdmissionError("downgrade: package version is lower than the last known good")
    return ".".join(map(str, version))
