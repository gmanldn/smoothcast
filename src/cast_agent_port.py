"""Explicit daemon-side ReceiverPort adapter for the isolated fake agent (#8263).

No production routing, implicit open, replacement-agent adoption or STOP on
detach. A lost/malformed acknowledgement freezes mutations on this binding;
the caller must reconcile explicitly rather than guess the receiver outcome.
Real Cast/DLNA adapters need physical confirmation and independently owned
engine routing before this contract can be enabled in the product.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re
import stat
import threading
import uuid

import cache_privacy
import cast_agent_client as ipc


class AgentReceiverPort:
    """One explicitly observed fake session; never creates or claims a receiver."""

    def __init__(self, observed: dict, session: str, *, path=None, timeout=5.0):
        agent = observed["agent"]
        verified = ipc._observation(agent, observed)
        rows = [row for row in verified["sessions"] if row["session"] == session]
        if (agent.get("generation_fence") is not True or len(rows) != 1
                or not rows[0]["receiver"].startswith("fake:")
                or rows[0]["state"] == "ended"):
            raise ipc.AgentUnavailable("unsupported or missing explicit session binding")
        self._agent = deepcopy(verified["agent"])
        self._agent["seq"] = verified["seq"]
        self._row = deepcopy(rows[0])
        self.name = self._row["receiver"]
        self._path, self._timeout = path, timeout
        self._lock = threading.Lock()
        self._uncertain = False
        self._audio = {"volume": None, "muted": None}

    @property
    def uncertain(self) -> bool:
        with self._lock:
            return self._uncertain

    def _observe(self, generation, *, state=None, url=None):
        observed = ipc.observe_sessions(self._path, timeout=self._timeout)
        agent = observed["agent"]
        if (any(agent[key] != self._agent[key] for key in ipc._INSTANCE_FIELDS)
                or observed["seq"] < self._agent["seq"]
                or agent.get("generation_fence") is not True):
            raise ipc.AgentUnavailable("agent instance changed")
        rows = [row for row in observed["sessions"] if row["session"] == self._row["session"]]
        if len(rows) != 1:
            raise ipc.AgentUnavailable("session disappeared")
        row = rows[0]
        if (row["receiver"] != self.name or row["generation"] != generation
                or (state is not None and row["state"] != state)
                or (url is not None and row.get("stream_url") != url)):
            raise ipc.AgentUnavailable("session identity changed")
        self._row = deepcopy(row)
        self._agent["seq"] = observed["seq"]
        return row

    def _command(self, command, *, state=None, **args):
        with self._lock:
            if self._uncertain or (self._row["state"] == "ended" and command != "load"):
                return False
            generation = self._row["generation"]
            try:
                result = ipc.session_command(
                    command, {**args, "session": self._row["session"],
                              "expected_generation": generation, "op_id": uuid.uuid4().hex},
                    expected_agent=self._agent, path=self._path, timeout=self._timeout)
                if not isinstance(result, dict):
                    raise ipc.AgentUnavailable("invalid command receipt")
                if command == "load":
                    generation += 1
                    url = result.get("stream_url")
                    if (type(result.get("generation")) is not int or result["generation"] != generation
                            or not isinstance(url, str) or not url.startswith("fake://")):
                        raise ipc.AgentUnavailable("invalid load receipt")
                else:
                    url = self._row.get("stream_url")
                    if (result.get("session") != self._row["session"]
                            or result.get("receiver") != self.name
                            or type(result.get("generation")) is not int
                            or result["generation"] != generation
                            or result.get("stream_url") != url
                            or (state is not None and result.get("state") != state)):
                        raise ipc.AgentUnavailable("invalid command receipt")
                self._observe(generation, state=state, url=url)
                for key in self._audio:
                    if key in result:
                        self._audio[key] = result[key]
                return True
            except (ipc.AgentUnavailable, ValueError):
                # Even a refusal can mean the generation advanced while we were
                # disconnected. Do not silently rebind or issue another command.
                self._uncertain = True
                return False

    def load(self, media: str, start: float = 0.0) -> bool:
        return self._command("load", media=media, start=start, state="playing")

    def pause(self) -> bool:
        return self._command("pause", state="paused")

    def resume(self) -> bool:
        return self._command("resume", state="playing")

    def seek(self, position: float) -> bool:
        return self._command("seek", position=position)

    def stop(self) -> bool:
        return self._command("stop", send_stop=True, state="ended")

    def set_volume(self, level: float) -> bool:
        return self._command("set_volume", level=level)

    def set_muted(self, muted: bool) -> bool:
        return self._command("set_muted", muted=muted)

    def position(self) -> float | None:
        with self._lock:
            return None if self._uncertain else self._row.get("position")

    def duration(self) -> float | None:
        with self._lock:
            return None if self._uncertain else self._row.get("duration")

    def has_volume_control(self) -> bool:
        return not self.uncertain

    def audio(self) -> dict:
        with self._lock:
            return ({"volume": None, "muted": None} if self._uncertain
                    else dict(self._audio))

    def refresh_audio(self) -> dict:
        # The prototype observation schema does not expose audio; no guessed read.
        return self.audio()

    def close(self) -> None:
        """Detach the local binding without mutating the independent session."""
        with self._lock:
            self._uncertain = True


_REAL_RECEIVER = re.compile(r"cast:[0-9a-f]{32}")
_CHECKPOINT = frozenset({"agent", "seq", "receiver", "session", "generation", "stream_url"})
_MAX_CHECKPOINT_BYTES = 16 * 1024


def _fits_checkpoint(value: object) -> bool:
    return isinstance(value, dict) and set(value) == _CHECKPOINT


def save_checkpoint(path: Path, checkpoint: dict) -> None:
    """Atomically keep one ``RealAgentReceiverPort.checkpoint()`` as a private file.

    The stream URL carries the HLS generation token, so the file is 0600. A failed
    write raises and leaves the previous file; the caller must not assume it saved.
    """
    if (not _fits_checkpoint(checkpoint)
            or len(json.dumps(checkpoint, indent=2, sort_keys=True).encode()) > _MAX_CHECKPOINT_BYTES):
        raise ValueError("not a reattach checkpoint")
    cache_privacy.write_private_json_atomic(path, checkpoint)


def load_checkpoint(path: Path) -> dict:
    """Read a saved checkpoint whole or refuse it; never default, repair or trust it.

    Only ``RealAgentReceiverPort`` decides whether it still matches the live agent.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            getuid = getattr(os, "getuid", None)
            if (not stat.S_ISREG(info.st_mode)
                    or (getuid is not None
                        and (info.st_uid != getuid() or stat.S_IMODE(info.st_mode) & 0o077))):
                raise ipc.AgentUnavailable("reattach checkpoint file is not private")
            content = stream.read(_MAX_CHECKPOINT_BYTES + 1)
        if len(content) > _MAX_CHECKPOINT_BYTES:
            raise ipc.AgentUnavailable("oversized reattach checkpoint")
        checkpoint = json.loads(content.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ipc.AgentUnavailable("reattach checkpoint unreadable") from exc
    if not _fits_checkpoint(checkpoint):
        raise ipc.AgentUnavailable("incomplete reattach checkpoint")
    return checkpoint


class RealAgentReceiverPort(AgentReceiverPort):
    """Explicit rebind of one already-live real Cast worker (#8301).

    Needs a trusted prior checkpoint: agent identity, event sequence, stable
    ``cast:<uuid>`` target, session, generation and exact HLS URL. Never opens,
    loads or stops implicitly; only pause/resume/explicit stop reach the worker.
    Load, seek and audio are not qualified for real receivers and are refused.
    """

    def __init__(self, checkpoint: dict, *, path=None, timeout=5.0):
        if not _fits_checkpoint(checkpoint):
            raise ipc.AgentUnavailable("incomplete reattach checkpoint")
        try:
            expected = ipc._observation(checkpoint["agent"], {"seq": checkpoint["seq"], "sessions": []})
        except ValueError as exc:
            raise ipc.AgentUnavailable("invalid reattach checkpoint identity") from exc
        receiver, url = checkpoint["receiver"], checkpoint["stream_url"]
        generation = checkpoint["generation"]
        if (not isinstance(receiver, str) or not _REAL_RECEIVER.fullmatch(receiver)
                or not isinstance(checkpoint["session"], str) or not isinstance(url, str)
                or not url.startswith("http://") or type(generation) is not int
                or generation < 1 or expected["seq"] != checkpoint["seq"]):
            raise ipc.AgentUnavailable("invalid reattach checkpoint")
        observed = ipc.observe_sessions(path, timeout=timeout)
        agent = observed["agent"]
        rows = [row for row in observed["sessions"] if row["session"] == checkpoint["session"]]
        if (any(agent[key] != expected["agent"][key] for key in ipc._INSTANCE_FIELDS)
                or agent.get("generation_fence") is not True
                or observed["seq"] < checkpoint["seq"] or len(rows) != 1):
            raise ipc.AgentUnavailable("checkpoint does not match current agent")
        row = rows[0]
        if (row["receiver"] != receiver or row["generation"] != generation
                or row.get("stream_url") != url or row["state"] not in ("playing", "paused")):
            raise ipc.AgentUnavailable("checkpoint session replaced, ended or advanced")
        self._agent = deepcopy(agent)
        self._agent["seq"] = observed["seq"]
        self._row = deepcopy(row)
        self.name = receiver
        self._path, self._timeout = path, timeout
        self._lock = threading.Lock()
        self._uncertain = False
        self._audio = {"volume": None, "muted": None}

    def checkpoint(self) -> dict:
        """Export only a still-trusted live binding, never a stale recovery guess."""
        with self._lock:
            if self._uncertain or self._row["state"] not in ("playing", "paused"):
                raise ipc.AgentUnavailable("live checkpoint unavailable; reconcile explicitly")
            return {"agent": deepcopy(self._agent), "seq": self._agent["seq"],
                    "receiver": self.name, "session": self._row["session"],
                    "generation": self._row["generation"],
                    "stream_url": self._row["stream_url"]}

    def load(self, media: str, start: float = 0.0) -> bool:
        return False

    def seek(self, position: float) -> bool:
        return False

    def set_volume(self, level: float) -> bool:
        return False

    def set_muted(self, muted: bool) -> bool:
        return False

    def has_volume_control(self) -> bool:
        return False

    def refresh(self) -> dict | None:
        """Read-only refresh from current authenticated IPC; freezes on mismatch."""
        with self._lock:
            if self._uncertain:
                return None
            try:
                row = self._observe(self._row["generation"], url=self._row["stream_url"])
                if row["state"] not in ("playing", "paused"):
                    raise ipc.AgentUnavailable("session is no longer live")
                return deepcopy(row)
            except (ipc.AgentUnavailable, ValueError):
                self._uncertain = True
                return None
