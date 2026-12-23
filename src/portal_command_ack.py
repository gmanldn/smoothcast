"""Durable ack path for portal commands on the command journal (#5765, parent #5757).

Wiring contract for ``portal_commands.CommandDispatcher``: call :meth:`begin` before
applying a command, :meth:`commit` after the effect succeeded (the ack is only true once
this returns) or :meth:`fail` when it raised, and :meth:`recover_uncertain` once at start-up.

The journal identity is a digest of (participant, client, command id), so a browser-supplied
id is never stored raw and two participants cannot collide. The envelope fingerprint rides in
``arg`` so a reused id with different data is a conflict, not a replay. A command that was
accepted or executing when the process died is resolved ``uncertain``: it may or may not have
run, so it is never reported as confirmed and never silently re-applied.
"""
from __future__ import annotations

import hashlib

from command_journal import CommandJournal
from command_receipt import CONFIRMED, EXECUTING, FAILED, TERMINAL, UNCERTAIN

NEW, REPLAY, CONFLICT, IN_FLIGHT = "new", "replay", "conflict", "in_flight"
RESTART_MESSAGE = "interrupted by restart; outcome unknown"


_SEP, _TAG = "\x1f", "v1"


def receipt_parts(row: dict) -> tuple[str | None, int | None, str]:
    """(session_id, revision, message) of a settled row; revision is None for plain messages."""
    parts = str(row.get("message") or "").split(_SEP, 3)
    if len(parts) == 4 and parts[0] == _TAG and parts[2].isdigit():
        return parts[1] or None, int(parts[2]), parts[3]
    return None, None, str(row.get("message") or "")


def open_acker(path: str) -> "PortalCommandAck":
    """Open the journal at ``path`` and resolve pre-restart pending commands as uncertain once."""
    ack = PortalCommandAck(CommandJournal(path))
    ack.recover_uncertain()
    return ack


def stable_id(participant_key: str | None, client_id: str, command_id: str) -> str:
    raw = "\x1f".join((participant_key or "", client_id, command_id))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:48]


class PortalCommandAck:
    def __init__(self, journal: CommandJournal) -> None:
        self._j = journal

    def close(self) -> None:
        self._j.close()

    def begin(self, participant_key: str | None, client_id: str, command_id: str,
              action: str, fingerprint: str) -> tuple[str, dict]:
        """Journal the command before it runs. Returns (state, row).

        ``new``: caller owns execution. ``replay``: already terminal, answer from ``row``.
        ``in_flight``: another attempt is executing. ``conflict``: same id, different data.
        """
        jid = stable_id(participant_key, client_id, command_id)
        row = self._j.get(jid)
        if row is None:
            row = self._j.append(jid, action, fingerprint)
            if row["arg"] == fingerprint and self._j.settle(jid, EXECUTING):
                return NEW, self._j.get(jid)
        if row["arg"] != fingerprint:
            return CONFLICT, row
        return (REPLAY if row["status"] in TERMINAL else IN_FLIGHT), row

    def commit(self, participant_key: str | None, client_id: str, command_id: str,
               message: str = "", *, session_id: str | None = None, revision: int | None = None) -> bool:
        """Ack after the effect committed. False if it was already resolved (e.g. uncertain).

        With ``revision`` the original session and revision ride with the message, so a replay
        after restart answers with what the first run returned, not the current fence.
        """
        if revision is not None:
            message = _SEP.join((_TAG, session_id or "", str(int(revision)), message))
        return self._j.settle(stable_id(participant_key, client_id, command_id), CONFIRMED, message)

    def fail(self, participant_key: str | None, client_id: str, command_id: str,
             message: str = "") -> bool:
        return self._j.settle(stable_id(participant_key, client_id, command_id), FAILED, message)

    def recover_uncertain(self) -> list[str]:
        """Resolve every pre-restart pending command as uncertain; returns their journal ids."""
        out = []
        for row in self._j.pending():
            if self._j.settle(row["command_id"], UNCERTAIN, RESTART_MESSAGE):
                out.append(row["command_id"])
        return out
