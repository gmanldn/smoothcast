#!/usr/bin/env python3
"""Deterministic loopback transfer benchmark smoke for #573."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import platform
import random
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from threading import Thread
import time
import urllib.request
from unittest import mock
try:
    import resource
except ImportError:  # resource is not available on Windows.
    resource = None

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import transfer_metrics

SIZES = {"64k": 64 * 1024, "2m": 2 * 1024**2, "64m": 64 * 1024**2,
         "1g": 1024**3}
SCENARIOS = ("browser-upload-node", "node-copy", "node-range-receiver",
             "relay-browser", "progressive-playing", "guests-playing",
             "disk-backed-upload")
CHUNK = 64 * 1024


def payload(size: int, seed: int) -> bytes:
    rng = random.Random(seed)
    return rng.randbytes(size)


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
    fields = ("seed", "clients", "rtt_ms", "bandwidth_mbps", "drop_first_upload")
    if any(field not in configuration for field in fields):
        return None
    return (run.get("scenario"), run["size_bytes"],
            *(configuration[field] for field in fields))


class Handler(BaseHTTPRequestHandler):
    def do_PUT(self):
        time.sleep(self.server.rtt_ms / 1000)
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.server.drop_uploads:
            self.server.drop_uploads -= 1
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            self.connection.close()
            return
        self.server.received = body
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        body = self.server.received
        header = self.headers.get("Range")
        if header:
            start, end = map(int, header.removeprefix("bytes=").split("-", 1))
            body = body[start:end + 1]
            self.send_response(206)
        else:
            self.send_response(200)
        time.sleep(self.server.rtt_ms / 1000)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        for offset in range(0, len(body), CHUNK):
            piece = body[offset:offset + CHUNK]
            self.wfile.write(piece)
            self.wfile.flush()
            if self.server.bandwidth_mbps:
                time.sleep(len(piece) * 8 / (self.server.bandwidth_mbps * 1_000_000))

    def log_message(self, *_args):
        pass


def server(rtt_ms: float, bandwidth_mbps: float, drop_uploads: int = 0):
    instance = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    instance.received = b""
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


def _disk_backed_upload(data: bytes) -> dict:
    """Exercise the real upload manager on private temporary disk storage."""
    import portal_uploads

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
                reservation = manager.create("benchmark-owner", "benchmark.mp4", len(data),
                                             queue_only=True)
                upload_id = reservation["id"]
                for start in range(0, len(data), portal_uploads.CHUNK_SIZE):
                    chunk = data[start:start + portal_uploads.CHUNK_SIZE]
                    operation_started = time.perf_counter()
                    status = manager.append(
                        "benchmark-owner", upload_id,
                        f"bytes {start}-{start + len(chunk) - 1}/{len(data)}", len(chunk),
                        io.BytesIO(chunk))
                    durable_bytes = status["committed"]
                    operations.append((time.perf_counter() - operation_started) * 1000)
                    if first_byte is None:
                        first_byte = time.perf_counter() - began
                partial = next(Path(directory).glob("*.partial"))
                received = partial.read_bytes()
                corrupt = int(hashlib.sha256(received).digest() != hashlib.sha256(data).digest())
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
    record = {"bytes": len(data), "elapsed_s": elapsed, "ttfb_s": first_byte,
              "playable_s": None, "operation_ms": operations,
              "per_client_bytes": [len(data)], "corrupt_bytes": corrupt,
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


def run_scenario(name: str, data: bytes, clients: int, rtt_ms: float, bandwidth_mbps: float, drop_first: bool) -> dict:
    if name == "disk-backed-upload":
        return _disk_backed_upload(data)
    origin, origin_thread, origin_url = server(rtt_ms, bandwidth_mbps, int(drop_first))
    destination, dest_thread, dest_url = server(rtt_ms, bandwidth_mbps, int(drop_first))
    latencies, delivered = [], []
    received_payloads = []
    started = time.perf_counter()
    cpu_before, _ = _usage()
    first_byte = None
    retries = 0
    try:
        with tempfile.TemporaryDirectory(prefix="smoothcast-bench-") as directory:
            source = Path(directory) / "source"
            source.write_bytes(data)
            if name == "node-copy":
                target = Path(directory) / "copy"
                begin = time.perf_counter()
                shutil.copyfile(source, target)
                latencies.append((time.perf_counter() - begin) * 1000)
                received = target.read_bytes()
                received_payloads = [received]
                expected = data
            else:
                upload_url = origin_url
                if name == "relay-browser":
                    upload_url = dest_url
                request = urllib.request.Request(upload_url, data=data, method="PUT")
                begin = time.perf_counter()
                retries = 0
                while True:
                    try:
                        with urllib.request.urlopen(request, timeout=60) as response:
                            response.read()
                        break
                    except (OSError, urllib.error.URLError):
                        if retries >= 1:
                            raise
                        retries += 1
                latencies.append((time.perf_counter() - begin) * 1000)

                if name == "node-range-receiver":
                    request = urllib.request.Request(origin_url, headers={
                        "Range": f"bytes=0-{min(len(data), CHUNK) - 1}"})
                    with urllib.request.urlopen(request, timeout=60) as response:
                        received = response.read()
                    received_payloads = [received]
                    expected = data[:CHUNK]
                elif name == "relay-browser":
                    with urllib.request.urlopen(dest_url, timeout=60) as response:
                        received = response.read()
                    received_payloads = [received]
                    expected = data
                elif name in {"guests-playing", "progressive-playing"}:
                    def fetch(_index):
                        began = time.perf_counter()
                        with urllib.request.urlopen(origin_url, timeout=60) as response:
                            first = response.read(CHUNK)
                            elapsed_first = time.perf_counter() - began
                            rest = response.read()
                        return first + rest, elapsed_first, (time.perf_counter() - began) * 1000
                    with ThreadPoolExecutor(max_workers=clients) as pool:
                        results = list(pool.map(fetch, range(clients)))
                    received_payloads = [result[0] for result in results]
                    received = received_payloads[0]
                    first_byte = min(result[1] for result in results)
                    latencies.extend(result[2] for result in results)
                    delivered.extend(len(result[0]) for result in results)
                    expected = data
                else:
                    with urllib.request.urlopen(origin_url, timeout=60) as response:
                        received = response.read()
                    received_payloads = [received]
                    expected = data
            corrupt = sum(_corrupt_bytes(item, expected) for item in received_payloads)
            if name not in {"guests-playing", "progressive-playing"}:
                delivered.append(len(received))
            elapsed = time.perf_counter() - started
            cpu_after, rss_peak_bytes = _usage()
            record = {"bytes": sum(delivered), "elapsed_s": elapsed,
                      "link_bps": _simulated_link_capacity_bps(
                          name, clients, bandwidth_mbps),
                      "ttfb_s": first_byte, "playable_s": None,
                      "operation_ms": latencies, "per_client_bytes": delivered,
                      "corrupt_bytes": corrupt, "retransmitted": len(data) * retries,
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", choices=(*SIZES, "all"), default="2m")
    parser.add_argument("--scenario", choices=(*SCENARIOS, "all"), default="all")
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--seed", type=int, default=573)
    parser.add_argument("--rtt-ms", type=float, choices=(0, .1, 1, 10, 100), default=0)
    parser.add_argument("--bandwidth-mbps", type=float, default=0,
                        help="simulated cap per GET response; 0 means unshaped")
    parser.add_argument("--drop-first-upload", action="store_true", help="inject one deterministic disconnect and retry")
    parser.add_argument("--baseline", type=Path, help="compare against prior JSON report")
    parser.add_argument("--tolerance", type=float, default=.25)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 1 <= args.clients <= 64:
        parser.error("--clients must be in 1..64")
    if args.bandwidth_mbps < 0 or not 0 <= args.tolerance < 1:
        parser.error("bandwidth must be nonnegative and tolerance in [0, 1)")
    sizes = SIZES if args.size == "all" else {args.size: SIZES[args.size]}
    scenarios = SCENARIOS if args.scenario == "all" else (args.scenario,)
    runs = []
    configuration = {"seed": args.seed, "clients": args.clients,
                     "rtt_ms": args.rtt_ms,
                     "bandwidth_mbps": args.bandwidth_mbps,
                     "drop_first_upload": args.drop_first_upload}
    for size_name, size in sizes.items():
        for scenario in scenarios:
            run = run_scenario(
                scenario, payload(size, args.seed), args.clients, args.rtt_ms,
                args.bandwidth_mbps, args.drop_first_upload,
            )
            run["size_label"] = size_name
            run["size_bytes"] = size
            run["configuration"] = configuration
            runs.append(run)
    report = {"schema": 2, "machine": platform.platform(), "python": platform.python_version(),
              "seed": args.seed, "size_bytes": sizes, "runs": runs}
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        prior = {_baseline_key(run): run["summary"] for run in baseline.get("runs", [])
                 if _baseline_key(run) is not None}
        for run in runs:
            old = prior.get(_baseline_key(run))
            run["baseline_regressions"] = transfer_metrics.compare(old, run["summary"], args.tolerance) if old else []
            if old is None:
                run["baseline_note"] = "no baseline run with the same size and configuration"
    output = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        print(output, end="")
    return int(any(run["invariants"] or run.get("baseline_regressions") for run in runs))


if __name__ == "__main__":
    raise SystemExit(main())
