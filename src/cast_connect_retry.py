"""Retry a PyChromecast send while the client is reconnecting (#7584, #7480)."""
from __future__ import annotations

CONNECT_DEADLINE_S = 20.0  # under the streamer's 30 s catt-style confirmation
CONNECT_POLL_S = 0.2


def retry_while_connecting(call, *, not_connected, deadline_s=CONNECT_DEADLINE_S,
                           clock=None, sleep=None):
    """Run ``call`` again while PyChromecast says the socket is (re)connecting.

    ``cast.wait`` returns on the first status, but the client can still drop into
    a reconnect before the next send; that raises ``NotConnected`` ("is
    connecting...") and used to fail the whole LOAD. Bounded by ``deadline_s``;
    any other error, or the deadline, still propagates as one clear failure.
    """
    import time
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
