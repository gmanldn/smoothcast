"""Owner-worker lifetime and terminal admission regressions."""
from concurrent.futures import ThreadPoolExecutor
import gc
import threading
import time
from types import SimpleNamespace
import weakref

import pytest

import portal_dispatch
from portal_errors import PortalRequestError


@pytest.mark.parametrize("fails", [False, True])
def test_idle_owner_does_not_retain_last_command_payload(fails):
    class Payload:
        pass

    def submit(owner):
        payload = Payload()
        ref = weakref.ref(payload)

        def command():
            if fails:
                raise ValueError(payload)
            return payload

        token = owner.idle_add(command)
        if fails:
            with pytest.raises(ValueError):
                token.result(timeout=2)
        else:
            assert token.result(timeout=2) is payload
        return ref

    owner = portal_dispatch.BoundedOwnerScheduler()
    try:
        ref = submit(owner)
        deadline = time.monotonic() + 2
        while ref() is not None and time.monotonic() < deadline:
            gc.collect()
            time.sleep(.005)
        assert ref() is None
        assert owner.idle_add(lambda: "healthy").result(timeout=2) == "healthy"
    finally:
        assert owner.shutdown(2)


def test_queued_dispatch_wakes_when_owner_shuts_down():
    owner = portal_dispatch.BoundedOwnerScheduler()
    running, release, admitted = threading.Event(), threading.Event(), threading.Event()
    mutations = []
    host = SimpleNamespace(_portal_handle=lambda *_: mutations.append(1))

    def blocked():
        running.set()
        release.wait(5)

    def admit(callback):
        token = owner.idle_add(callback)
        admitted.set()
        return token

    scheduler = SimpleNamespace(idle_add=admit, source_remove=owner.source_remove)
    with ThreadPoolExecutor(max_workers=1) as caller:
        try:
            owner.idle_add(blocked)
            assert running.wait(2)
            waiting = caller.submit(portal_dispatch.dispatch, host, "queue_remove", {},
                                    scheduler=scheduler)
            assert admitted.wait(2)
            assert not owner.shutdown(0)
            with pytest.raises(PortalRequestError, match="cancelled the queued command") as exc:
                waiting.result(timeout=1)
            assert exc.value.status == 503
            assert mutations == []
        finally:
            release.set()
            assert owner.shutdown(2)
