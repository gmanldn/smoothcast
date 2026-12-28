"""Portable CI must allow the supported 3.10 suite to finish under load."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_portable_job_is_bounded_without_skipping_py310_or_py313():
    source = (ROOT / ".github/workflows/verify.yml").read_text("utf-8")
    job = source.split("  portable-tests:", 1)[1].split("  portable-tests-native:", 1)[0]
    # Keep the outer deadline above each bounded suite, with time reserved
    # for the watchdog probe, setup and failure-evidence publication (#4857).
    assert "\n    timeout-minutes: 35\n" in job
    assert job.count("\n        timeout-minutes: 28\n") == 2
    assert "\n        timeout-minutes: 2\n" in job
    assert "python scripts/ci/native_watchdog_probe.py" in job
    assert "pytest-timeout>=2.3,<3" in job
    assert job.count("--timeout=180 --timeout-method=thread --max-worker-restart=8") == 2
    assert job.count("--junitxml=verify-results.xml") == 2
    assert "--cov-fail-under=38" in job
    assert "--fail-under=97" in job
    assert "verify-identity.txt" in job
    assert "GITHUB_RUN_ATTEMPT" in job
    assert "overwrite: true" in job
    assert "python-version: ${{ fromJSON(inputs.skip_native_suite && '[\"3.10\"]' || " \
           "needs.scope.outputs.candidate == 'true' && '[\"3.10\"]' || " \
           "'[\"3.10\", \"3.13\"]') }}" in job
    assert "python -m pytest -q tests" in job
    # xdist runs the whole suite in parallel; keep both matrix legs and coverage
    # while removing the serial wall-clock bottleneck.
    assert "pytest-xdist>=3,<4" in job
    assert job.count("-n logical") == 2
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
