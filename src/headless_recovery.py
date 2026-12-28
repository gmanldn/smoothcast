"""One-click cast recovery for the windowless owner (#3579, #3062, #2007). GTK-free leaf.

The desktop's ``RetryController`` reads a window; the daemon has none, so this
module holds the same offer for ``HeadlessOwner`` and reuses the shared rules
unchanged: ``cast_recovery.plan_recovery`` chooses the option, ``web_recovery``
decides whether it is still safe and builds the public view the room page
renders, ``retry_component`` labels it. Nothing here touches a receiver; the
owner re-enters its normal play path (claim, LOAD, status watch).

What the daemon can honestly offer today: the attached port always transcodes
over HLS and is the only receiver it knows, so the planner never proposes a
conversion or another receiver here. A retry resumes at the stream's last
confirmed second (``headless_position``, the desktop tracker's rule, #3631).
A (receiver, mode) pair that failed twice for the same media is not offered again,
except that a TV which did not answer counts for nothing and is always offered (#9047).
"""
from __future__ import annotations

import cast_recovery
import retry_component
import web_recovery

MODE = "transcode"  # CastReceiverPort always runs the HLS transcode session
TRIED_LIMIT = 16
UNREACHABLE = "The TV didn't answer. Check it is on, then Try again."  # cast.load_unreachable (#9047)


class Recovery:
    def __init__(self) -> None:
        self.pending: web_recovery.Pending | None = None
        self.token = 0  # failure counter: a newer failure retires older offers
        self._media: str | None = None
        self._tried: list[tuple[str, str]] = []  # failures of ``_media`` before the latest

    def failed(self, media: str, receiver: str, identity, message: str | None, *,
               position: float | None = None, duration: float | None = None) -> None:
        """Plan the one offer for a failed LOAD or a failed/lost playback; never raises."""
        if media != self._media:
            self._media, self._tried = media, []
        # Nothing reached an unanswering TV, so it says nothing about this media on it:
        # the message asks for Try again, which therefore never runs out (#9047).
        unreachable = message == UNREACHABLE
        plan = cast_recovery.plan_recovery(cast_recovery.FailureContext(
            device=receiver, mode=MODE, stage="transfer",
            error_code=cast_recovery.classify_message(message), position=position,
            duration=duration,
            tried=() if unreachable else tuple(self._tried)))
        if not unreachable:
            self._tried = (self._tried + [(receiver, MODE)])[-TRIED_LIMIT:]
        self.token += 1
        option = plan.primary
        self.pending = None if option is None or not receiver else web_recovery.Pending(
            self.token, media, plan.position, option.kind, option.device, receiver, identity,
            retry_component.action_label(option.kind, option.device), option.reason)

    def clear(self) -> None:
        """A new play or a stop: the failed cast is no longer the latest thing."""
        self.pending = None

    def _refusal(self, facts: dict) -> str | None:
        return web_recovery.refusal(self.pending, current_token=self.token, busy=False, **facts)

    def offer(self, facts: dict) -> dict | None:
        """The room-page view (``status.cast_recovery``), or None when stale or unsafe."""
        pending = self.pending
        return web_recovery.public_offer(pending, self._refusal(facts) if pending else None)

    def take(self, token: object, facts: dict) -> tuple[web_recovery.Pending | None, str | None]:
        """The offer for ``token`` once (one click, one attempt), or a refusal message."""
        if self.pending is None or token != self.pending.token:
            return None, web_recovery.STALE
        reason = self._refusal(facts)
        if reason is not None:
            return None, reason
        pending, self.pending = self.pending, None
        return pending, None
