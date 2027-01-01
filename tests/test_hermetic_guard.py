"""The hermetic guard refuses real network and display sockets, allows loopback (#699)."""
import contextlib
import errno
import socket
from types import SimpleNamespace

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
def test_real_io_marker_cannot_disable_receiver_fence():
    import sys
    with socket.socket() as s, pytest.raises(PermissionError, match="real receiver/network TCP"):
        # Synthetic audit event: no packet even if the guard regresses.
        sys.audit("socket.connect", s, ("192.168.1.50", 8009))


@pytest.mark.parametrize("host,port", [
    ("192.168.1.50", 8009), ("192.168.1.50", 8008), ("10.0.0.7", 12345),
    ("tv.local", 8009), ("::ffff:192.168.1.50", 8009), ("fd00::123", 8009),
])
def test_receiver_connect_audit_refuses_every_nonloopback_target(host, port):
    import sys
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        s = socket.socket(family, socket.SOCK_STREAM)
    except OSError as error:
        if error.errno != errno.EAFNOSUPPORT:
            raise
        # A kernel without IPv6 makes no such socket; the fence reads only these two facts of it.
        s = contextlib.nullcontext(SimpleNamespace(family=family, type=socket.SOCK_STREAM))
    with s as s, pytest.raises(PermissionError, match="real receiver/network TCP"):
        sys.audit("socket.connect", s, (host, port))


@pytest.mark.parametrize("exe,argv", [
    ("catt", ["catt", "-d", "Living Room", "cast", "example"]),
    (r"C:\bin\catt.exe", ["catt.exe", "scan"]),
    ("python", ["python", "-m", "catt", "scan"]),
    ("SmoothCast.exe", ["SmoothCast.exe", "--_smoothcast-catt", "scan"]),
])
def test_native_receiver_helper_cannot_escape_python_socket_guard(monkeypatch, exe, argv):
    import sys
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(PermissionError, match="native catt refused"):
        sys.audit("subprocess.Popen", exe, argv, None, None)


def test_child_interpreter_has_same_permanent_fence(tmp_path):
    import os
    import subprocess
    import sys
    from receiver_test_fence import install_child

    install_child(tmp_path)
    code = """
import socket, sys
with socket.socket() as sock:
    try:
        sys.audit('socket.connect', sock, ('192.168.1.50', 8009))
    except PermissionError:
        print('blocked')
    else:
        raise AssertionError('child receiver fence absent')
"""
    result = subprocess.run([sys.executable, "-c", code],
                            env={**os.environ, "PYTHONPATH": str(tmp_path)},
                            capture_output=True, text=True, timeout=10, check=True)
    assert result.stdout.strip() == "blocked"


def test_self_hosted_ci_is_not_a_receiver_safety_exemption(monkeypatch):
    import sys
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    monkeypatch.setenv("SMOOTHCAST_RUN_CATT_CONTRACT", "1")
    with pytest.raises(PermissionError, match="native catt refused"):
        sys.audit("subprocess.Popen", "catt", ["catt", "scan"], None, None)


def test_file_backed_fake_is_executable_without_exempting_native_catt(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    if os.name != "posix":
        # The legacy fake uses a POSIX shebang; still exercise native denial.
        with pytest.raises(PermissionError, match="native catt refused"):
            sys.audit("subprocess.Popen", "catt.exe", ["catt.exe", "scan"], None, None)
        return
    from fake_receivers import FakeCast
    monkeypatch.delenv("SMOOTHCAST_RUN_CATT_CONTRACT", raising=False)
    fake = FakeCast(tmp_path)
    fake.add_device("Test only")
    result = subprocess.run([str(fake.script), "scan"], capture_output=True,
                            text=True, check=True, timeout=5)
    assert "Test only" in result.stdout
    assert fake.calls("scan") == [["scan"]]
    with pytest.raises(PermissionError, match="native catt refused"):
        sys.audit("subprocess.Popen", "catt", ["catt", "scan"], None, None)


def test_child_fence_costs_no_stdlib_imports_at_startup():
    """A cold ``-O`` child compiled these from source before its script ran (#9306)."""
    import subprocess
    import sys
    from pathlib import Path

    code = ("import sys; sys.path.insert(0, sys.argv[1]); import receiver_test_fence\n"
            "receiver_test_fence.install()\n"
            "print([m for m in ('ipaddress', 'socket', 'pathlib') if m in sys.modules])")
    result = subprocess.run([sys.executable, "-S", "-c", code, str(Path(__file__).parent)],
                            capture_output=True, text=True, timeout=30, check=True)
    assert result.stdout.strip() == "[]"
