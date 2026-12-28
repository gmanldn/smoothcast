"""The one opt-in gate for the live performance tests (``SMOOTHCAST_PERF=1``)."""
from __future__ import annotations

import os

import pytest

SKIP_UNLESS_PERF = pytest.mark.skipif(
    not os.environ.get("SMOOTHCAST_PERF"), reason="performance gates run with SMOOTHCAST_PERF=1")
