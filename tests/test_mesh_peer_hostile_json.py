"""One hostile peer must not stop the house polling its other peers (#5103)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import library_index_v2 as li
import mesh_library as ml
import replica_store as rs

DEEP = ("[" * 30000 + "]" * 30000).encode()
GOOD = json.dumps({"origin_id": "x", "epoch": "e1", "seq": 3}).encode()


def _serve(body):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _peer(pid, server):
    return {"id": pid, "name": pid, "url": f"http://127.0.0.1:{server.server_address[1]}/"}


def test_deeply_nested_peer_reply_does_not_starve_later_peers(tmp_path):
    bad, good = _serve(DEEP), _serve(GOOD)
    try:
        mesh = ml.MeshLibrary(li.LibraryIndexer(tmp_path / "i.db", probe=lambda p: {}),
                              store=rs.ReplicaStore(tmp_path / "r.db"))
        mesh.observe_peers([_peer("bad", bad), _peer("good", good)])
        assert "good" in mesh.manager._advertised
    finally:
        bad.shutdown()
        good.shutdown()


def test_peer_fetcher_reports_deep_nesting_as_oserror():
    server = _serve(DEEP)
    try:
        fetcher = ml.PeerFetcher()
        fetcher.set_peers([_peer("bad", server)])
        try:
            fetcher("bad", "/mesh/library/generation", {})
        except OSError:
            return
        raise AssertionError("expected OSError")
    finally:
        server.shutdown()
