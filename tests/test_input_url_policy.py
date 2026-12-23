"""Pure SSRF policy tests (Refs #8199); no network."""
import pytest

from src.input_url_policy import check_input_url


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x", "http://[::1]/x", "http://169.254.169.254/latest",
    "http://0.0.0.0/", "http://10.0.0.5/x", "http://192.168.1.2/x",
    "http://[::ffff:127.0.0.1]/x", "http://localhost/x", "http://a.localhost/x",
    "rtsp://user:pw@8.8.8.8/s", "file:///etc/passwd", "ftp://8.8.8.8/x",
    "http://8.8.8.8/a b", "", "http://", "udp://8.8.8.8", "rtsp://8.8.8.8:99999/x",
])
def test_denied(url):
    assert not check_input_url(url).allowed


def test_public_literals_allowed():
    assert check_input_url("https://8.8.8.8/a.mp4").allowed
    assert check_input_url("rtsp://8.8.4.4/stream").allowed
    assert check_input_url("udp://239.1.1.1:5000").allowed


def test_multicast_denied_for_http():
    assert not check_input_url("http://239.1.1.1/x").allowed


def test_private_requires_opt_in_but_loopback_never():
    assert check_input_url("rtsp://192.168.1.9/cam", allow_private=True).allowed
    assert not check_input_url("rtsp://127.0.0.1/cam", allow_private=True).allowed
    assert not check_input_url("http://169.254.169.254/", allow_private=True).allowed


def test_hostname_checks_every_resolved_address():
    assert check_input_url("http://example.test/x", ["8.8.8.8"]).allowed
    assert not check_input_url("http://example.test/x", ["8.8.8.8", "10.0.0.1"]).allowed
    assert not check_input_url("http://example.test/x").allowed


def test_port_allowlist():
    assert check_input_url("https://8.8.8.8/x", allowed_ports={443}).allowed
    assert not check_input_url("https://8.8.8.8:22/x", allowed_ports={443}).allowed
