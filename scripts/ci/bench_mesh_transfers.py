#!/usr/bin/env python3
"""Deterministic loopback transfer benchmark smoke for #573."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPConnection
import json
import math
from http.server import BaseHTTPRequestHandler
import os
import platform
import random
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Event, Thread
import time
import urllib.request
from urllib.parse import urlsplit
from unittest import mock
try:
    import resource
except ImportError:  # resource is not available on Windows.
    resource = None

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
if __name__ == "__main__":  # before src imports: they fix config and log paths (#9813)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import isolated_state
    isolated_state.isolate()
import transfer_metrics
from http_listener import ThreadingHTTPServer

SIZES = {"64k": 64 * 1024, "2m": 2 * 1024**2, "64m": 64 * 1024**2,
         "1g": 1024**3}
SCENARIOS = ("browser-upload-node", "node-copy", "node-range-receiver",
             "relay-browser", "progressive-playing", "guests-playing",
             "disk-backed-upload", "active-hls-upload")
OPTIONAL_SCENARIOS = ("production-encoder",)
CHUNK = 64 * 1024
HLS_SEGMENT_SECONDS = 1.0
HLS_SEGMENT_COUNT = 8


def generate_payload(path: Path, size: int, seed: int) -> None:
    """Write a reproducible payload with bounded resident memory."""
    rng = random.Random(seed)
    with path.open("wb") as target:
        remaining = size
        while remaining:
            block = rng.randbytes(min(CHUNK, remaining))
            target.write(block)
            remaining -= len(block)


def _file_corrupt_bytes(actual: Path, expected: Path, *, start: int = 0,
                        length: int | None = None) -> int:
    """Count differing bytes between files without materialising either file."""
    expected_size = max(0, expected.stat().st_size - start)
    actual_size = actual.stat().st_size
    if length is not None:
        expected_size = min(expected_size, length)
    if actual_size == expected_size and start == 0 and length is None:
        left_digest, right_digest = hashlib.sha256(), hashlib.sha256()
        for path, digest in ((actual, left_digest), (expected, right_digest)):
            with path.open("rb") as source:
                for block in iter(lambda: source.read(CHUNK), b""):
                    digest.update(block)
        if left_digest.digest() == right_digest.digest():
            return 0
    changed = 0
    compared = 0
    with actual.open("rb") as got, expected.open("rb") as want:
        want.seek(start)
        while compared < expected_size:
            amount = min(CHUNK, expected_size - compared)
            left, right = got.read(amount), want.read(amount)
            changed += sum(a != b for a, b in zip(left, right))
            changed += max(0, len(right) - len(left))
            compared += len(right)
            if len(right) < amount:
                break
    changed += max(0, actual_size - expected_size)
    return changed


def _usage():
    if resource is None:
        return None, None
    usage = resource.getrusage(resource.RUSAGE_SELF)
    # Linux reports KiB; macOS reports bytes.
    rss_bytes = usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024
    return usage.ru_utime + usage.ru_stime, rss_bytes


def _simulated_link_capacity_bps(name: str, clients: int,
                                 bandwidth_mbps: float) -> float | None:
    """Capacity of the GET response path shaped by this harness.

    The HTTP fixture applies the cap independently to each concurrent GET, so
    fan-out scenarios have one configured cap per response. Uploads and local
    disk copies are not shaped and must not claim a link utilization figure.
    """
    if bandwidth_mbps <= 0 or name in {"browser-upload-node", "node-copy"}:
        return None
    streams = clients if name in {"progressive-playing", "guests-playing"} else 1
    return bandwidth_mbps * 1_000_000 * streams


def _corrupt_bytes(received: bytes, expected: bytes) -> int:
    """Count changed/missing bytes and retain a digest guard for exactness."""
    changed = sum(a != b for a, b in zip(received, expected))
    changed += abs(len(received) - len(expected))
    if hashlib.sha256(received).digest() != hashlib.sha256(expected).digest():
        return max(1, changed)
    return changed


def _baseline_key(run: dict) -> tuple | None:
    """Only compare a run with the same scenario, payload size and shaping."""
    configuration = run.get("configuration")
    if not isinstance(configuration, dict) or not isinstance(run.get("size_bytes"), int):
        return None
    if run.get("scenario") == "production-encoder":
        fields = ("seed", "source_duration_s", "source_resolution", "quality", "software_encode")
    else:
        fields = ("seed", "clients", "rtt_ms", "bandwidth_mbps", "drop_first_upload")
    if run.get("scenario") == "active-hls-upload":
        fields += ("player_buffer_s", "inject_player_stall_ms")
    if any(field not in configuration for field in fields):
        return None
    extra = ((configuration.get("inject_slow_producer_ms", 0.0),)
             if run.get("scenario") == "active-hls-upload" else ())
    return (run.get("scenario"), run["size_bytes"],
            *(configuration[field] for field in fields), *extra)


class Handler(BaseHTTPRequestHandler):
    def do_PUT(self):
        remaining = int(self.headers["Content-Length"])
        with self.server.received_path.open("wb") as target:
            while remaining:
                body = self.rfile.read(min(CHUNK, remaining))
                if not body:
                    self.close_connection = True
                    return
                target.write(body)
                remaining -= len(body)
        if self.server.drop_uploads:
            self.server.drop_uploads -= 1
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            self.connection.close()
            return
        time.sleep(self.server.rtt_ms / 1000)
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        size = self.server.received_path.stat().st_size
        header = self.headers.get("Range")
        start, end = 0, size - 1
        if header:
            requested_start, requested_end = map(int, header.removeprefix("bytes=").split("-", 1))
            start, end = requested_start, min(requested_end, size - 1)
            self.send_response(206)
        else:
            self.send_response(200)
        time.sleep(self.server.rtt_ms / 1000)
        self.send_header("Content-Length", str(max(0, end - start + 1)))
        self.end_headers()
        with self.server.received_path.open("rb") as source:
            source.seek(start)
            remaining = max(0, end - start + 1)
            while remaining:
                piece = source.read(min(CHUNK, remaining))
                if not piece:
                    break
                self.wfile.write(piece)
                self.wfile.flush()
                remaining -= len(piece)
                if self.server.bandwidth_mbps:
                    time.sleep(len(piece) * 8 / (self.server.bandwidth_mbps * 1_000_000))

    def log_message(self, *_args):
        pass


def server(rtt_ms: float, bandwidth_mbps: float, received_path: Path,
           drop_uploads: int = 0):
    instance = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    instance.received_path = received_path
    received_path.touch()
    instance.rtt_ms = rtt_ms
    instance.bandwidth_mbps = bandwidth_mbps
    instance.drop_uploads = drop_uploads
    thread = Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    return instance, thread, f"http://127.0.0.1:{instance.server_port}"


def _descriptor_count() -> int | None:
    """Return a portable descriptor/handle count when the platform exposes one."""
    fd_dir = Path("/proc/self/fd")
    if fd_dir.is_dir():
        try:
            return len(list(fd_dir.iterdir()))
        except OSError:
            return None
    try:
        import psutil
        process = psutil.Process()
        return process.num_fds() if hasattr(process, "num_fds") else process.num_handles()
    except (ImportError, OSError, AttributeError):
        return None


def _disk_backed_upload(data_path: Path) -> dict:
    """Exercise the real upload manager on private temporary disk storage."""
    import portal_uploads

    size = data_path.stat().st_size
    fsync_count = 0
    fsync_ms: list[float] = []
    operations: list[float] = []
    before = _descriptor_count()
    cpu_before, _ = _usage()
    began = time.perf_counter()
    first_byte = None
    manager = None
    upload_id = None
    leftovers = 0
    durable_bytes = 0
    with tempfile.TemporaryDirectory(prefix="smoothcast-disk-bench-") as directory:
        real_fsync = os.fsync

        def measured_fsync(fd: int) -> None:
            nonlocal fsync_count
            fsync_count += 1
            sync_started = time.perf_counter()
            try:
                real_fsync(fd)
            finally:
                fsync_ms.append((time.perf_counter() - sync_started) * 1000)

        try:
            with mock.patch.object(os, "fsync", measured_fsync):
                manager = portal_uploads.UploadManager(
                    Path(directory), early_cast_min_bytes=0)
                reservation = manager.create("benchmark-owner", "benchmark.mp4", size,
                                             queue_only=True)
                upload_id = reservation["id"]
                for start in range(0, size, portal_uploads.CHUNK_SIZE):
                    chunk_size = min(portal_uploads.CHUNK_SIZE, size - start)
                    operation_started = time.perf_counter()
                    with data_path.open("rb") as source:
                        source.seek(start)
                        status = manager.append(
                            "benchmark-owner", upload_id,
                            f"bytes {start}-{start + chunk_size - 1}/{size}", chunk_size,
                            source)
                    durable_bytes = status["committed"]
                    operations.append((time.perf_counter() - operation_started) * 1000)
                    if first_byte is None:
                        first_byte = time.perf_counter() - began
                partial = next(Path(directory).glob("*.partial"))
                corrupt = _file_corrupt_bytes(partial, data_path)
                manager.cancel("benchmark-owner", upload_id)
                upload_id = None
                leftovers = len(list(Path(directory).iterdir()))
        finally:
            if manager is not None and upload_id is not None:
                try:
                    manager.cancel("benchmark-owner", upload_id)
                except portal_uploads.UploadError:
                    pass
    after = _descriptor_count()
    elapsed = time.perf_counter() - began
    cpu_after, rss_peak_bytes = _usage()
    record = {"bytes": size, "elapsed_s": elapsed, "ttfb_s": first_byte,
              "playable_s": None, "operation_ms": operations,
              "per_client_bytes": [size], "corrupt_bytes": corrupt,
              "retransmitted": 0, "stalls": None, "fsyncs": fsync_count,
              "fsync_ms_p95": transfer_metrics.percentile(fsync_ms, 95),
              "fds_before": before, "fds_after": after,
              "cpu_pct": (max(0.0, (cpu_after - cpu_before) / elapsed * 100)
                          if cpu_before is not None and cpu_after is not None else None),
              "rss_mb": rss_peak_bytes / (1024 * 1024)
              if rss_peak_bytes is not None else None}
    summary = transfer_metrics.summarise(record)
    return {"scenario": "disk-backed-upload", "summary": summary,
            "measurements": {"fsync_ms_p95": record["fsync_ms_p95"],
                             "fsync_samples": fsync_count,
                             "durable_bytes": durable_bytes,
                             "descriptor_delta": summary["leaked_fds"],
                             "files_after_cleanup": leftovers},
            "bottleneck_hypothesis": transfer_metrics.bottleneck(record),
            "invariants": [*transfer_metrics.invariants(summary),
                           *([f"upload files remained after cleanup: {leftovers}"] if leftovers else [])]}


def _publish_benchmark_segment(path: Path, payload: bytes) -> None:
    """Model FFmpeg's temp-file publication: never expose an incomplete segment."""
    pending = path.with_suffix(path.suffix + ".tmp")
    try:
        pending.write_bytes(payload)
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def _active_hls_upload(data_path: Path, clients: int, seed: int, *,
                       player_buffer_s: float, inject_player_stall_ms: float,
                       inject_slow_producer_ms: float = 0.0) -> dict:
    """Exercise the production HLS file server while uploads use UploadManager.

    The player is a deterministic segment consumer with an explicit buffer
    model, not a decoder or receiver. ``inject_player_stall_ms`` delays segment
    requests to prove the stall counter detects an exhausted buffer.
    ``inject_slow_producer_ms`` publishes each segment that long after the
    previous one, so the player waits on a stalled producer (404 until ready).
    """
    import portal_uploads
    import server as hls_server

    uploaders = min(clients, portal_uploads.MAX_ACTIVE_UPLOADS)
    before = _descriptor_count()
    cpu_before, _ = _usage()
    began = time.perf_counter()
    segment_payload = _read_segment_payload(data_path)
    segment_latencies: list[float] = []
    upload_latencies: list[float] = []
    delivered = []
    segment_bytes = 0
    corrupt = 0
    stalls = 0
    stall_seconds = 0.0
    first_segment_s = None
    prebuffer_ready_s = None
    upload_cleanup = 0
    manager = None
    reservations = []
    instance = None
    serve_thread = None
    producer = None
    producer_stop = Event()
    # The producer's per-segment delay is measured from the player's start, never from thread
    # start: on a loaded host the player can begin late, and a producer that already ran ahead
    # would make the injected stall vanish (stalls == 0).
    player_started_gate = Event()
    original_root = hls_server.ROOT
    with tempfile.TemporaryDirectory(prefix="smoothcast-active-hls-") as directory:
        root = Path(directory)
        hls_root, upload_root = root / "hls", root / "uploads"
        hls_root.mkdir()
        hls_server.ROOT = hls_root
        try:
            token = hashlib.sha256(f"{seed}:active-hls".encode()).hexdigest()[:32]
            playlist = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:1",
                        "#EXT-X-MEDIA-SEQUENCE:0"]
            segment_names = [f"segment-{token}-{index:05d}.ts"
                             for index in range(HLS_SEGMENT_COUNT)]
            def produce() -> None:
                if inject_slow_producer_ms and not player_started_gate.wait(30):
                    return
                for index, name in enumerate(segment_names):
                    if inject_slow_producer_ms and index and producer_stop.wait(
                            inject_slow_producer_ms / 1000):
                        return
                    _publish_benchmark_segment(hls_root / name, segment_payload)

            for name in segment_names:
                playlist.extend((f"#EXTINF:{HLS_SEGMENT_SECONDS:.1f},", name))
            playlist.append("#EXT-X-ENDLIST")
            (hls_root / f"movie-{token}.m3u8").write_text("\n".join(playlist) + "\n",
                                                          encoding="utf-8")
            hls_server.write_policy(hls_root, hls_server.make_policy("127.0.0.1", token=token))
            manager = portal_uploads.UploadManager(upload_root, early_cast_min_bytes=0)
            reservations = [(f"bench-guest-{index}", manager.create(
                f"bench-guest-{index}", "benchmark.mp4", data_path.stat().st_size,
                queue_only=True)["id"]) for index in range(uploaders)]
            with mock.patch.object(hls_server, "record_segment", lambda *_args: None), \
                    mock.patch.object(hls_server, "_note_media_request", lambda: None):
                producer = Thread(target=produce, daemon=True)
                producer.start()
                instance = hls_server.ThreadingHTTPServer(("127.0.0.1", 0), hls_server.H)
                serve_thread = Thread(target=instance.serve_forever, daemon=True)
                serve_thread.start()
                base_url = f"http://127.0.0.1:{instance.server_port}"

                def upload(owner: str, upload_id: str) -> tuple[int, list[float]]:
                    size = data_path.stat().st_size
                    samples = []
                    with data_path.open("rb") as source:
                        for start in range(0, size, portal_uploads.CHUNK_SIZE):
                            length = min(portal_uploads.CHUNK_SIZE, size - start)
                            operation = time.perf_counter()
                            manager.append(owner, upload_id,
                                           f"bytes {start}-{start + length - 1}/{size}",
                                           length, source)
                            samples.append((time.perf_counter() - operation) * 1000)
                    return size, samples

                with ThreadPoolExecutor(max_workers=uploaders) as pool:
                    futures = [pool.submit(upload, owner, upload_id)
                               for owner, upload_id in reservations]
                    player_started = time.perf_counter()
                    player_started_gate.set()
                    with urllib.request.urlopen(base_url + f"/movie-{token}.m3u8",
                                                timeout=15) as response:
                        playlist_text = response.read().decode("utf-8")
                    media_paths = [line.strip() for line in playlist_text.splitlines()
                                   if line.strip() and not line.startswith("#")]
                    if len(media_paths) != HLS_SEGMENT_COUNT:
                        raise OSError("production HLS handler returned an incomplete playlist")
                    player_buffer = player_buffer_s
                    for index, path in enumerate(media_paths):
                        segment_started = time.perf_counter()
                        if inject_player_stall_ms:
                            time.sleep(inject_player_stall_ms / 1000)
                        operation = time.perf_counter()
                        while True:
                            try:
                                with urllib.request.urlopen(
                                        base_url + "/" + path.lstrip("/"),
                                        timeout=15) as response:
                                    payload = response.read()
                                break
                            except urllib.error.HTTPError as error:
                                if (error.code != 404 or not inject_slow_producer_ms
                                        or time.perf_counter() - operation > 30):
                                    raise
                                time.sleep(.005)
                        segment_finished = time.perf_counter()
                        latency = segment_finished - operation
                        segment_latencies.append(latency * 1000)
                        segment_bytes += len(payload)
                        corrupt += _corrupt_bytes(payload, segment_payload)
                        if index == 0:
                            first_segment_s = time.perf_counter() - player_started
                        if index == 1:
                            prebuffer_ready_s = time.perf_counter() - player_started
                        elif index >= 2:
                            remaining = player_buffer - (segment_finished - segment_started)
                            if remaining < 0:
                                stalls += 1
                                stall_seconds += -remaining
                            player_buffer = min(player_buffer_s, max(0.0, remaining)
                                                + HLS_SEGMENT_SECONDS)
                    for future in futures:
                        size, samples = future.result()
                        delivered.append(size)
                        upload_latencies.extend(samples)
        finally:
            producer_stop.set()
            player_started_gate.set()
            if producer is not None:
                producer.join(timeout=5)
            if instance is not None:
                instance.shutdown()
                instance.server_close()
            if serve_thread is not None:
                serve_thread.join(timeout=2)
            if manager is not None:
                for owner, upload_id in reservations:
                    try:
                        manager.cancel(owner, upload_id)
                    except portal_uploads.UploadError:
                        pass
            shutil.rmtree(hls_root, ignore_errors=True)
            shutil.rmtree(upload_root, ignore_errors=True)
            upload_cleanup = len(list(root.iterdir()))
            hls_server.ROOT = original_root
    after = _descriptor_count()
    elapsed = time.perf_counter() - began
    cpu_after, rss_peak_bytes = _usage()
    record = {"bytes": sum(delivered) + segment_bytes, "elapsed_s": elapsed,
              "ttfb_s": first_segment_s, "playable_s": None,
              "operation_ms": [*upload_latencies, *segment_latencies],
              "per_client_bytes": delivered, "corrupt_bytes": corrupt,
              "retransmitted": 0, "stalls": stalls, "fsyncs": None,
              "fds_before": before, "fds_after": after,
              "cpu_pct": (max(0.0, (cpu_after - cpu_before) / elapsed * 100)
                          if cpu_before is not None and cpu_after is not None else None),
              "rss_mb": rss_peak_bytes / (1024 * 1024)
              if rss_peak_bytes is not None else None}
    summary = transfer_metrics.summarise(record)
    return {"scenario": "active-hls-upload", "summary": summary,
            "measurements": {"upload_clients": uploaders,
                             "upload_bytes_per_client": delivered,
                             "segments_read": len(segment_latencies),
                             "segment_bytes": segment_bytes,
                             "segment_request_ms": {
                                 f"p{p}": transfer_metrics.percentile(segment_latencies, p)
                                 for p in (50, 95, 99)},
                             "upload_operation_ms": {
                                 f"p{p}": transfer_metrics.percentile(upload_latencies, p)
                                 for p in (50, 95, 99)},
                             "time_to_first_segment_s": first_segment_s,
                             "two_segment_prebuffer_s": prebuffer_ready_s,
                             "simulated_stall_seconds": round(stall_seconds, 6),
                             "simulated_buffer_seconds": player_buffer_s,
                             "injected_player_stall_ms": inject_player_stall_ms,
                             "injected_slow_producer_ms": inject_slow_producer_ms,
                             "files_after_cleanup": upload_cleanup},
            "measurement_limits": [
                "uses the production HLS HTTP handler and UploadManager on loopback",
                "playback uses a simulated segment buffer; no decoder or receiver ran",
                "time to first segment and prebuffer are not receiver-confirmed playability",
                "CPU, RSS and storage contention are local-runner measurements"],
            "bottleneck_hypothesis": transfer_metrics.bottleneck(record),
            "invariants": [*transfer_metrics.invariants(summary),
                           *([f"upload files remained after cleanup: {upload_cleanup}"]
                             if upload_cleanup else [])]}


