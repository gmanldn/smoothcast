"""Owner-opt-in tests against explicitly configured legal media fixtures.

Ordinary CI never downloads source media. Set SMOOTHCAST_LINK_LIVE_FIXTURES=1
and provide an authorised fixture URL plus its expected payload SHA-256 to run.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

import link_acquisition as acquisition


def _fixture(kind: str) -> tuple[acquisition.Source, str]:
    if os.environ.get("SMOOTHCAST_LINK_LIVE_FIXTURES") != "1":
        pytest.skip("live media fixtures require explicit owner opt-in")
    prefix = f"SMOOTHCAST_LINK_FIXTURE_{kind.upper()}"
    url = os.environ.get(prefix + "_URL", "")
    expected = os.environ.get(prefix + "_SHA256", "")
    if not url or not expected:
        pytest.skip(f"set {prefix}_URL and {prefix}_SHA256 for this fixture")
    if len(expected) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in expected):
        pytest.fail(f"{prefix}_SHA256 must be a full SHA-256 hex digest")
    try:
        source = acquisition.parse_link(url)
    except acquisition.LinkError:
        pytest.fail(f"{prefix}_URL must be a supported {kind} fixture")
    if source.kind != kind:
        pytest.fail(f"{prefix}_URL must resolve to a {kind} fixture")
    return source, expected.lower()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


@pytest.mark.parametrize("kind", ["youtube", "magnet"])
def test_authorised_live_fixture_download_has_expected_content(kind: str, tmp_path: Path):
    source, expected = _fixture(kind)
    provider = acquisition.CommandProvider(kinds={kind})
    if not provider.capabilities().get(kind):
        readiness = provider.readiness()[kind]
        pytest.fail("opted-in fixture is not runnable through the qualified owner "
                    f"sandbox; missing: {', '.join(readiness['missing']) or 'unknown'}")

    stages: list[str] = []
    root = tmp_path / "fixture"
    root.mkdir()
    payload = provider.acquire(
        source, root, stages.append, lambda _done, _total: None, lambda: False,
    )
    assert payload.is_file() and not payload.is_symlink()
    assert payload.resolve().is_relative_to(root.resolve())
    assert _sha256(payload) == expected
    assert "verifying" in stages
