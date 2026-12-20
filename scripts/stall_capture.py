#!/usr/bin/env python3
"""Passively capture what happens around a buffering episode (#2276).

Run this in a terminal while casting, press Enter each time the TV shows its
buffering logo, then Ctrl-C. It samples every 0.5 s and never contacts a
receiver or the GUI: it only reads the encoder's progress file, the HLS cache
directory, the kernel's TCP view of the stream port and /proc pressure files.

    python3 scripts/stall_capture.py [--port 8767] [--window 12] [--out FILE]
    python3 scripts/stall_capture.py --analyze FILE
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import paths  # noqa: E402
import stall_capture_analysis as analysis  # noqa: E402

INTERVAL = 0.5
PROC = Path("/proc")  # Linux only: elsewhere the /proc readings are simply absent (#3605)


def _read(path: str, limit: int = 8192) -> str:
    try:
        with open(path, "rb") as handle:
            # /proc files report size 0 and cannot be tail-seeked; only seek
            # real files that are larger than the window we want.
            size = os.fstat(handle.fileno()).st_size
            if size > limit:
                handle.seek(size - limit)
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _psi(name: str) -> float | None:
    for line in _read(f"/proc/pressure/{name}").splitlines():
        if line.startswith("some"):
            for part in line.split():
                if part.startswith("avg10="):
                    return float(part[6:])
    return None


def _swap_mb() -> float | None:
    values = {}
    for line in _read("/proc/meminfo", 4096).splitlines():
        key, _, rest = line.partition(":")
        if key in ("SwapTotal", "SwapFree"):
            values[key] = int(rest.split()[0])
    if len(values) == 2:
        return (values["SwapTotal"] - values["SwapFree"]) / 1024
    return None


def _ffmpeg_cpu(state: dict) -> float | None:
    """CPU % of the busiest ffmpeg since the previous sample."""
    best = None
    now = time.monotonic()
    try:
        entries = list(PROC.iterdir())
        ticks = os.sysconf("SC_CLK_TCK")
    except (OSError, AttributeError, ValueError):  # no /proc (macOS) or no sysconf (Windows)
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            if (entry / "comm").read_text().strip() != "ffmpeg":
                continue
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            used = (int(fields[11]) + int(fields[12])) / ticks
        except (OSError, IndexError, ValueError):
            continue
        before = state.get(entry.name)
        state[entry.name] = (now, used)
        if before and now > before[0]:
            pct = 100.0 * (used - before[1]) / (now - before[0])
            best = pct if best is None else max(best, pct)
    return best


def _newest_segment_age(cache: Path) -> float | None:
    newest = None
    try:
        for entry in cache.iterdir():
            if entry.suffix in (".ts", ".m4s") and entry.name.startswith("segment-"):
                mtime = entry.stat().st_mtime
                newest = mtime if newest is None else max(newest, mtime)
    except OSError:
        return None
    return None if newest is None else max(0.0, time.time() - newest)


def _ss(port: int) -> dict:
    try:
        result = subprocess.run(["ss", "-tin", "state", "established", "sport", "=", f":{port}"],
                                capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return analysis.parse_ss(result.stdout)


def _load1() -> float | None:
    try:
        return os.getloadavg()[0]
    except (OSError, AttributeError):  # Windows has no load average
        return None


def sample(cache: Path, port: int, cpu_state: dict) -> dict:
    out = analysis.parse_progress_tail(_read(str(cache / "progress.log")))
    net = _ss(port)
    row = {"t": time.time(), "enc_out": out, "enc_cpu": _ffmpeg_cpu(cpu_state),
           "seg_age": _newest_segment_age(cache), "send_q": net.get("send_q"),
           "retrans": net.get("retrans"), "rtt_ms": net.get("rtt_ms"), "peers": net.get("peers"),
           "psi_cpu": _psi("cpu"), "psi_mem": _psi("memory"), "psi_io": _psi("io"),
           "swap_mb": _swap_mb(), "load1": _load1()}
    return {k: v for k, v in row.items() if v is not None}


def report(samples: list[dict], marks: list[float], window: float) -> str:
    lines = [f"{len(samples)} samples, {len(marks)} buffering mark(s)"]
    if not marks:
        lines.append("No marks: press Enter the moment buffering appears next time.")
    for number, mark in enumerate(marks, 1):
        result = analysis.classify_window(analysis.window_before(samples, mark, window))
        lines.append(f"\nMark {number}: most likely {result['verdict'].upper()}")
        for cause in result["causes"]:
            lines.append(f"  - {cause['kind']}: {cause['evidence']}")
    return "\n".join(lines)


def load(path: Path) -> tuple[list[dict], list[float]]:
    samples, marks = [], []
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("mark"):
            marks.append(float(row["t"]))
        else:
            samples.append(row)
    return samples, marks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8767, help="SmoothCast stream port")
    parser.add_argument("--window", type=float, default=12.0, help="seconds analysed before each mark")
    parser.add_argument("--out", type=Path, help="JSONL capture file")
    parser.add_argument("--analyze", type=Path, help="re-analyse an existing capture")
    args = parser.parse_args(argv)
    if args.analyze:
        print(report(*load(args.analyze), args.window))
        return 0
    cache = paths.hls_cache_dir()
    out = args.out or paths.cache_dir() / "captures" / time.strftime("stall-%Y%m%d-%H%M%S.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    samples: list[dict] = []
    marks: list[float] = []
    stop = threading.Event()
    lock = threading.Lock()

    def watch_keys() -> None:
        for _ in sys.stdin:
            with lock:
                marks.append(time.time())
                handle.write(json.dumps({"mark": True, "t": marks[-1]}) + "\n")
                handle.flush()
            print(f"  mark {len(marks)} recorded", flush=True)
        # stdin closed (not a terminal): keep sampling until Ctrl-C.

    print(f"Capturing to {out}\nPress Enter when the TV shows buffering; Ctrl-C to finish.", flush=True)
    cpu_state: dict = {}
    with open(out, "w", buffering=1) as handle:
        threading.Thread(target=watch_keys, daemon=True).start()
        try:
            while not stop.is_set():
                row = sample(cache, args.port, cpu_state)
                with lock:
                    samples.append(row)
                    handle.write(json.dumps(row) + "\n")
                time.sleep(INTERVAL)
        except KeyboardInterrupt:
            pass
    print("\n" + report(samples, marks, args.window))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
