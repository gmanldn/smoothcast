"""Real TLS loopback tests for native peer identity and request handling."""
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import ssl
import threading

import pytest

import mesh_transport
from mesh_transport import NativePeerConnection, PeerEndpoint, PeerProtocolError

HANDSHAKE_BUDGET = 20.0


@pytest.fixture(autouse=True)
def loaded_host_handshake_budget(monkeypatch):
    """A loaded hosted Windows runner took over the production 3 s to finish one loopback
    handshake. Production keeps its bound; these tests give the handshake room, so a red here
    means the identity check failed, not that the machine was busy."""
    monkeypatch.setattr(mesh_transport, "_CONNECT_TIMEOUT", HANDSHAKE_BUDGET)


@pytest.fixture
def identities():
    # Public synthetic identities, valid 2020–2045; never production credentials.
    # Static fixtures remove external key generation and missing-tool skips.
    directory = Path(__file__).resolve().parent / "fixtures" / "mesh_tls"
    result = []
    for name in ("approved", "replacement"):
        combined = directory / f"{name}.pem"
        certificate, marker, _ = combined.read_text(encoding="ascii").partition(
            "-----END CERTIFICATE-----")
        assert marker, f"Missing certificate in {combined}"
        pem = certificate + marker + "\n"
        result.append((combined, combined, pem, sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()))
    assert result[0][3] != result[1][3]
    return result


@pytest.fixture
def serve(monkeypatch):
    original_connect = socket.create_connection
    endpoints = {}

    def loopback(address, *args, **kwargs):
        return original_connect(("127.0.0.1", endpoints[address]), *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", loopback)
    running = []
    requests = []
    phases = []
    accepted = {}

    def start(endpoint, identity, *, status=200, payload=b'{"paired": true}'):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                requests.append((self.path, json.loads(self.rfile.read(
                    int(self.headers["Content-Length"])))))
                self.send_response(status)
                if status == 307:
                    self.send_header("Location", "https://192.168.2.20:8888/")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        ready = threading.Event()
        first_accept = accepted[endpoint] = threading.Event()
        cert, key, *_ = identity
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)

        class ReadyServer(ThreadingHTTPServer):
            # Join bounded workers on server_close, including incomplete handshakes.
            daemon_threads = False

            def service_actions(self):
                ready.set()

            def get_request(self):
                raw, address = super().get_request()
                phases.append((endpoint.address, "accepted"))
                first_accept.set()
                return raw, address

            def process_request_thread(self, request, client_address):
                # Never negotiate TLS on the listener's accept loop. An idle TCP
                # connection must not prevent another peer from authenticating.
                request.settimeout(HANDSHAKE_BUDGET)
                try:
                    phases.append((endpoint.address, "handshake"))
                    secured = context.wrap_socket(request, server_side=True)
                except OSError as exc:
                    phases.append((endpoint.address, type(exc).__name__))
                    request.close()
                    return
                phases.append((endpoint.address, "authenticated"))
                super().process_request_thread(secured, client_address)

        server = ReadyServer(("127.0.0.1", 0), Handler)
        endpoints[(endpoint.address, endpoint.port)] = server.server_port
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01},
                                  daemon=True)
        worker.start()
        running.append((server, worker))
        assert ready.wait(3), f"TLS fixture accept loop not ready for {endpoint.address}"
        return requests

    start.accepted = accepted
    yield start
    for server, worker in running:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)
    print("Native TLS fixture phases:", phases)


def test_pin_authenticates_native_peer_after_address_change(serve, identities):
    approved, _ = identities
    for index, address in enumerate(("192.168.1.10", "192.168.2.10"), 1):
        endpoint = PeerEndpoint(address, 8888)
        requests = serve(endpoint, approved)
        conn = NativePeerConnection(endpoint, approved[2], approved[3])
        assert conn.post_json("pair", {"challenge": "test"}) == {"paired": True}, address
        assert len(requests) == index, address
    assert requests == [("/mesh/v1/pair", {"challenge": "test"})] * 2


def test_stalled_tcp_client_cannot_block_pinned_tls_peer(serve, identities):
    approved, _ = identities
    endpoint = PeerEndpoint("192.168.1.10", 8888)
    requests = serve(endpoint, approved)
    with socket.create_connection((endpoint.address, endpoint.port), timeout=3) as stalled:
        assert serve.accepted[endpoint].wait(3)
        conn = NativePeerConnection(endpoint, approved[2], approved[3])
        assert conn.post_json("pair", {"challenge": "test"}) == {"paired": True}
        # The stalled connection has never sent a TLS ClientHello.
        assert stalled.fileno() >= 0
    assert requests == [("/mesh/v1/pair", {"challenge": "test"})]


def test_replacement_certificate_receives_no_http_body(serve, identities):
    approved, replacement = identities
    endpoint = PeerEndpoint("192.168.1.10", 8888)
    requests = serve(endpoint, replacement)
    conn = NativePeerConnection(endpoint, approved[2], approved[3])
    with pytest.raises(ssl.SSLCertVerificationError):
        conn.post_json("pair", {"challenge": "must not be sent"})
    assert not requests
    with pytest.raises(ValueError, match="approved fingerprint"):
        NativePeerConnection(endpoint, replacement[2], approved[3])


@pytest.mark.parametrize("status,payload,message", [
    (307, b"{}", "HTTP 307"),
    (200, b" " * (64 * 1024 + 1), "too large"),
    (200, b"<html>", "Invalid native peer JSON"),
])
def test_peer_refuses_redirects_and_invalid_replies(serve, identities, status, payload, message):
    approved, _ = identities
    endpoint = PeerEndpoint("192.168.1.10", 8888)
    requests = serve(endpoint, approved, status=status, payload=payload)
    conn = NativePeerConnection(endpoint, approved[2], approved[3])
    with pytest.raises(PeerProtocolError, match=message):
        conn.post_json("pair", {})
    assert requests == [("/mesh/v1/pair", {})]


@pytest.mark.parametrize("address,port", [
    ("127.0.0.1", 8888), ("169.254.2.3", 8888), ("8.8.8.8", 8888),
    ("smoothcast.local", 8888), ("192.168.1.10", 0), ("192.168.1.10", True),
])
def test_candidate_endpoint_must_be_private_numeric_and_have_a_valid_port(address, port):
    with pytest.raises(ValueError):
        PeerEndpoint(address, port)
