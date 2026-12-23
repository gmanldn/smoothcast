"""PyChromecast LOAD transport: reconnect retry (#7584, #7480) and the reply (#4858)."""
from __future__ import annotations

import threading
import time

CONNECT_DEADLINE_S = 20.0  # under the streamer's 30 s catt-style confirmation
CONNECT_POLL_S = 0.2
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
