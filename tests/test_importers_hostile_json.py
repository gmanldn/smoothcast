"""A hostile, deeply nested Jellyfin export is a clean refusal, not an escaping RecursionError (#2094)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import importers  # noqa: E402

DEEP_ARRAY = b"[" * 100000 + b"]" * 100000
DEEP_OBJECT = b'{"Items":' + b'{"a":' * 50000 + b"1" + b"}" * 50000 + b"}"


@pytest.mark.parametrize("payload", [DEEP_ARRAY, DEEP_OBJECT])
def test_parse_jellyfin_refuses_deep_nesting(tmp_path, payload):
    path = tmp_path / "export.json"
    path.write_bytes(payload)
    with pytest.raises(importers.ImportError_):
        importers.parse_jellyfin(path)


@pytest.mark.parametrize("payload", [DEEP_ARRAY, DEEP_OBJECT])
def test_upload_path_refuses_deep_nesting(tmp_path, payload):
    lib = tmp_path / "lib"
    lib.mkdir()
    with pytest.raises(importers.ImportError_):
        importers.run_upload("jellyfin", payload, config_file=tmp_path / "c.json", folders=[lib])
