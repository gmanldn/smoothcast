"""A hand-edited config.json with a BOM or CRLF reads the same as a plain one (#1235)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cache_policy
import config_read
import process_priority

BOM = b"\xef\xbb\xbf"


def _write(tmp_path, body: bytes):
    path = tmp_path / "config.json"
    path.write_bytes(body)
    return path


@pytest.mark.parametrize("prefix", [b"", BOM])
@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_read_config_returns_the_object_with_or_without_a_bom(tmp_path, prefix, newline):
    body = prefix + b"{" + newline + b'\t"cache_cap_mb": 512' + newline + b"}"
    assert config_read.read_config(_write(tmp_path, body)) == {"cache_cap_mb": 512}


def test_policy_readers_honour_a_bom_prefixed_file(tmp_path):
    path = _write(tmp_path, BOM + json.dumps(
        {"cache_cap_mb": 512, process_priority.SETTING: False}).encode())
    assert cache_policy.configured_cap_mb(path) == 512
    assert process_priority.enabled(path) is False


def test_a_bom_alone_or_with_junk_still_degrades_to_none(tmp_path):
    assert config_read.read_config(_write(tmp_path, BOM)) is None
    assert config_read.read_config(_write(tmp_path, BOM + b"{nope")) is None
