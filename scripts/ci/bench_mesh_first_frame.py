#!/usr/bin/env python3
"""Seconds from Play to the first segment of a film held on another computer, by stage (#9319).

    python3 scripts/ci/bench_mesh_first_frame.py --runs 20 --output report.json

Two real daemons on loopback (``tests/mesh_cluster.py``): node B holds the films and
node A casts them to a fake receiver. Each play uses a film A has never read. The same
film content held on A itself is played in turn as the control, so the two differ only
in where the film is. The copy A makes beside playback is held back while timing.

Not covered: a real TV (the clock stops when the fake receiver has the first segment,
before a TV would decode it), a real network, a graphics chip, and direct play, which
the product never uses for a film on another computer.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
BUDGET_S = 4.0                  # docs/VISION.md: a converted film, p95
STALL_AT = 1024 * 1024          # above a playback block, so only the whole copy is held
FIXTURE = "h264_high40_1080p30_aac.mp4"
# Stage -> (from, to): consecutive, so they add up to the total.
STAGES = {
    "request": ("asked", "load_begins"),
    "find_peer": ("load_begins", "peer_found"),
    "probe": ("peer_found", "probed"),
    "prepare": ("probed", "encoder_spawned"),
    "encode_first_segment": ("encoder_spawned", "one_segment"),
    "encode_second_segment": ("one_segment", "segments_ready"),
    "start_cast_helper": ("segments_ready", "helper_connected"),
    "launch_and_load": ("helper_connected", "load_received"),
    "fetch_segment": ("load_received", "first_segment"),
}

# Runs inside each daemon, before it starts: stamps the product's own steps. CLOCK_MONOTONIC
# is one clock for every process of a Linux host, so these compare with the receiver's.
HOOKS = '''
import functools as _f, time as _t, os as _o
_log = open(_o.path.join(_o.getcwd(), "stages.jsonl"), "a", buffering=1)
def _mark(name, **more):
    _log.write(json.dumps({"stage": name, "at": _t.monotonic(), **more}) + "\\n")
def _around(owner, name, before=None, after=None):
    inner = getattr(owner, name)
    @_f.wraps(inner)
    def outer(*a, **k):
        if before: _mark(before)
        value = inner(*a, **k)
        if after: _mark(after)
        return value
    setattr(owner, name, outer)
import cast_receiver_port, mesh_playback_source, streamer
_around(cast_receiver_port.CastReceiverPort, "_load_entry", before="load_begins")
_around(cast_receiver_port.CastReceiverPort, "_load", before="peer_found")
_around(streamer, "ffprobe", after="probed")
_around(streamer, "ffprobe_mesh", after="probed")
_around(mesh_playback_source.MeshPlaybackSource, "_get", before="block_asked", after="block")
_phase = streamer.Session._phase
def _stamped(self, name):
    _mark(name)
    return _phase(self, name)
streamer.Session._phase = _stamped
_ready = streamer.Session._first_segments_ready
def _segments(self, playlist, count=2):
    if not getattr(self, "_bench_one", False) and _ready(self, playlist, 1):
        self._bench_one = True
        _mark("one_segment")
    return _ready(self, playlist, count)
streamer.Session._first_segments_ready = _segments
# EXPERIMENT ONLY: what the change proposed for src/streamer.py would do. Not product code.
import ffmpeg_compat
_encoder_input = streamer._browser_encoder_input
def _proposed(media):
    args = _encoder_input(media)
    if _o.path.exists(_o.path.join(_o.path.dirname(_log.name), "proposed")) and streamer._is_mesh_source(media.browser_source):
        return ffmpeg_compat.initial_burst_args() + args
    return args
streamer._browser_encoder_input = _proposed
'''


class Stamped(list):
    """The fake receiver's call log, with the time each message arrived."""

    def __init__(self, rows) -> None:
        super().__init__(rows)
        self.times: list[tuple[float, str]] = []

    def append(self, row) -> None:
        self.times.append((time.monotonic(), row[1].get("type", "")))
        super().append(row)

    def first(self, kind: str, since: float) -> float:
        return next(at for at, name in list(self.times) if name == kind and at >= since)


