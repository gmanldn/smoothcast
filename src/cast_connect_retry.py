"""PyChromecast LOAD transport: connect retry (#8996, #7584, #7480) and the reply (#4858)."""
from __future__ import annotations

import contextlib
import threading
import time

CONNECT_DEADLINE_S = 20.0  # under the streamer's 30 s catt-style confirmation
CONNECT_POLL_S = 0.2
# Also the socket timeout. Two attempts must each leave the retry rule below and the
# streamer's 40 s window room; a waking TV gets no other grace since #9013.
CONNECT_WAIT_S = 9.0
CONNECT_RETRY_PAUSE_S = 0.5
# A slower first failure has spent the streamer's window: a second attempt could not
# finish inside it, or would LOAD just as the streamer gives the cast up.
CONNECT_RETRY_WITHIN_S = 10.0
# Ends the helper's error line when no connection was made, so nothing was sent to the
# receiver. The port reads it from the streamer's error detail, which keeps the tail.
CONNECT_FAILED_MARK = "[sc-connect-failed]"
LOAD_REPLY_TIMEOUT = 10.0
REFUSED_REPLIES = frozenset({"LOAD_FAILED", "INVALID_REQUEST", "ERROR"})


def retry_while_connecting(call, *, not_connected, deadline_s=CONNECT_DEADLINE_S,
                           clock=None, sleep=None):
    """Run ``call`` again while PyChromecast says the socket is (re)connecting.

    ``cast.wait`` returns on the first status, but the client can still drop into
    a reconnect before the next send; that raises ``NotConnected`` ("is
    connecting...") and used to fail the whole LOAD. Bounded by ``deadline_s``;
    any other error, or the deadline, still propagates as one clear failure.
    """
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    deadline = clock() + deadline_s
    while True:
        try:
            return call()
        except not_connected:
            if clock() >= deadline:
                raise
            sleep(CONNECT_POLL_S)


def connect_with_one_retry(build, *, clock=None, sleep=None):
    """Return ``(cast, lost_s)``: a connected ``build()``, retried once after a quick failure.

    Only the connection is repeated; no app launch or LOAD happens here. ``lost_s`` is
    the time the failed attempt cost, for the caller to take out of its later budget.
    Giving up raises ``ConnectionError`` ending in ``CONNECT_FAILED_MARK``.
    """
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    started = attempt_started = clock()
    for last in (False, True):
        cast = None
        try:
            cast = build()
            cast.wait(timeout=CONNECT_WAIT_S)
            return cast, attempt_started - started
        except Exception as exc:  # noqa: BLE001 - any failure before the first send is a connect failure
            if cast is not None:
                with contextlib.suppress(Exception):
                    cast.disconnect(timeout=0)
            if last or clock() - started > CONNECT_RETRY_WITHIN_S:
                raise ConnectionError(f"{exc} {CONNECT_FAILED_MARK}") from exc
        sleep(CONNECT_RETRY_PAUSE_S)
        attempt_started = clock()


def reply_data(args):
    """Reply payload from a request callback: 13 passes (data), 14 (success, data)."""
    if len(args) == 1:
        return args[0]
    return args[1] if len(args) == 2 and args[0] is True else None


def load_and_await(load, controller, *, not_connected):
    """Send ``load(callback)`` and raise if the receiver explicitly refuses that LOAD.

    Without a refusal the streamer's confirmation window decides, as before: silence,
    a cancelled (superseded) load and every other reply are not failures here.
    """
    answered = threading.Event()
    replies = []

    def received(*args):
        data = reply_data(args)
        if isinstance(data, dict):  # an unsent attempt reports no payload
            replies.append(data)
            answered.set()

    retry_while_connecting(lambda: load(received), not_connected=not_connected)
    deadline = time.monotonic() + LOAD_REPLY_TIMEOUT
    if answered.wait(LOAD_REPLY_TIMEOUT) and replies[0].get("type") in REFUSED_REPLIES:
        raise RuntimeError(f"receiver refused the LOAD ({replies[0]['type']})")
    controller.block_until_active(timeout=max(0.0, deadline - time.monotonic()))
