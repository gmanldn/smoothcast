"""Classify a buffering episode from passively captured samples (#2276).

Pure: no GTK, no process, no network, no disk. ``scripts/stall_capture.py``
collects one sample dict every ~0.5 s; :func:`classify_window` looks at the
seconds before a user "I saw buffering" mark and says whether the encoder,
segment production, segment delivery to the receiver, or host pressure is the
most likely culprit, with the numbers that support it.

Sample keys (all optional; a missing value means "not observable"):
``t`` wall seconds, ``enc_out`` ffmpeg out_time seconds, ``enc_cpu`` ffmpeg
CPU %, ``seg_age`` seconds since the newest HLS segment was written,
``send_q`` largest Send-Q bytes over receiver connections, ``retrans`` total
retransmits seen, ``rtt_ms`` worst RTT, ``psi_cpu``/``psi_mem``/``psi_io``
avg10 "some" pressure %, ``swap_mb`` swap in use.
"""
from __future__ import annotations

import re

SEGMENT_SECONDS = 2.0
ENCODER_SLOW = 0.8          # instantaneous encoder speed below this is a dip
ENCODER_DIP_SECONDS = 3.0   # ...for this long counts as an encoder stall
SEGMENT_STALE_SECONDS = 3 * SEGMENT_SECONDS
SEND_Q_BACKLOG = 256 * 1024  # bytes queued to the receiver and not yet read
RETRANS_BURST = 5
PSI_MEM_HIGH = 5.0
PSI_CPU_HIGH = 40.0
PSI_IO_HIGH = 10.0

_SS_HEAD = re.compile(r"^(?:[A-Za-z-]+\s+)?(\d+)\s+(\d+)\s+(\S+)\s+(\S+)")
_RETRANS = re.compile(r"retrans:(\d+)/(\d+)")
_RTT = re.compile(r"\brtt:([\d.]+)/")


def parse_progress_tail(text: str) -> float | None:
    """Latest ``out_time_us`` in ffmpeg -progress output, as seconds."""
    values = re.findall(r"out_time_us=(\d+)", text or "")
    return int(values[-1]) / 1e6 if values else None


def parse_ss(text: str, *, ignore_local: bool = True) -> dict:
    """Summarise ``ss -tin`` output: worst Send-Q, retransmits and RTT.

    Connections to loopback are ignored: the receiver is always remote.
    """
    send_q = retrans = 0
    rtt = 0.0
    peers = 0
    current_remote = True
    for line in (text or "").splitlines():
        head = _SS_HEAD.match(line.strip())
        if head and not line.startswith((" ", "\t")):
            peer = head.group(4)
            current_remote = not (ignore_local and (peer.startswith("127.") or peer.startswith("[::1]")))
            if current_remote:
                peers += 1
                send_q = max(send_q, int(head.group(2)))
            continue
        if not current_remote:
            continue
        found = _RETRANS.search(line)
        if found:
            retrans += int(found.group(2))
        found = _RTT.search(line)
        if found:
            rtt = max(rtt, float(found.group(1)))
    return {"send_q": send_q, "retrans": retrans, "rtt_ms": rtt, "peers": peers}


def _series(samples: list[dict], key: str) -> list[tuple[float, float]]:
    return [(s["t"], float(s[key])) for s in samples
            if isinstance(s.get("t"), (int, float)) and isinstance(s.get(key), (int, float))]


def encoder_dips(samples: list[dict]) -> tuple[float, float]:
    """(slowest sustained speed, longest dip seconds) from ``enc_out`` deltas."""
    points = _series(samples, "enc_out")
    worst_speed = 1.0 if len(points) < 2 else float("inf")
    longest = run = 0.0
    for (t0, o0), (t1, o1) in zip(points, points[1:]):
        dt = t1 - t0
        if dt <= 0:
            continue
        speed = (o1 - o0) / dt
        worst_speed = min(worst_speed, speed)
        run = run + dt if speed < ENCODER_SLOW else 0.0
        longest = max(longest, run)
    return (0.0 if worst_speed == float("inf") else worst_speed), longest


def classify_window(samples: list[dict]) -> dict:
    """Most likely cause for the samples leading up to one buffering mark."""
    causes: list[tuple[str, str]] = []
    worst_speed, dip = encoder_dips(samples)
    if dip >= ENCODER_DIP_SECONDS:
        causes.append(("encoder", f"encoder ran below {ENCODER_SLOW:.1f}x for {dip:.1f}s (worst {worst_speed:.2f}x)"))
    ages = [v for _, v in _series(samples, "seg_age")]
    if ages and max(ages) > SEGMENT_STALE_SECONDS:
        causes.append(("production", f"no new HLS segment for {max(ages):.1f}s (normal {SEGMENT_SECONDS:.0f}s)"))
    queues = [v for _, v in _series(samples, "send_q")]
    backlog = sum(1 for v in queues if v >= SEND_Q_BACKLOG)
    retrans = [v for _, v in _series(samples, "retrans")]
    burst = (max(retrans) - min(retrans)) if retrans else 0
    if backlog >= 2:
        causes.append(("delivery", f"{max(queues) / 1024:.0f} KiB queued to the receiver for {backlog} samples (receiver not reading)"))
    elif burst >= RETRANS_BURST:
        causes.append(("delivery", f"{burst:.0f} TCP retransmits to the receiver"))
    host = []
    for key, limit, label in (("psi_mem", PSI_MEM_HIGH, "memory"), ("psi_cpu", PSI_CPU_HIGH, "CPU"),
                              ("psi_io", PSI_IO_HIGH, "IO")):
        values = [v for _, v in _series(samples, key)]
        if values and max(values) >= limit:
            host.append(f"{label} pressure peaked at {max(values):.1f}%")
    if host:
        causes.append(("host-pressure", "; ".join(host)))
    if not causes:
        causes.append(("receiver-side", "encoder, segments, delivery and host all looked healthy: "
                                       "the stall is likely inside the receiver or its network"))
    return {"verdict": causes[0][0], "causes": [{"kind": k, "evidence": e} for k, e in causes],
            "samples": len(samples)}


def window_before(samples: list[dict], mark_t: float, seconds: float = 12.0) -> list[dict]:
    """Samples in the *seconds* leading up to *mark_t*."""
    return [s for s in samples if isinstance(s.get("t"), (int, float))
            and mark_t - seconds <= s["t"] <= mark_t]
