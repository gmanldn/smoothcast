"""Bounded property tests for request-controlled MediaSource paths (#702)."""
from __future__ import annotations

import string
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

import media_source as ms


FUZZ = settings(max_examples=100, deadline=None, derandomize=True)
UPLOAD_NAMES = st.text(
    alphabet=string.ascii_letters + string.digits + " ._-",
    max_size=40,
)
PATH_PARTS = st.lists(
    st.sampled_from((".", "..", "library", "asset.mp4", "outside.mp4", "missing")),
    min_size=1,
    max_size=5,
)


@FUZZ
@given(name=UPLOAD_NAMES)
def test_arbitrary_upload_names_resolve_only_to_their_root_file(name: str) -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory) / "uploads"
        root.mkdir()
        candidate = root / name
        if name not in ("", ".", ".."):
            candidate.write_bytes(b"media")

        try:
            resolved = ms.upload_source(root, name)
        except ms.SourceError:
            assert name in ("", ".", "..")
            return

        assert name not in ("", ".", "..")
        assert resolved == candidate.resolve()
        assert resolved.parent == root.resolve()
        assert resolved.is_file()


@FUZZ
@given(parts=PATH_PARTS)
def test_arbitrary_existing_path_shapes_never_escape_the_media_root(parts: list[str]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        root = base / "library"
        root.mkdir()
        inside = root / "library" / "asset.mp4"
        inside.parent.mkdir()
        inside.write_bytes(b"inside")
        outside = base / "outside.mp4"
        outside.write_bytes(b"outside")

        # Keep an existing outside target present so generated dot segments
        # exercise containment instead of stopping only at a missing-file case.
        with pytest.raises(ms.SourceError):
            ms.resolve_under(root, root / ".." / outside.name)

        candidate = root.joinpath(*parts)
        try:
            resolved = ms.resolve_under(root, candidate)
        except ms.SourceError:
            return

        assert resolved.is_relative_to(root.resolve())
        assert resolved.is_file()
