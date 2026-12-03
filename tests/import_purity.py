"""Behavioural import-purity probe: which modules does importing ``module`` load? (#699)"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
_PROBE = ("import json, sys; sys.path.insert(0, sys.argv[1]); before = set(sys.modules); "
          "__import__(sys.argv[2]); "
          "print(json.dumps(sorted({m.split('.')[0] for m in set(sys.modules) - before})))")


def modules_loaded_by_import(module: str) -> set[str]:
    """Top-level modules newly loaded by importing ``module`` in a clean interpreter."""
    done = subprocess.run([sys.executable, "-I", "-c", _PROBE, str(SRC), module],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return set(json.loads(done.stdout.strip().splitlines()[-1]))
