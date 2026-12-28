#!/usr/bin/env python3
"""The "Engineering bar" budgets of docs/VISION.md, measured and ratcheted (#9431).

    python3 scripts/ci/vision_budgets.py --check            # measure, compare, fail on regressions
    python3 scripts/ci/vision_budgets.py --write --runner X # record docs/vision-budgets.json

Loopback only: the portal and one headless daemon run against fake receivers,
and the paint time comes from headless Chrome with a 4x CPU throttle. A budget
this script cannot measure yet is listed as ``not_measured`` with the reason,
never guessed.
"""
from __future__ import annotations

import argparse
import datetime
import functools
import gzip
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "src", ROOT / "scripts", ROOT / "setup", ROOT):
    sys.path.insert(0, str(_path))

RESULTS = ROOT / "docs" / "vision-budgets.json"
WORSENING = 0.10
JOIN_POLL = 0.25  # a room answers four reads a second; asking faster earns a one-second wait
# key: (budget text in docs/VISION.md, limit, unit, runner independent)
BUDGETS = {
    "control_ack_p95_ms": ("Control action acknowledged on the LAN", 150, "ms", False),
    "direct_first_frame_p95_s": ("Tap Play to first frame, direct play", 2, "s", False),
    "transcode_first_frame_p95_s": ("Tap Play to first frame, transcode", 4, "s", False),
    "next_item_start_s": ("Next queue item start after warm-up", 1, "s", False),
    "join_visible_typical_s": ("Node joins, visible everywhere (typical)", 1, "s", False),
    "join_visible_p99_s": ("Node joins, visible everywhere (p99)", 3, "s", False),
    "leave_handoff_s": ("Node leaves, streams handed off", 3, "s", False),
    "leave_playback_gap_s": ("Node leaves, playback gap", 1, "s", False),
    "web_first_paint_s": ("Web remote first paint, 4x CPU throttle", 1, "s", False),
    "web_js_css_gzip_kb": ("Web remote JS + CSS, gzipped", 60, "KB", True),
    "idle_cpu_core_percent": ("Idle node CPU, percent of one core", 1, "%", False),
    "idle_mesh_bytes_per_s": ("Idle node mesh traffic", 2048, "B/s", False),
}
NOT_MEASURED = {
    "transcode_first_frame_p95_s": "no harness times the first complete segment yet (see #9212)",
    "next_item_start_s": "no harness times a warmed queue advance yet",
    "join_visible_typical_s": "measured by this script on Linux; no value recorded yet",
    "join_visible_p99_s": "measured by this script on Linux; no value recorded yet",
    "leave_handoff_s": "needs two daemons with a playing stream",
    "leave_playback_gap_s": "needs two daemons with a playing stream",
    "idle_mesh_bytes_per_s": "measured by this script on Linux; no value recorded yet",
}
# What each number is, so a narrow proxy is not read as the whole journey.
METHODS = {
    "control_ack_p95_ms": "worst action p95, 8 phones, real portal, fake receiver (no daemon)",
    "direct_first_frame_p95_s": "CAST command to PLAYING through the Cast backend against FakeCast; "
                                "excludes the portal and queue",
    "web_first_paint_s": "median first contentful paint, headless Chrome, 390px, loopback",
    "web_js_css_gzip_kb": "inline script and style of the served room page, gzip -9",
    "idle_cpu_core_percent": "headless daemon and children over 60 s, no mesh peer",
    "join_visible_typical_s": "median of 8 joins of a third daemon: from its room answering to all "
                              "three listing each other, read every 0.25 s; excludes the daemon's own start",
    "join_visible_p99_s": "slowest of the same 8 joins, which bounds p99 only for that sample",
    "idle_mesh_bytes_per_s": "every byte between two idle daemons over 60 s, both directions",
}
# Open issues that own an over-budget value.
TRACKING = {"web_js_css_gzip_kb": 9432, "web_first_paint_s": 9432}
DEFAULT_TRACKING = 9431


def _serve_portal():
    """A real portal on loopback with a fake receiver; returns (server, port)."""
    import control_latency_benchmark as clb
    import portal

    server = portal._PortalHTTPServer(("127.0.0.1", 0), "000000",
                                      clb.FakeReceiver(0.03).dispatch, pin_required=False)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01},
                     daemon=True).start()
    return server, server.server_address[1]