def _production_encoder(work_dir: Path, seed: int) -> dict:
    """Measure SmoothCast's real FFmpeg-to-HLS startup without a receiver.

    The receiver launch and server bind are isolated; the production
    ``Session.start_transcode`` command builder, encoder, playlist readiness
    checks and generated HLS output remain real. A local FFmpeg decode checks
    the completed playlist before temporary files are removed.
    """
    import streamer

    work_dir.mkdir(parents=True, exist_ok=True)
    source = work_dir / "synthetic-source.mp4"
    hls_root = work_dir / "hls"
    hls_root.mkdir()
    ffmpeg = streamer.media_tools.resolve_media_tool("ffmpeg")
    generated = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         "color=c=black:s=320x180:r=30", "-t", "8", "-an", "-c:v", "libx264",
         "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(source)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30, check=False,
    )
    if generated.returncode:
        raise RuntimeError("could not create the temporary FFmpeg benchmark source")

    media = streamer.MediaInfo(
        path=source, duration=8, width=320, height=180, fps=30,
        vcodec="h264", pix_fmt="yuv420p", size=source.stat().st_size,
    )
    first_segment_s = None
    prebuffer_s = None
    began = time.perf_counter()
    before = _descriptor_count()
    cpu_before, _ = _usage()
    real_popen = subprocess.Popen

    class FakeCastProcess:
        pid = 0
        stdout = None
        returncode = 0

        def poll(self):
            return 0

    def popen(command, *args, **kwargs):
        if command and str(command[0]) == "benchmark-catt":
            return FakeCastProcess()
        return real_popen(command, *args, **kwargs)

    session = streamer.Session(port=1)
    session.used_software_fallback = True
    original_ready = streamer.Session._first_segments_ready

    def observe_ready(current, playlist=None, count=2):
        nonlocal first_segment_s, prebuffer_s
        if first_segment_s is None and original_ready(current, playlist, count=1):
            first_segment_s = time.perf_counter() - began
        if prebuffer_s is None and original_ready(current, playlist, count=2):
            prebuffer_s = time.perf_counter() - began
        return original_ready(current, playlist, count=count)

    try:
        with (mock.patch.object(streamer, "ROOT", hls_root),
              mock.patch.object(streamer, "PROGRESS_FILE", hls_root / "progress.log"),
              mock.patch.object(streamer, "FFMPEG_LOG", hls_root / "ffmpeg.log"),
              mock.patch.object(streamer, "host_ip", return_value="127.0.0.1"),
              mock.patch.object(streamer.Session, "_start_server"),
              mock.patch.object(streamer.Session, "_await_receiver"),
              mock.patch.object(streamer.Session, "_first_segments_ready", observe_ready),
              mock.patch.object(streamer, "_save_session"),
              mock.patch.object(streamer, "clear_session"),
              mock.patch.object(streamer, "_record_transcode_event"),
              mock.patch.object(streamer.paths, "cache_dir", return_value=work_dir / "cache"),
              mock.patch.object(streamer.castctl, "catt_command", return_value=["benchmark-catt"]),
              mock.patch.object(subprocess, "Popen", side_effect=popen)):
            session.start_transcode(
                media, 0, device="benchmark-target", quality="balanced",
                audio_profile="original", subs_file=None, burn_subs=False,
                title=f"bench-{seed}", device_ip="127.0.0.1",
            )
            encoder = session.ffmpeg
            if encoder is None or encoder.wait(timeout=30) != 0:
                raise RuntimeError("production FFmpeg encoder did not finish cleanly")
            playlist = hls_root / session._playlist_name
            decode = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(playlist),
                 "-f", "null", "-"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20, check=False,
            )
            complete = session._playlist_is_complete(playlist)
            if not complete or decode.returncode:
                raise RuntimeError("production HLS output failed playlist or decode validation")
            segment_names = [line.strip() for line in playlist.read_text(encoding="utf-8").splitlines()
                             if line.strip() and not line.startswith("#")]
            segment_bytes = sum((hls_root / name).stat().st_size for name in segment_names)
            if not segment_names or any((hls_root / name).stat().st_size <= 0 for name in segment_names):
                raise RuntimeError("production encoder emitted an empty HLS segment")
    finally:
        session.stop("benchmark-target", send_stop=False)

    elapsed = time.perf_counter() - began
    cpu_after, rss_peak_bytes = _usage()
    record = {"bytes": segment_bytes, "elapsed_s": elapsed,
              "ttfb_s": first_segment_s, "playable_s": None,
              # This opt-in run produces one startup observation, not a
              # latency distribution. Keep aggregate percentiles unknown.
              "operation_ms": [],
              "per_client_bytes": [], "corrupt_bytes": 0,
              "retransmitted": 0, "stalls": None, "fsyncs": None,
              "fds_before": before, "fds_after": _descriptor_count(),
              "cpu_pct": (max(0.0, (cpu_after - cpu_before) / elapsed * 100)
                          if cpu_before is not None and cpu_after is not None else None),
              "rss_mb": rss_peak_bytes / (1024 * 1024)
              if rss_peak_bytes is not None else None}
    summary = transfer_metrics.summarise(record)
    summary["operation_ms"] = None
    return {"scenario": "production-encoder", "summary": summary,
            "measurements": {"source_bytes": source.stat().st_size,
                             "segments": len(segment_names),
                             "segment_bytes": segment_bytes,
                             "time_to_first_segment_s": first_segment_s,
                             "two_segment_prebuffer_s": prebuffer_s,
                             "local_hls_decode": "passed"},
            "measurement_limits": [
                "uses the production Session.start_transcode command builder and FFmpeg encoder",
                "two-segment prebuffer is measured; no receiver-confirmed playability is claimed",
                "one local startup sample; latency percentiles are not estimated",
                "receiver launch, GTK, and HLS server binding are isolated from this local encoder run",
                "CPU and RSS are local-runner measurements"],
            "bottleneck_hypothesis": transfer_metrics.bottleneck(record),
            "invariants": transfer_metrics.invariants(summary)}


