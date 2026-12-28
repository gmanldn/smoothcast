"""A partial that cannot be deleted must not replace the transfer's own error (#5116)."""
import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import mesh_acquisition_fetch as maf

BODY = b"y" * 3000


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *a):
        pass


@pytest.fixture
def worker():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def _refuse_part_unlink(monkeypatch):
    real = Path.unlink

    def unlink(self, *a, **k):
        if self.name.endswith(".part"):
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", unlink)


def _fetch(tmp_path, port, sha, monkeypatch):
    monkeypatch.setattr(maf.mesh_model, "is_lan_address", lambda host: True)
    return maf.fetch("127.0.0.1", port, "job", "tok", tmp_path / "out.bin",
                     expect_size=len(BODY), expect_sha=sha, attempts=1)


def test_a_hash_mismatch_is_reported_even_if_the_partial_cannot_be_removed(tmp_path, worker, monkeypatch):
    _refuse_part_unlink(monkeypatch)
    with pytest.raises(maf.TransferError, match="hash"):
        _fetch(tmp_path, worker, "0" * 64, monkeypatch)


def test_a_read_error_is_reported_as_a_transfer_error_even_if_the_partial_cannot_be_removed(
        tmp_path, worker, monkeypatch):
    _refuse_part_unlink(monkeypatch)

    def failing(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(maf.store, "promote_file", failing)
    with pytest.raises(maf.TransferError):
        _fetch(tmp_path, worker, hashlib.sha256(BODY).hexdigest(), monkeypatch)
