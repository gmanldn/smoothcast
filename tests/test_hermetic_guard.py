"""The hermetic guard refuses real network and display sockets, allows loopback (#699)."""
import socket

import pytest


def test_loopback_tcp_allowed():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname(), timeout=2)
    cli.close()
    srv.close()


@pytest.mark.parametrize("addr", ["93.184.216.34", "192.168.1.50", "10.0.0.7"])
def test_non_loopback_tcp_refused(addr):
    with socket.socket() as s, pytest.raises(OSError, match="hermetic test guard"):
        s.connect((addr, 80))


def test_non_loopback_udp_refused():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s, \
            pytest.raises(OSError, match="hermetic test guard"):
        s.sendto(b"x", ("8.8.8.8", 53))


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no AF_UNIX")
@pytest.mark.parametrize("path", ["/tmp/.X11-unix/X0", "/run/user/1000/wayland-0",
                                  "/run/user/1000/bus"])
def test_display_and_session_bus_refused(path):
    with socket.socket(socket.AF_UNIX) as s, pytest.raises(OSError, match="hermetic test guard"):
        s.connect(path)


@pytest.mark.real_io
def test_real_io_marker_opts_out():
    with socket.socket() as s:
        s.settimeout(0.2)
        try:
            s.connect(("192.0.2.1", 9))   # TEST-NET-1: guard must not intercept
        except OSError as exc:
            assert "hermetic test guard" not in str(exc)