def _read_segment_payload(path: Path) -> bytes:
    """Return one bounded deterministic segment payload from a seeded file."""
    with path.open("rb") as source:
        payload = source.read(CHUNK)
    if not payload:
        raise ValueError("active HLS benchmark needs a non-empty payload")
    return (payload * ((CHUNK + len(payload) - 1) // len(payload)))[:CHUNK]


def _put_file(url: str, source_path: Path) -> None:
    target = urlsplit(url)
    conn = HTTPConnection(target.hostname, target.port, timeout=60)
    try:
        conn.putrequest("PUT", target.path or "/")
        conn.putheader("Content-Length", str(source_path.stat().st_size))
        conn.endheaders()
        with source_path.open("rb") as source:
            for block in iter(lambda: source.read(CHUNK), b""):
                conn.send(block)
        response = conn.getresponse()
        response.read()
        if response.status != 204:
            raise OSError(f"benchmark upload returned HTTP {response.status}")
    finally:
        conn.close()


def _download(url: str, destination: Path, *, range_header: str | None = None) -> tuple[float, float]:
    headers = {"Range": range_header} if range_header else {}
    request = urllib.request.Request(url, headers=headers)
    started = time.perf_counter()
    first_byte = None
    with urllib.request.urlopen(request, timeout=60) as response, destination.open("wb") as target:
        while True:
            block = response.read(CHUNK)
            if not block:
                break
            if first_byte is None:
                first_byte = time.perf_counter() - started
            target.write(block)
    return (first_byte if first_byte is not None else time.perf_counter() - started,
            (time.perf_counter() - started) * 1000)


def run_scenario(name: str, data_path: Path, clients: int, rtt_ms: float,
                 bandwidth_mbps: float, drop_first: bool, work_dir: Path,
                 seed: int, *, player_buffer_s: float = 2.0,
                 inject_player_stall_ms: float = 0.0,
                 inject_slow_producer_ms: float = 0.0) -> dict:
    if name == "production-encoder":
        return _production_encoder(work_dir, seed)
    size = data_path.stat().st_size
    if name == "disk-backed-upload":
        return _disk_backed_upload(data_path)
    if name == "active-hls-upload":
        return _active_hls_upload(data_path, clients, seed,
                                  player_buffer_s=player_buffer_s,
                                  inject_player_stall_ms=inject_player_stall_ms,
                                  inject_slow_producer_ms=inject_slow_producer_ms)
    work_dir.mkdir(parents=True, exist_ok=True)
    origin, origin_thread, origin_url = server(
        rtt_ms, bandwidth_mbps, work_dir / "origin.bin", int(drop_first))
    destination, dest_thread, dest_url = server(
        rtt_ms, bandwidth_mbps, work_dir / "destination.bin", int(drop_first))
    latencies, delivered = [], []
    received_payloads: list[tuple[Path, int, int | None]] = []
    started = time.perf_counter()
    cpu_before, _ = _usage()
    first_byte = None
    retries = 0
    try:
        if name == "node-copy":
            target = work_dir / "copy.bin"
            begin = time.perf_counter()
            shutil.copyfile(data_path, target)
            latencies.append((time.perf_counter() - begin) * 1000)
            received_payloads = [(target, 0, None)]
            delivered = [target.stat().st_size]
        else:
            upload_url = dest_url if name == "relay-browser" else origin_url
            retries = 0
            begin = time.perf_counter()
            while True:
                try:
                    _put_file(upload_url, data_path)
                    break
                except (OSError, urllib.error.URLError):
                    if retries >= 1:
                        raise
                    retries += 1
            latencies.append((time.perf_counter() - begin) * 1000)

            if name == "node-range-receiver":
                length = min(size, CHUNK)
                sequential = list(range(0, size, length))[:4]
                rng = random.Random(seed)
                random_offsets = ([rng.randrange(0, size - length + 1)
                                   for _ in range(4)] if size > length else [])
                offsets = list(dict.fromkeys((*sequential, *random_offsets)))
                for index, offset in enumerate(offsets):
                    target = work_dir / f"range-{index}.bin"
                    first, latency = _download(
                        origin_url, target,
                        range_header=f"bytes={offset}-{min(size, offset + length) - 1}")
                    if first_byte is None:
                        first_byte = first
                    latencies.append(latency)
                    request_length = min(length, size - offset)
                    received_payloads.append((target, offset, request_length))
                    delivered.append(target.stat().st_size)
            elif name in {"guests-playing", "progressive-playing"}:
                def fetch(index: int):
                    target = work_dir / f"guest-{index}.bin"
                    first, latency = _download(origin_url, target)
                    return target, first, latency

                with ThreadPoolExecutor(max_workers=clients) as pool:
                    results = list(pool.map(fetch, range(clients)))
                received_payloads = [(path, 0, None) for path, _first, _latency in results]
                first_byte = min(result[1] for result in results)
                latencies.extend(result[2] for result in results)
                delivered = [path.stat().st_size for path, _first, _latency in results]
            else:
                target = work_dir / "received.bin"
                download_url = dest_url if name == "relay-browser" else origin_url
                first_byte, latency = _download(download_url, target)
                latencies.append(latency)
                received_payloads = [(target, 0, None)]
                delivered = [target.stat().st_size]
        corrupt = sum(_file_corrupt_bytes(path, data_path, start=start, length=length)
                      for path, start, length in received_payloads)
        elapsed = time.perf_counter() - started
        cpu_after, rss_peak_bytes = _usage()
        record = {"bytes": sum(delivered), "elapsed_s": elapsed,
                  "link_bps": _simulated_link_capacity_bps(
                      name, clients, bandwidth_mbps),
                  "ttfb_s": first_byte, "playable_s": None,
                  "operation_ms": latencies, "per_client_bytes": delivered,
                  "corrupt_bytes": corrupt, "retransmitted": size * retries,
                  # This synthetic transport has no decoder, fsync, or active
                  # playback owner. Unknown is safer than claiming zero stalls.
                  "stalls": None, "fsyncs": None, "fds_before": None, "fds_after": None,
                  "cpu_pct": (max(0.0, (cpu_after - cpu_before) / elapsed * 100)
                              if cpu_before is not None and cpu_after is not None else None),
                  "rss_mb": rss_peak_bytes / (1024 * 1024) if rss_peak_bytes is not None else None}
        summary = transfer_metrics.summarise(record)
        return {"scenario": name, "summary": summary,
                "measurement_limits": [
                    "latency samples are full transfer-operation durations, not per-chunk timings",
                    "playable_s and active-playback stalls require a real player",
                    "fsync count requires a disk-backed production-path run",
                    "file-descriptor leak delta is unavailable in this synthetic transport",
                ],
                "bottleneck_hypothesis": transfer_metrics.bottleneck(record),
                "invariants": transfer_metrics.invariants(summary)}
    finally:
        for instance, thread in ((origin, origin_thread), (destination, dest_thread)):
            instance.shutdown()
            instance.server_close()
            thread.join(timeout=2)


def explain(report_path: Path) -> dict:
    """Read-only, redacted status of a saved report: route, bottleneck, fallback."""
    report = json.loads(report_path.read_text(encoding="utf-8"))
    runs = []
    for run in report.get("runs", []):
        summary = run.get("summary") or {}
        runs.append({
            "route": run.get("scenario"), "size": run.get("size_label"),
            "mib_s": summary.get("mib_s"), "link_fraction": summary.get("link_fraction"),
            "retransmitted": summary.get("retransmitted"),
            "latency_ms": summary.get("operation_ms"),
            "bottleneck": run.get("bottleneck_hypothesis"),
            "fallback": ("retried after injected disconnect"
                         if (summary.get("retransmitted") or 0) else "none used"),
            "invariants": run.get("invariants", []),
            "regressions": run.get("baseline_regressions", []),
            "gate_failures": run.get("gate_failures", []),
            "gate_coverage": run.get("gate_coverage", [])})
    return transfer_metrics.redact({"runs": runs, "machine": report.get("machine")})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--explain", type=Path, metavar="REPORT",
                        help="print a redacted read-only status of a saved report and exit")
    parser.add_argument("--size", choices=(*SIZES, "all"), default="2m")
    parser.add_argument("--scenario", choices=(*SCENARIOS, *OPTIONAL_SCENARIOS, "all"), default="all",
                        help="production-encoder is opt-in because it launches a local FFmpeg encoder")
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--seed", type=int, default=573)
    parser.add_argument("--rtt-ms", type=float, choices=(0, .1, 1, 10, 100), default=0)
    parser.add_argument("--bandwidth-mbps", type=float, default=0,
                        help="simulated cap per GET response; 0 means unshaped")
    parser.add_argument("--drop-first-upload", action="store_true", help="inject one deterministic disconnect and retry")
    parser.add_argument("--player-buffer-s", type=float, default=2.0,
                        help="simulated active-HLS receiver buffer (default: 2 seconds)")
    parser.add_argument("--inject-player-stall-ms", type=float, default=0.0,
                        help="delay each active-HLS segment request to test stall detection")
    parser.add_argument("--inject-slow-producer-ms", type=float, default=0.0,
                        help="publish each active-HLS segment this long after the previous one")
    parser.add_argument("--baseline", type=Path, help="compare against prior JSON report")
    parser.add_argument("--tolerance", type=float, default=.25)
    parser.add_argument("--gate", action="store_true",
                        help="apply the absolute latency/fairness gates (opt-in; see transfer_metrics)")
    parser.add_argument("--trend", action="store_true",
                        help="print one compact trend line per run to stderr for CI logs")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.explain:
        print(json.dumps(explain(args.explain), indent=2, sort_keys=True))
        return 0
    if not 1 <= args.clients <= 64:
        parser.error("--clients must be in 1..64")
    if (not math.isfinite(args.bandwidth_mbps) or args.bandwidth_mbps < 0
            or not 0 <= args.tolerance < 1):
        parser.error("bandwidth must be nonnegative and tolerance in [0, 1)")
    if (not math.isfinite(args.player_buffer_s) or args.player_buffer_s <= 0
            or not math.isfinite(args.inject_player_stall_ms)
            or not 0 <= args.inject_player_stall_ms <= 60_000
            or not math.isfinite(args.inject_slow_producer_ms)
            or not 0 <= args.inject_slow_producer_ms <= 60_000):
        parser.error("player buffer must be positive and injected delays must be in 0..60000 ms")
    scenarios = SCENARIOS if args.scenario == "all" else (args.scenario,)
    sizes = ({"production": 0} if scenarios == ("production-encoder",) else
             SIZES if args.size == "all" else {args.size: SIZES[args.size]})
    runs = []
    configuration = {"seed": args.seed, "clients": args.clients,
                     "rtt_ms": args.rtt_ms,
                     "bandwidth_mbps": args.bandwidth_mbps,
                     "drop_first_upload": args.drop_first_upload,
                     "player_buffer_s": args.player_buffer_s,
                     "inject_player_stall_ms": args.inject_player_stall_ms,
                     "inject_slow_producer_ms": args.inject_slow_producer_ms}
    with tempfile.TemporaryDirectory(prefix="smoothcast-mesh-bench-") as directory:
        root = Path(directory)
        for size_name, size in sizes.items():
            source = root / f"payload-{size_name}.seeded"
            if any(scenario != "production-encoder" for scenario in scenarios):
                generate_payload(source, size, args.seed)
            else:
                source.touch()
            for scenario in scenarios:
                run = run_scenario(
                    scenario, source, args.clients, args.rtt_ms,
                    args.bandwidth_mbps, args.drop_first_upload,
                    root / f"{size_name}-{scenario}", args.seed,
                    player_buffer_s=args.player_buffer_s,
                    inject_player_stall_ms=args.inject_player_stall_ms,
                    inject_slow_producer_ms=args.inject_slow_producer_ms,
                )
                run["size_label"] = ("synthetic-source" if scenario == "production-encoder"
                                     else size_name)
                run["size_bytes"] = (run["measurements"]["source_bytes"]
                                     if scenario == "production-encoder" else size)
                run["configuration"] = (
                    {"seed": args.seed, "source_duration_s": 8,
                     "source_resolution": "320x180", "quality": "balanced",
                     "software_encode": True}
                    if scenario == "production-encoder" else configuration
                )
                runs.append(run)
    report = {"schema": 2, "machine": platform.platform(), "python": platform.python_version(),
              "harness": {"payload": "seeded temporary file",
                          "payload_io_block_bytes": CHUNK,
                          "synthetic_http_storage": "temporary files",
                          "production_path": "UploadManager for disk-backed-upload and active-hls-upload; "
                                             "server.H for active-hls-upload; streamer.Session.start_transcode "
                                             "for production-encoder"},
              "seed": args.seed,
              "size_bytes": {run["size_label"]: run["size_bytes"] for run in runs},
              "runs": runs}
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        prior = {_baseline_key(run): run["summary"] for run in baseline.get("runs", [])
                 if _baseline_key(run) is not None}
        for run in runs:
            old = prior.get(_baseline_key(run))
            run["baseline_regressions"] = transfer_metrics.compare(old, run["summary"], args.tolerance) if old else []
            if old is None:
                run["baseline_note"] = "no baseline run with the same size and configuration"
    # Absolute gates are opt-in so the default smoke stays hardware-independent;
    # the trend record is always emitted for CI logs and history (#573).
    if args.gate:
        for run in runs:
            run["gate_failures"] = transfer_metrics.absolute_gate(run["summary"], run["size_label"])
            run["gate_coverage"] = transfer_metrics.gate_coverage(run["summary"], run["size_label"])
    report["gate"] = {"enabled": bool(args.gate), "fairness_min": transfer_metrics.FAIRNESS_MIN,
                      "latency_p95_ms": dict(transfer_metrics.LATENCY_P95_MS)}
    report["trend"] = [transfer_metrics.trend_line(run["scenario"], run["size_label"], run["summary"])
                       for run in runs]
    if args.trend:
        for record in report["trend"]:
            print("trend " + json.dumps(record, sort_keys=True), file=sys.stderr)
    output = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        print(output, end="")
    return int(any(run["invariants"] or run.get("baseline_regressions") or run.get("gate_failures")
                   for run in runs))


if __name__ == "__main__":
    raise SystemExit(main())
