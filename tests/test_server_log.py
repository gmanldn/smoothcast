"""Bounded HLS server log, included in diagnostics (issue #232)."""
from __future__ import annotations

from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest

import pytest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import diagnostics
import error_log
import paths
import server


class ServerLogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "movie.m3u8").write_text("#EXTM3U\n")
        for patcher in (mock.patch.object(server, "ROOT", self.root),
                        mock.patch.dict(server._LOGS, clear=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    @property
    def log_path(self) -> Path:
        return self.root / server.LOG_NAME

    def request(self, method: str, path: str, headers: dict[str, str] | None = None):
        conn = HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=3)
        try:
            conn.request(method, path, headers=headers or {})
            response = conn.getresponse()
            body = response.read()
            return response.status, dict(response.getheaders()), body
        finally:
            conn.close()

    def get(self, path: str) -> int:
        return self.request("GET", path)[0]

    def lines(self) -> list[str]:
        return self.log_path.read_text("utf-8").splitlines() if self.log_path.exists() else []

    def test_unparsable_request_target_is_a_404_not_a_dropped_connection(self):
        import socket
        for target in ("//a]b", "//[::1", "//x]/movie.m3u8"):
            with self.subTest(target=target), socket.create_connection(
                    ("127.0.0.1", self.httpd.server_address[1]), timeout=3) as sock:
                sock.sendall(f"GET {target} HTTP/1.0\r\n\r\n".encode())
                status = sock.makefile("rb").readline()
                self.assertIn(b" 404 ", status)
        self.assertFalse(server.public_resource("//a]b"))

    def test_failed_requests_are_logged_but_successful_ones_are_not(self):
        self.assertEqual(self.get("/movie.m3u8"), 200)
        self.assertEqual(self.get(server.HEALTH_PATH), 200)
        self.assertEqual(self.lines(), [])                 # a whole film of 200s stays silent
        self.assertEqual(self.get("/session.json"), 404)
        text = "\n".join(self.lines())
        self.assertIn("404", text)
        self.assertIn("127.0.0.1", text)

    def test_denied_clients_are_logged_with_their_status(self):
        with mock.patch.object(server, "client_allowed", return_value=False):
            self.assertEqual(self.get("/movie.m3u8"), 403)
        self.assertIn("403", "\n".join(self.lines()))

    def test_head_matches_media_get_headers_without_reading_payload(self):
        media = self.root / "segment-00000.ts"
        with media.open("wb") as fixture:
            fixture.truncate(128 * 1024 * 1024)
        expected_type = "video/mp2t"
        read_sizes = []
        real_read = server.os.read

        def counted_read(fd, size):
            read_sizes.append(size)
            return real_read(fd, size)

        with mock.patch.object(server.os, "read", side_effect=counted_read):
            full_status, full_headers, full_body = self.request(
                "HEAD", "/segment-00000.ts")
            range_header = {"Range": "bytes=123-138"}
            head_status, head_headers, head_body = self.request(
                "HEAD", "/segment-00000.ts", range_header)
            self.assertEqual(read_sizes, [])

            get_status, get_headers, get_body = self.request(
                "GET", "/segment-00000.ts", range_header)

        self.assertEqual((full_status, full_body), (200, b""))
        self.assertEqual(full_headers["Content-Length"], str(128 * 1024 * 1024))
        self.assertEqual(full_headers["Content-Type"], expected_type)
        self.assertEqual((head_status, head_body), (206, b""))
        self.assertEqual(head_status, get_status)
        self.assertEqual(head_headers["Content-Length"], get_headers["Content-Length"])
        self.assertEqual(head_headers["Content-Type"], get_headers["Content-Type"])
        self.assertEqual(get_headers["Content-Length"], "16")
        self.assertEqual(get_body, b"\0" * 16)
        self.assertEqual(read_sizes, [16])

    def test_denied_head_request_does_not_read_media_payload(self):
        with mock.patch.object(server, "client_allowed", return_value=False), \
             mock.patch.object(server.os, "read") as payload_read:
            status, _headers, body = self.request("HEAD", "/movie.m3u8")
        self.assertEqual(status, 403)
        self.assertEqual(body, b"")
        payload_read.assert_not_called()

    def test_sparse_media_ranges_read_only_the_requested_slices(self):
        media = self.root / "segment-00000.ts"
        size = 1024 * 1024 * 1024
        first = bytes(index % 251 for index in range(1024))
        last = b"Z" * 4096
        with media.open("wb") as fixture:
            fixture.write(first)
            fixture.seek(size - len(last))
            fixture.write(last)

        read_sizes = []
        seek_offsets = []
        real_read = server.os.read
        real_lseek = server.os.lseek

        def counted_read(fd, count):
            read_sizes.append(count)
            return real_read(fd, count)

        def counted_lseek(fd, offset, whence):
            seek_offsets.append(offset)
            return real_lseek(fd, offset, whence)

        with mock.patch.object(server.os, "read", side_effect=counted_read), \
             mock.patch.object(server.os, "lseek", side_effect=counted_lseek):
            end_status, end_headers, end_body = self.request(
                "GET", "/segment-00000.ts",
                {"Range": f"bytes={size - len(last)}-{size - 1}"},
            )
            start_status, start_headers, start_body = self.request(
                "GET", "/segment-00000.ts", {"Range": "bytes=0-1023"},
            )
            invalid_status, invalid_headers, invalid_body = self.request(
                "GET", "/segment-00000.ts", {"Range": f"bytes={size}-"},
            )

        self.assertEqual((end_status, end_headers["Content-Range"]),
                         (206, f"bytes {size - 4096}-{size - 1}/{size}"))
        self.assertEqual((end_headers["Content-Length"], end_body), ("4096", last))
        self.assertEqual((start_status, start_headers["Content-Range"]),
                         (206, f"bytes 0-1023/{size}"))
        self.assertEqual((start_headers["Content-Length"], start_body), ("1024", first))
        self.assertEqual((invalid_status, invalid_headers["Content-Range"], invalid_body),
                         (416, f"bytes */{size}", b""))
        self.assertEqual(seek_offsets, [size - 4096, 0])
        self.assertEqual(read_sizes, [4096, 1024])
        self.assertLessEqual(sum(read_sizes), 4096 + 1024)

    def test_log_reuses_the_error_log_limits_and_stays_bounded(self):
        self.assertIsInstance(server.server_log(), error_log.ErrorLog)
        with mock.patch.object(error_log, "MAX_LOG_BYTES", 4096), \
             mock.patch.object(error_log, "MAX_RETAIN_BYTES", 2048):
            for index in range(400):
                self.get(f"/missing-{index}.ts")
            size = self.log_path.stat().st_size
        self.assertLessEqual(size, 4096 + 512)             # limit plus one entry of slack
        self.assertIn("missing-399", self.log_path.read_text("utf-8"))  # newest kept

    def test_one_log_instance_per_file_across_threads(self):
        self.assertIs(server.server_log(), server.server_log())

    def test_unwritable_log_never_breaks_streaming(self):
        self.log_path.mkdir()                              # a directory where the file should be
        self.assertEqual(self.get("/session.json"), 404)   # logging fails silently
        self.assertEqual(self.get("/movie.m3u8"), 200)

    def test_bind_failure_is_recorded_before_the_error_propagates(self):
        with mock.patch.object(server, "ThreadingHTTPServer", side_effect=OSError("in use")):
            with self.assertRaises(OSError):
                server.main(["--bind", "127.0.0.1"])
        text = "\n".join(self.lines())
        self.assertIn("cannot listen", text)
        self.assertIn("in use", text)

    def test_startup_event_is_logged(self):
        fake = mock.MagicMock()
        fake.serve_forever.side_effect = KeyboardInterrupt
        with mock.patch.object(server, "ThreadingHTTPServer", return_value=fake):
            with self.assertRaises(KeyboardInterrupt):
                server.main([])
        self.assertIn("listening on 127.0.0.1", "\n".join(self.lines()))


class DiagnosticsIntegrationTests(unittest.TestCase):
    def test_bundle_includes_the_redacted_bounded_server_log_tail(self):
        with tempfile.TemporaryDirectory() as work:
            log = Path(work) / "server.log"
            log.write_text("\n".join(
                f"2026-11-19T10:00:00  127.0.0.1 code 404, message /home/alice/film-{i}.mkv"
                for i in range(diagnostics.MAX_SERVER_LINES + 30)) + "\n")
            with mock.patch.object(diagnostics, "tool_version", return_value=""):
                payload = diagnostics.collect(server_log=log, home="/home/alice")
        lines = payload["server_log"]
        self.assertEqual(len(lines), diagnostics.MAX_SERVER_LINES)
        self.assertTrue(all("alice" not in line for line in lines))
        self.assertIn("film-129", lines[-1])               # the newest lines are kept

    def test_missing_server_log_is_an_empty_list_and_default_path_is_the_cache_dir(self):
        with mock.patch.object(diagnostics, "tool_version", return_value=""):
            payload = diagnostics.collect(server_log=Path("/nonexistent/server.log"))
        self.assertEqual(payload["server_log"], [])
        self.assertEqual(diagnostics.default_server_log_path(),
                         paths.cache_dir() / "server.log")

    def test_export_writes_the_server_log_section(self):
        with tempfile.TemporaryDirectory() as work:
            log = Path(work) / "server.log"
            log.write_text("2026-11-19T10:00:00  listening on 127.0.0.1 port 8767\n")
            with mock.patch.object(diagnostics, "tool_version", return_value=""):
                bundle = diagnostics.export(destination=Path(work) / "bundle.json",
                                            error_log=Path(work) / "none.log", server_log=log)
            self.assertIn("listening on", bundle.read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX SIGTERM delivery; Windows terminates without a handler")
def test_hls_server_names_the_signal_that_ends_it(tmp_path):
    """A SIGTERM'd HLS server leaves its cause in server.log and still dies by SIGTERM (#7487)."""
    import os
    import signal
    import socket
    import subprocess
    import time
    from pathlib import Path

    src = Path(__file__).resolve().parent.parent / "src"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = dict(os.environ, HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path / "cache"),
               XDG_CONFIG_HOME=str(tmp_path / "config"), XDG_DATA_HOME=str(tmp_path / "data"),
               APPDATA=str(tmp_path), LOCALAPPDATA=str(tmp_path), PYTHONPATH=str(src))
    proc = subprocess.Popen([sys.executable, str(src / "server.py"), "--port", str(port),
                             "--bind", "127.0.0.1"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            logs = list(tmp_path.rglob("server.log"))
            if logs and "listening" in logs[0].read_text("utf-8", "replace"):
                break
            assert proc.poll() is None, "server exited during startup"
            time.sleep(0.1)
        else:
            raise AssertionError("server never logged that it was listening")
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == -signal.SIGTERM
        assert f"received signal {int(signal.SIGTERM)}" in logs[0].read_text("utf-8", "replace")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
