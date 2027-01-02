"""Packaged apps trust public certificates away from their build machine, and nothing else (#10497)."""
from pathlib import Path
import socket
import ssl
import sys
import threading
import time

import pytest

import superquiz_fetch
import tls_trust

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import packaged_trust

certifi = pytest.importorskip("certifi")
ROOT = Path(__file__).resolve().parents[1]
CERT, KEY = ROOT / "fakecast" / "test_cert.pem", ROOT / "fakecast" / "test_key.pem"


@pytest.fixture
def packaged(monkeypatch, tmp_path):
    """A packaged app whose OpenSSL points at a folder this computer does not have."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(name, raising=False)
    empty = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    monkeypatch.setattr(ssl, "create_default_context", lambda: empty)
    paths = {"cafile": None, "capath": None}
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: type("Paths", (), paths))
    return paths


def trusted(context):
    return context.cert_store_stats()["x509_ca"]


def test_the_packaged_list_is_used_when_the_system_has_none(packaged):
    context = tls_trust.default_context()
    assert trusted(context) > 50
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_an_empty_certificate_folder_counts_as_none(packaged, tmp_path):
    packaged["capath"] = str(tmp_path)
    assert trusted(tls_trust.default_context()) > 50


@pytest.mark.parametrize("name", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_a_trust_setting_the_user_made_is_never_overridden(packaged, monkeypatch, name):
    monkeypatch.setenv(name, "/their/own/choice")
    assert trusted(tls_trust.default_context()) == 0


def test_the_systems_own_certificates_are_left_alone(packaged, monkeypatch, tmp_path):
    (tmp_path / "ca.pem").write_text("x")
    for found in ({"cafile": str(tmp_path / "ca.pem")}, {"cafile": None, "capath": str(tmp_path)}):
        packaged.update(found)
        assert trusted(tls_trust.default_context()) == 0
    packaged.update(cafile=None, capath=None)
    monkeypatch.setattr(sys, "platform", "win32")
    assert trusted(tls_trust.default_context()) == 0
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert trusted(tls_trust.default_context()) == 0


def test_an_unknown_certificate_is_still_refused(packaged):
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(CERT, KEY)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def serve():
            raw, _address = listener.accept()
            with raw:
                try:
                    server.wrap_socket(raw, server_side=True).close()
                except OSError:
                    pass
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        with socket.create_connection(listener.getsockname(), timeout=5) as raw, \
                pytest.raises(ssl.SSLCertVerificationError):
            tls_trust.default_context().wrap_socket(raw, server_hostname="localhost")
        thread.join(5)


def test_the_package_check_passes_only_when_the_packaged_list_is_what_helps(packaged, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(ssl, "create_default_context", lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    assert tls_trust.main() == 0
    assert "0 from OpenSSL alone" in capsys.readouterr().out
    with monkeypatch.context() as broken:
        broken.setattr(certifi, "where", lambda: str(CERT))  # one certificate is not a public list
        assert tls_trust.main() == 1
    (tmp_path / "ca.pem").write_text("x")
    packaged["cafile"] = str(tmp_path / "ca.pem")
    assert tls_trust.main() == 2, "a system with its own list proves nothing"


def test_the_package_check_retries_the_network_but_never_a_refused_certificate(monkeypatch):
    calls = []

    def connect(*_args, **_kwargs):
        calls.append(1)
        raise faults.pop(0)

    monkeypatch.setattr(packaged_trust.socket, "create_connection", connect)
    monkeypatch.setattr(packaged_trust.time, "sleep", lambda _seconds: None)
    faults = [OSError("network"), ssl.SSLCertVerificationError("refused")]
    assert packaged_trust.connects(None, "example.org") is False and len(calls) == 2
    faults = [OSError("network")] * 3
    with pytest.raises(OSError, match="network"):
        packaged_trust.connects(None, "example.org")


def test_public_https_clients_use_the_shared_trust():
    direct = {path.name for path in (ROOT / "src").glob("*.py")
              if "create_default_context(" in path.read_text(encoding="utf-8")}
    assert direct == {"tls_trust.py"}, "use tls_trust.default_context()"


def test_online_quiz_questions_use_the_packaged_list_and_still_check_certificates(packaged):
    context = superquiz_fetch._Pinned("opentdb.com", time.monotonic() + 5)._context
    assert trusted(context) > 50
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


@pytest.mark.parametrize("name", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_online_quiz_questions_keep_a_trust_setting_the_user_made(packaged, monkeypatch, name):
    monkeypatch.setenv(name, "/their/own/choice")
    assert trusted(superquiz_fetch._Pinned("opentdb.com", time.monotonic() + 5)._context) == 0


def test_both_archives_are_checked_without_the_build_machines_certificates():
    workflow = (ROOT / ".github/workflows/package.yml").read_text(encoding="utf-8")
    assert workflow.count("--_smoothcast-trust-check") == 2
    assert "etc.hidden" in workflow and "fedora:" in workflow
