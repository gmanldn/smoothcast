"""Portable CI must allow the supported 3.10 suite to finish under load."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_portable_job_is_bounded_without_skipping_py310_or_py313():
    source = (ROOT / ".github/workflows/verify.yml").read_text("utf-8")
    job = source.split("  portable-tests:", 1)[1].split("  portable-tests-native:", 1)[0]
    assert "timeout-minutes: 20" in job
    assert "python-version: ['3.10', '3.13']" in job
    assert "python -m pytest -q tests" in job
    # xdist runs the whole suite in parallel; keep both matrix legs and coverage
    # while removing the serial wall-clock bottleneck.
    assert "pytest-xdist>=3,<4" in job
    assert job.count("-n auto") == 2
    assert "SMOOTHCAST_TEST_CONTEXT" in source
    assert "python -m compileall -q src scripts setup tests" in job
    assert "--ignore" not in job and "-k " not in job


def test_full_suite_lanes_install_the_join_qr_and_slate_dependencies():
    """#3606: without segno (a runtime dependency) and Pillow (dev, for the slate) the
    room's /join-qr.png and /join-slate.png honestly answer 503, so the full-suite lanes
    that run tests/test_portal_screens_http.py must install them, as the regression
    lane does through -e '.[dev]'."""
    import re
    project = (ROOT / "pyproject.toml").read_text("utf-8")  # no tomllib on 3.10
    segno, pillow = (re.search(rf'"({name}[^"]*)"', project)[1] for name in ("segno", "pillow"))
    source = (ROOT / ".github/workflows/verify.yml").read_text("utf-8")
    for name, end in (("  portable-tests:", "  portable-tests-native:"),
                      ("  portable-tests-native:", "  media-integration:")):
        job = source.split(name, 1)[1].split(end, 1)[0]
        install = next(line for line in job.splitlines() if "pip install" in line)
        assert f"'{segno}'" in install and f"'{pillow}'" in install, name
