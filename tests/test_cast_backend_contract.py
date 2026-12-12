"""One behavioural contract every Cast backend must satisfy (#202).

Each backend is built without a real receiver or a real subprocess. A new backend
joins ``BACKENDS`` and inherits every check below.
"""
from __future__ import annotations

import subprocess
import sys
from unittest import mock

import pytest

sys.path.insert(0, "src")
sys.path.insert(0, "tests")

import castctl
from cast_contract import CastError


def _catt():
    patch = mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("catt"))
    patch.start()
    backend = castctl.CattBackend()
    return backend, patch.stop


def _pychromecast():
    from test_pychromecast_backend import FakeCast, discovered_backend

    backend, _browser = discovered_backend([FakeCast()])
    backend.scan(timeout=0)
    return backend, lambda: None


BACKENDS = {"catt": _catt, "pychromecast": _pychromecast}


@pytest.fixture(params=sorted(BACKENDS))
def backend(request):
    instance, cleanup = BACKENDS[request.param]()
    yield instance
    instance.close()
    cleanup()


def test_backend_satisfies_the_protocol_and_declares_push_capability(backend):
    assert isinstance(backend, castctl.CastBackend)
    assert isinstance(backend.supports_push_status, bool)


def test_close_is_idempotent_and_safe_during_shutdown(backend):
    backend.close()
    backend.close()


def test_command_never_raises_and_reports_a_user_safe_message(backend):
    ok, message = backend.command("Living Room", "definitely_not_a_verb")
    assert ok is False and isinstance(message, str)
    assert "Traceback" not in message and "FileNotFoundError" not in message


def test_info_for_an_unusable_receiver_is_none_not_an_exception(backend):
    info = backend.info("Nowhere", timeout=0)
    assert info is None or isinstance(info, dict)


def test_subscribe_returns_a_callable_unsubscribe_or_none(backend):
    unsubscribe = backend.subscribe("Nowhere", lambda info: None)
    assert unsubscribe is None or callable(unsubscribe)
    if unsubscribe:
        unsubscribe()
        unsubscribe()  # cancelling twice is harmless


def test_use_after_close_fails_closed_with_typed_errors_only(backend):
    backend.close()
    ok, message = backend.command("Living Room", "pause")
    assert ok is False and message
    assert not backend.info("Living Room", timeout=0)
    try:
        assert isinstance(backend.scan(timeout=0), list)
    except CastError:
        pass  # the typed error is the contract; any other exception is a defect