def percentile(values: list[float], share: float) -> float:
    """Nearest rank: always a value that was measured."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def spread(values: list[float]) -> dict:
    return {"n": len(values), "min": round(min(values), 2), "median": round(statistics.median(values), 2),
            "p95": round(percentile(values, 0.95), 2), "max": round(max(values), 2)}


def split(marks: dict[str, float]) -> dict[str, float]:
    """Seconds spent in each stage; they add up to ``total``."""
    found = {name: marks[end] - marks[start] for name, (start, end) in STAGES.items()}
    return {**found, "total": marks["first_segment"] - marks["asked"]}


def summarise(rows: list[dict]) -> dict:
    """Per arm: the first play by itself, then the spread of every later one."""
    out = {}
    for arm in dict.fromkeys(row["arm"] for row in rows):
        mine = [row["stages"] for row in rows if row["arm"] == arm]
        later = mine[1:] or mine
        out[arm] = {"first_play_s": round(mine[0]["total"], 2),
                    "stages_s": {name: spread([row[name] for row in later]) for name in mine[0]}}
    return out


def table(summary: dict) -> str:
    lines = []
    for arm, data in summary.items():
        total = data["stages_s"]["total"]
        lines += [f"### {arm}: median {total['median']} s, p95 {total['p95']} s "
                  f"(budget {BUDGET_S:g} s), first play {data['first_play_s']} s", "",
                  "| Stage | n | min | median | p95 | max |", "|---|---|---|---|---|---|"]
        lines += [f"| {name} | {s['n']} | {s['min']} | {s['median']} | {s['p95']} | {s['max']} |"
                  for name, s in data["stages_s"].items()]
        lines.append("")
    return "\n".join(lines)


def films(directory: Path, count: int, suffix: str) -> list[Path]:
    """Films with the same picture and sound, and different bytes and lengths."""
    sys.path.insert(0, str(ROOT / "scripts" / "ci"))
    import make_media_corpus

    entry, = make_media_corpus.generate(directory, only={FIXTURE})["files"]
    if not entry["generated"]:
        raise RuntimeError(f"FFmpeg could not make the film: {entry['reason']}")
    made = []
    for number in range(count):
        path = directory / f"Film {number:03d}{suffix}"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-stream_loop", "-1", "-i", str(directory / FIXTURE),
                        "-c", "copy", "-metadata", f"comment=film {number}", "-t", f"{30 + number / 10:.1f}", str(path)],
                       check=True, timeout=60)
        made.append(path)
    return made


def marks_since(path: Path, asked: float) -> dict:
    """The first time each step was reached after *asked*, and the blocks read by then."""
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    rows = [row for row in rows if row["at"] >= asked]
    marks: dict = {}
    for row in rows:
        marks.setdefault(row["stage"], row["at"])
    ready = marks.get("segments_ready", 0.0)
    marks["blocks"] = sum(row["stage"] == "block" and row["at"] <= ready for row in rows)
    return marks


def play(cluster, wait_for, film: Path, arm: str, cold: bool = False) -> dict:
    node = cluster.nodes[0]
    receiver, room = node.receiver, node.client
    target = room.device_target(wait=30)
    revision = room.state()["queue_revision"]
    before = len(receiver.segments_played)
    flag = node.sandbox.root / "proposed"
    flag.touch() if arm == "proposed" else flag.unlink(missing_ok=True)
    if cold:
        subprocess.run(["sudo", "-n", "sh", "-c", "sync; echo 3 > /proc/sys/vm/drop_caches"], check=True)
    if arm == "local":
        asked = time.monotonic()
        cluster.cast(0, node.share / film.name)
    else:
        cluster.proxy.stall((0, 1), STALL_AT)
        key, = {key for _origin, title, key in cluster.shared_items(0) if title == film.stem}
        asked = time.monotonic()
        reply = room.action("play_key", key=key, cast_target=target, queue_revision=revision,
                            queue_command_id=f"bench-{film.stem.replace(' ', '-')}")
        if "Mesh playback" not in str(reply):
            raise RuntimeError(f"not played from the other computer: {reply}")
    acknowledged = time.monotonic()
    wait_for(lambda: len(receiver.segments_played) > before, f"no segment of {film.name}: {node.log()}", 60)
    marks = marks_since(node.sandbox.root / "stages.jsonl", asked)
    # The helper is a new process each time: its CONNECT is the first after the segments are ready.
    marks.update(asked=asked, load_received=receiver.calls.first("LOAD", asked),
                 helper_connected=receiver.calls.first("CONNECT", marks["segments_ready"]),
                 first_segment=receiver.segments_played[before][0])
    time.sleep(1.0)
    room.action("stop")
    wait_for(lambda: room.state()["state"] == "IDLE", "Stop left the room playing", 20)
    if arm != "local":              # the held copy now finishes, so it cannot disturb the next play
        cluster.proxy.release((0, 1))
        wait_for(lambda: not list(node.sandbox.root.glob("cache/*/house/*.part*")), "a copy never finished", 60)
    return {"arm": arm, "film": film.name, "acknowledged": acknowledged - asked,
            "blocks": marks["blocks"], "stages": split(marks)}


def measure(runs: int, arms: list[str], suffix: str, *, cold: bool = False, delay_ms: float = 0) -> list[dict]:
    sys.path[:0] = [str(ROOT / "tests")]
    import mesh_cluster

    if "import sc_core_daemon\n" not in mesh_cluster.DRIVER:
        raise RuntimeError("mesh_cluster.DRIVER no longer has the line these hooks go before")
    mesh_cluster.DRIVER = mesh_cluster.DRIVER.replace(
        "import sc_core_daemon\n", HOOKS + "import sc_core_daemon\n")
    rows = []
    with tempfile.TemporaryDirectory(prefix="sc-first-frame-") as folder:
        made = films(Path(folder), runs * len(arms), suffix)
        plan = [(arms[number % len(arms)], film) for number, film in enumerate(made)]
        with mesh_cluster.Cluster(2) as cluster:
            receiver = cluster.nodes[0].receiver
            receiver.calls, receiver.follow_live, receiver.fetch_timeout = Stamped(receiver.calls), True, 10.0
            cluster.wait_listed(2)
            for arm, film in plan:
                cluster.add_file(0 if arm == "local" else 1, film)
            remote = {film.stem for arm, film in plan if arm != "local"}
            mesh_cluster.wait_for(lambda: {t for _o, t, _k in cluster.shared_items(0)} >= remote,
                                  "A never listed every film on B", 120)
            cluster.proxy.delay(delay_ms)
            for arm, film in plan:
                rows.append(play(cluster, mesh_cluster.wait_for, film, arm, cold))
                print(arm, film.name, {k: round(v, 2) for k, v in rows[-1]["stages"].items()},
                      "blocks", rows[-1]["blocks"], flush=True)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=20, help="plays per arm")
    parser.add_argument("--container", choices=("mp4", "mkv"), default="mp4")
    parser.add_argument("--busy", type=int, default=0, help="processes that keep a core busy meanwhile")
    parser.add_argument("--cold", action="store_true", help="empty the disk cache before each play (needs sudo)")
    parser.add_argument("--delay-ms", type=float, default=0, help="delay added to each message on the link")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux"):
        parser.error("needs Linux loopback aliases")
    burners = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(args.busy)]
    try:
        rows = measure(args.runs, ["mesh", "proposed", "local"], f".{args.container}",
                       cold=args.cold, delay_ms=args.delay_ms)
    finally:
        for burner in burners:
            burner.kill()
            burner.wait()
    summary = summarise(rows)
    version = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=True).stdout.split("\n")[0]
    report = {"host": {"cpus": os.cpu_count(), "platform": platform.platform(), "ffmpeg": version,
                       "busy": args.busy, "container": args.container,
                       "cold": args.cold, "delay_ms": args.delay_ms},
              "budget_s": BUDGET_S, "summary": summary, "plays": rows}
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"{report['host']}\n\n{table(summary)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