def served_page() -> str:
    from http.client import HTTPConnection

    server, port = _serve_portal()
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
        reply = conn.getresponse()
        body = reply.read()
        conn.close()
        if reply.status != 200:
            raise RuntimeError(f"GET / returned {reply.status}")
        if reply.getheader("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        return body.decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()


def js_css_gzip_kb(page: str) -> float:
    """Gzipped size of the page's inline script and style; refuses unseen external files."""
    if re.search(r"<script[^>]*\ssrc=|<link[^>]*rel=.?stylesheet", page):
        raise RuntimeError("the page now loads external JS/CSS; count those files here")
    parts = re.findall(r"<(script|style)\b[^>]*>(.*?)</\1>", page, re.S)
    if not parts:
        raise RuntimeError("no script or style found in the served page")
    return round(len(gzip.compress("".join(text for _, text in parts).encode(), 9)) / 1024, 1)


def measure_control_ack() -> float:
    import control_latency_benchmark as clb

    return max(row["ack_p95"] for row in clb.measure(8, 15).values())


def measure_direct_first_frame(trials: int = 10) -> float:
    import control_latency_benchmark as clb
    import reliability_benchmark

    return round(clb.percentile([reliability_benchmark.one_trial() for _ in range(trials)],
                                0.95) / 1000, 3)


def measure_first_paint(rounds: int = 5) -> float:
    from playwright.sync_api import sync_playwright

    server, port = _serve_portal()
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(channel="chrome", headless=True)
            try:
                times = []
                for _ in range(rounds):
                    context = browser.new_context(viewport={"width": 390, "height": 844})
                    page = context.new_page()
                    context.new_cdp_session(page).send("Emulation.setCPUThrottlingRate", {"rate": 4})
                    page.goto(f"http://127.0.0.1:{port}/")
                    handle = page.wait_for_function(
                        "() => (performance.getEntriesByName('first-contentful-paint')[0]||{}).startTime",
                        timeout=30000)
                    times.append(handle.json_value())
                    context.close()
            finally:
                browser.close()
        return round(statistics.median(times) / 1000, 3)
    finally:
        server.shutdown()
        server.server_close()


def measure_idle_cpu(window: float = 60.0, settle: float = 15.0) -> float:
    """CPU of an idle headless daemon and its children over *window* seconds."""
    import headless_e2e as e2e
    import psutil
    from fakecast.receiver import FakeCastReceiver

    def busy(process) -> float:
        total = 0.0
        for member in (process, *process.children(recursive=True)):
            try:
                spent = member.cpu_times()
            except psutil.NoSuchProcess:
                continue
            total += spent.user + spent.system + spent.children_user + spent.children_system
        return total

    sandbox = e2e.Sandbox()
    daemon = None
    try:
        with FakeCastReceiver(port=0) as receiver:
            daemon = subprocess.Popen(
                [sys.executable, str(ROOT / "src" / "sc_core_daemon.py")], cwd=sandbox.root,
                env=sandbox.service_env(receiver.port), stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            if not e2e.wait_for_socket(sandbox, daemon, 60):
                raise RuntimeError("the headless daemon did not become ready")
            time.sleep(settle)
            process = psutil.Process(daemon.pid)
            before, start = busy(process), time.monotonic()
            time.sleep(window)
            return round(100 * (busy(process) - before) / (time.monotonic() - start), 2)
    finally:
        if daemon and daemon.poll() is None:
            daemon.terminate()
            try:
                daemon.wait(20)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait()
        sandbox.close()


def _cluster(n: int, **options):
    """Real daemons on loopback aliases, their traffic through the counting proxy."""
    sys.path.insert(0, str(ROOT / "tests"))
    import mesh_cluster

    return mesh_cluster.Cluster(n, **options)


def lists_all(cluster, node: int, count: int = 3) -> bool:
    """Whether *node* lists every computer; its room can answer before its mesh runs (503)."""
    try:
        return len(cluster.peers(node)) == count
    except AssertionError:  # the harness asserts 200; a node that never answers hits the deadline
        return False


@functools.lru_cache(maxsize=1)
def measure_joins(joins: int = 8) -> tuple[float, ...]:
    """Seconds from a joiner's room answering to every node listing all three, sorted."""
    times = []
    with _cluster(3, deferred=(2,)) as cluster:
        cluster.wait_listed(2, nodes=(0, 1))
        for _ in range(joins):
            cluster.start(2)
            start = time.monotonic()
            deadline = start + 30
            waiting = {0, 1, 2}
            while waiting := {node for node in waiting if not lists_all(cluster, node)}:
                if time.monotonic() > deadline:
                    raise RuntimeError("a joining node was not listed everywhere within 30 s")
                time.sleep(JOIN_POLL)
            times.append(round(time.monotonic() - start, 3))
            cluster.stop(2)
            cluster.wait_listed(2, nodes=(0, 1))
    return tuple(sorted(times))


def measure_idle_mesh_bytes(window: float = 60.0, settle: float = 15.0) -> float:
    """Bytes a second one idle node sends and receives, with one peer."""
    with _cluster(2) as cluster:
        cluster.wait_listed(2)
        time.sleep(settle)
        before, start = cluster.proxy.carried, time.monotonic()
        time.sleep(window)
        return round((cluster.proxy.carried - before) / (time.monotonic() - start), 1)


MEASURES = {
    "control_ack_p95_ms": measure_control_ack,
    "direct_first_frame_p95_s": measure_direct_first_frame,
    "web_first_paint_s": measure_first_paint,
    "web_js_css_gzip_kb": lambda: js_css_gzip_kb(served_page()),
    "idle_cpu_core_percent": measure_idle_cpu,
}
if sys.platform.startswith("linux"):  # the cluster needs Linux loopback aliases
    MEASURES |= {
        "join_visible_typical_s": lambda: round(statistics.median(measure_joins()), 3),
        "join_visible_p99_s": lambda: measure_joins()[-1],
        "idle_mesh_bytes_per_s": measure_idle_mesh_bytes,
    }


def entry(key: str, value: float | None) -> dict:
    title, limit, unit, _ = BUDGETS[key]
    row = {"budget": title, "limit": limit, "unit": unit, "value": value}
    if key in METHODS:
        row["method"] = METHODS[key]
    if value is None:
        row.update(status="not_measured", reason=NOT_MEASURED.get(key, "not run"),
                   issue=DEFAULT_TRACKING)
    elif value <= limit:
        row["status"] = "pass"
    else:
        row.update(status="over", issue=TRACKING.get(key, DEFAULT_TRACKING))
    return row


def regressions(recorded: dict, current: dict[str, float], runner: str) -> list[str]:
    """Why *current* values are worse than the *recorded* report allows.

    A passing budget may not start failing; an over-budget one may not grow by
    more than 10%. Timings from a different runner type are not comparable for
    the second rule.
    """
    problems = []
    for key, value in current.items():
        old = recorded["budgets"][key]
        limit, portable = BUDGETS[key][1], BUDGETS[key][3]
        if old["status"] == "pass" and value > limit:
            problems.append(f"{key}: {value} is now over the budget of {limit}")
        elif (old["status"] == "over" and (portable or runner == recorded["runner"])
              and value > old["value"] * (1 + WORSENING)):
            problems.append(f"{key}: {value} is more than 10% worse than {old['value']}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--write", action="store_true")
    parser.add_argument("--runner", default=os.environ.get("SMOOTHCAST_BENCHMARK_RUNNER", "local"))
    args = parser.parse_args(argv)
    os.environ.setdefault("SMOOTHCAST_TEST_CONTEXT", "1")
    current = {}
    for key, measure in MEASURES.items():
        current[key] = measure()
        print(f"{key}: {current[key]} (budget {BUDGETS[key][1]})", flush=True)
    if args.check:
        problems = regressions(json.loads(RESULTS.read_text("utf-8")), current, args.runner)
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                            text=True, check=True).stdout.strip()
    report = {"date": datetime.date.today().isoformat(), "commit": commit, "runner": args.runner,
              "budgets": {key: entry(key, current.get(key)) for key in BUDGETS}}
    RESULTS.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
