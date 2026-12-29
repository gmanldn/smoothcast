"""Each network and temp-folder check says what is wrong and what to do about it (#211)."""
import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import doctor


def broken(*_args, **_kwargs):
    raise PermissionError("/home/someone/secret")


def routed_through(address):
    sock = MagicMock()
    sock.getsockname.return_value = (address, 5000)
    return lambda *_args: nullcontext(sock)


@pytest.mark.parametrize("result,status", [
    (lambda: doctor.temp_writable(broken), "fail"),
    (lambda: doctor.listener(broken), "fail"),
    (lambda: doctor.default_route(broken), "fail"),
    (lambda: doctor.default_route(routed_through("127.0.0.1")), "fail"),
    (lambda: doctor.multicast(broken), "warn"),
], ids=["temp-folder", "listening-port", "no-route", "loopback-only", "discovery-group"])
def test_a_broken_check_gives_advice_and_no_raw_error(result, status):
    found = result()
    assert found.status == status
    assert found.fix, "say what to do about it"
    assert "/home/" not in found.detail + found.fix


def test_a_home_network_route_passes():
    assert doctor.default_route(routed_through("192.168.1.20")).status == "pass"
