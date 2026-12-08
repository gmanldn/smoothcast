"""Pure selective candidate planning; never qualifies a tree or moves a ref."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Ticket:
    number: int
    dependencies: frozenset[int] | None
    paths: frozenset[str] | None
    affected_tests: frozenset[str] | None
    positive_receipt: bool


@dataclass(frozen=True)
class Plan:
    eligible: tuple[int, ...]
    held: tuple[tuple[int, str], ...]


def _known_scope(values: frozenset[str] | None) -> bool:
    return values is not None and all(value and value != "*" for value in values)


def plan(tickets: tuple[Ticket, ...], staged: frozenset[int]) -> Plan:
    """Select in integrated source order, using externally validated evidence.

    Caller supplies a complete ordered inventory and transitive affected tests.
    This is necessary, not sufficient, for candidate admission: the combined
    tree must still be constructed and qualified at its exact SHA.
    """
    numbers = [ticket.number for ticket in tickets]
    if len(numbers) != len(set(numbers)) or any(n <= 0 for n in numbers):
        raise ValueError("invalid or duplicate ticket inventory")
    available = set(staged)
    eligible: list[int] = []
    held: list[tuple[int, str]] = []
    withheld: list[Ticket] = []
    for ticket in tickets:
        if ticket.number in staged:
            continue
        reason = ""
        if ticket.positive_receipt is not True:
            reason = "no positive receipt"
        elif ticket.dependencies is None:
            reason = "unknown dependencies"
        elif not ticket.dependencies <= available:
            reason = "unresolved dependencies"
        elif not _known_scope(ticket.paths) or not _known_scope(ticket.affected_tests):
            reason = "unknown scope"
        else:
            for previous in withheld:
                if not _known_scope(previous.paths) or not _known_scope(previous.affected_tests):
                    reason = f"unknown withheld scope: {previous.number}"
                    break
                if (ticket.paths & previous.paths or  # type: ignore[operator]
                        ticket.affected_tests & previous.affected_tests):  # type: ignore[operator]
                    reason = f"overlap with withheld ticket: {previous.number}"
                    break
        if reason:
            held.append((ticket.number, reason))
            withheld.append(ticket)
        else:
            eligible.append(ticket.number)
            available.add(ticket.number)
    return Plan(tuple(eligible), tuple(held))
