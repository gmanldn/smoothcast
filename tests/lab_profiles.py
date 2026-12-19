"""Versioned evidence registry for the virtual device lab's profiles (#5123).

Every fake receiver profile is listed with its protocol, evidence class and
known unknowns, so reports can separate simulated behaviour from observed
physical compatibility. Fixtures never claim physical evidence; that stays
with #208.
"""
from __future__ import annotations

from dataclasses import dataclass

from fake_receivers import FakeDlnaRenderer
from fakecast.profiles import PROFILES as CAST_PROFILES

SCHEMA_VERSION = 1
PROTOCOLS = ("dlna", "cast")
EVIDENCE_CLASSES = ("simulated", "protocol-tested", "physical")


@dataclass(frozen=True)
class Entry:
    name: str
    protocol: str
    evidence: str
    source: str
    known_unknowns: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.protocol not in PROTOCOLS or self.evidence not in EVIDENCE_CLASSES:
            raise ValueError(f"invalid lab profile {self.name}")
        if self.evidence == "physical":
            raise ValueError("fixtures cannot claim physical evidence")
        if not self.source.strip() or not self.known_unknowns:
            raise ValueError(f"lab profile {self.name} needs source and unknowns")

    @property
    def key(self) -> str:
        return f"{self.protocol}:{self.name}"


ALL: tuple[Entry, ...] = tuple(
    [Entry(n, "dlna", "protocol-tested", "tests/fake_receivers.py quirk fixture",
           ("real renderer timing and header behaviour",)) for n in FakeDlnaRenderer.PROFILES]
    + [Entry(n, "cast", "simulated", "fakecast/profiles.py published codec limits",
             ("real receiver codec support varies with hardware and display",))
       for n in CAST_PROFILES])


def entries(protocol: str) -> tuple[Entry, ...]:
    return tuple(e for e in ALL if e.protocol == protocol)


def get(protocol: str, name: str) -> Entry:
    for e in ALL:
        if e.protocol == protocol and e.name == name:
            return e
    raise KeyError(f"{protocol}:{name}")
