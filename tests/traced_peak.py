"""Peak traced memory of a test function, measured in a fresh interpreter (#9955).

``tracemalloc.stop()`` in an xdist worker is unsafe on CPython (seen on 3.10.22 and 3.13.5): a leftover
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
# It arrives on stdin: too long for a command line on Windows (WinError 206, #10112).
sys.path[:0] = json.load(sys.stdin)
target = getattr(importlib.import_module(sys.argv[1]), sys.argv[2])
args = json.loads(sys.argv[3])
tracemalloc.start()
target(*args)
print(tracemalloc.get_traced_memory()[1])
"""


def peak_bytes(module: str, function: str, *args: str) -> int:
    """Run ``module.function(*args)`` from tests/ traced; its failure fails the caller."""
    done = subprocess.run(
        [sys.executable, "-c", _CHILD, module, function, json.dumps(args)],
        input=json.dumps([str(Path(__file__).resolve().parent), *sys.path]),
        capture_output=True, text=True, errors="replace", timeout=120)
    if done.returncode:
        raise AssertionError(f"{function}{args} exited {done.returncode}:\n{done.stderr}")
    return int(done.stdout.split()[-1])
