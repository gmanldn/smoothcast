#!/usr/bin/env python3
"""Print the daemon boot/exit/competing-instance summary as JSON (#3765). Offline, read-only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("src", "setup"):
    sys.path.insert(0, str(ROOT / sub))


def main() -> int:
    import boot_telemetry
    print(json.dumps(boot_telemetry.report(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
