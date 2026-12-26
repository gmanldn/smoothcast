"""Peak traced memory of a test function, measured in a fresh interpreter (#9955).

``tracemalloc.stop()`` in an xdist worker is unsafe on CPython 3.10: a leftover
thread that allocates with the GIL released (``os.getcwd()``) can be inside the
allocator hook while the trace state is freed, and the worker segfaults. A child
interpreter has no leftover threads, and nothing else counts towards the peak.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

_CHILD = """
import importlib, json, sys, tracemalloc
# The parent's path: tests may repoint HOME, which hides user site-packages from a child.
sys.path[:0] = json.loads(sys.argv[1])
target = getattr(importlib.import_module(sys.argv[2]), sys.argv[3])
args = json.loads(sys.argv[4])
tracemalloc.start()
target(*args)
print(tracemalloc.get_traced_memory()[1])
"""


def peak_bytes(module: str, function: str, *args: str) -> int:
    """Run ``module.function(*args)`` from tests/ traced; its failure fails the caller."""
    done = subprocess.run(
        [sys.executable, "-c", _CHILD, json.dumps([str(Path(__file__).resolve().parent), *sys.path]),
         module, function, json.dumps(args)], capture_output=True, text=True, errors="replace", timeout=120)
    if done.returncode:
        raise AssertionError(f"{function}{args} exited {done.returncode}:\n{done.stderr}")
    return int(done.stdout.split()[-1])
