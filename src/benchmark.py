"""Playback-quality benchmark (SC-048 #57).

Measures how fast this machine encodes a short synthetic 1080p clip and turns
that into an explicit 720p/1080p/4K recommendation with trade-offs. The
measurement is a bounded local FFmpeg run on a generated test pattern; it never
touches the user's media, a receiver or the system audio.
"""
from __future__ import annotations

import re
import subprocess
import time
import media_tools

_FPS = re.compile(r"fps=\s*([\d.]+)")
SOURCE_RATE = 30


def parse_fps(text: str | None) -> float | None:
    """Return the last positive ``fps=`` value from FFmpeg progress output."""
    matches = _FPS.findall(text or "")
    if not matches:
        return None
    try:
        value = float(matches[-1])
    except ValueError:
        return None
    return value if value > 0 else None


def recommend(encode_fps: float | None, source_fps: float) -> dict:
    """Recommend an output tier from measured encode speed vs source frame rate.

    ``ratio = encode_fps / source_fps``; a ratio at or above 1.0 keeps real time.
    """
    if not encode_fps or encode_fps <= 0 or not source_fps or source_fps <= 0:
        return {
            "tier": "720p", "realtime": False, "headroom": 0.0,
            "reason": "No reliable encode measurement; start conservative.",
            "tradeoff": "Lower CPU and bandwidth, softer detail.",
        }
    ratio = encode_fps / source_fps
    headroom = max(0.0, (ratio - 1.0) * 100.0)
    if ratio >= 2.0:
        return {
            "tier": "4K", "realtime": True, "headroom": headroom,
            "reason": f"Encoder runs {ratio:.2f}x the source frame rate.",
            "tradeoff": "Highest CPU and bandwidth; needs a strong machine and network.",
        }
    if ratio >= 1.0:
        return {
            "tier": "1080p", "realtime": True, "headroom": headroom,
            "reason": f"Encoder keeps up at {ratio:.2f}x real time.",
            "tradeoff": "Balanced CPU, bandwidth and detail.",
        }
    if ratio >= 0.6:
        return {
            "tier": "720p", "realtime": False, "headroom": 0.0,
            "reason": f"Encoder is slower than real time ({ratio:.2f}x).",
            "tradeoff": "Lighter CPU and bandwidth; expect buffering at 1080p.",
        }
    return {
        "tier": "720p", "realtime": False, "headroom": 0.0,
        "reason": f"Encoder is well below real time ({ratio:.2f}x).",
        "tradeoff": "Use 720p and a lower frame rate; buffering is likely otherwise.",
    }


def probe_command(seconds: int = 4, height: int = 1080, encoder: str = "libx264") -> list[str]:
    width = max(2, round(height * 16 / 9 / 2) * 2)
    return [
        media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "info",
        "-f", "lavfi", "-i", f"testsrc=size={width}x{height}:rate={SOURCE_RATE}",
        "-t", str(seconds), "-c:v", encoder, "-preset", "veryfast",
        "-f", "null", "-",
    ]


def run_probe(seconds: int = 4, height: int = 1080, encoder: str = "libx264",
              *, runner=None) -> float | None:
    """Run a bounded synthetic encode and return the measured frames/second.

    FFmpeg's periodic ``fps=`` line is timing-dependent and can be absent for a
    fast encode, so fall back to frames-encoded / wall-clock elapsed.
    """
    run = subprocess.run if runner is None else runner
    start = time.monotonic()
    try:
        result = run(
            probe_command(seconds, height, encoder),
            capture_output=True, text=True, timeout=max(20, seconds * 15),
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    # FFmpeg may report positive progress *before* a later encoder failure.
    # Such a failed command is not evidence that this CPU sustains playback.
    if getattr(result, "returncode", 1) != 0:
        return None
    measured = parse_fps(getattr(result, "stderr", None))
    if measured is not None:
        return measured
    elapsed = time.monotonic() - start
    if elapsed > 0:
        return (SOURCE_RATE * seconds) / elapsed
    return None


def gate_regression(samples, baseline: float, tolerance: float = 0.10,
                    *, higher_is_better: bool = True) -> dict:
    """Compare the median of N runs to a baseline within a noise tolerance (#206).

    Invalid or empty input fails closed: a gate never passes on missing evidence.
    """
    def good(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < float("inf")

    values = sorted(float(v) for v in (samples or ()) if good(v))
    if not values or not good(baseline) or baseline <= 0 or not tolerance >= 0:
        return {"ok": False, "median": None, "baseline": baseline, "limit": None,
                "reason": "No valid samples or baseline; gate fails closed."}
    mid = len(values) // 2
    median = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
    limit = baseline * (1 - tolerance if higher_is_better else 1 + tolerance)
    ok = median >= limit if higher_is_better else median <= limit
    reason = (f"Median {median:.3f} within tolerance of baseline {baseline:.3f}." if ok else
              f"Median {median:.3f} misses limit {limit:.3f} (baseline {baseline:.3f}).")
    return {"ok": ok, "median": median, "baseline": baseline, "limit": limit, "reason": reason}
