"""Session fixture over the real-media corpus (``scripts/ci/make_media_corpus.py``, #9201).

Use it with ``from media_corpus import media_corpus``. The files are built once
per pytest session (once per xdist worker) into a temporary directory.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci" / "make_media_corpus.py"
_spec = importlib.util.spec_from_file_location("make_media_corpus", _SCRIPT)
corpus_maker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(corpus_maker)


@pytest.fixture(scope="session")
def media_corpus(tmp_path_factory) -> dict:
    """The manifest, plus ``directory``: where the generated files are."""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("ffmpeg and ffprobe are required to build the media corpus")
    directory = tmp_path_factory.mktemp("media-corpus")
    return {**corpus_maker.generate(directory), "directory": directory}
