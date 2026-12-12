"""#3872: the headless scan gives the Cast side a real budget, not the old 5 s.

A short budget left the empty-passive-scan compatibility fallback no time, so a
loaded network published an empty receiver list.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import castctl  # noqa: E402
import device_discovery_core  # noqa: E402
import headless_discovery  # noqa: E402

MIN_CAST_BUDGET = 15.0


def test_default_headless_scan_gives_cast_a_real_budget(monkeypatch):
    seen = []

    def fake_scan(cast_scan, dlna_scan, runtime):
        cast_scan()
        return [], []

    monkeypatch.setattr(castctl, "scan", lambda timeout=30: seen.append(timeout) or [])
    monkeypatch.setattr(device_discovery_core, "scan_receivers", fake_scan)
    headless_discovery.default_scan_source()()
    assert seen and seen[0] >= MIN_CAST_BUDGET
