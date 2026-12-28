"""Bounded config.json readers degrade to defaults on hostile files (#1235)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import cache_policy
import config_read
import language_prefs
import process_priority
import storage_folder
import video_policy

DEEP = "[" * 200_000 + "]" * 200_000
DEEP_OBJ = '{"a":' * 200_000 + "1" + "}" * 200_000
HUGE = '{"pad":"' + "x" * (config_read.MAX_CONFIG_BYTES + 10) + '"}'


def _write(tmp_path, text, name="config.json"):
    p = tmp_path / name
    p.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return p


@pytest.mark.parametrize("text", [DEEP, DEEP_OBJ, HUGE, b"\xff\xfe\x00bad", "{nope", "", "1" * 6000])
def test_read_config_returns_none_on_hostile_input(tmp_path, text):
    assert config_read.read_config(_write(tmp_path, text)) is None


def test_read_config_missing_directory_and_valid(tmp_path):
    assert config_read.read_config(tmp_path / "absent.json") is None
    assert config_read.read_config(tmp_path) is None  # a directory is not a config
    assert config_read.read_config(_write(tmp_path, '{"a": 1}')) == {"a": 1}


def test_read_config_cap_is_exact(tmp_path):
    body = b'{"a":"' + b"x" * 10 + b'"}'
    p = _write(tmp_path, body)
    assert config_read.read_config(p, max_bytes=len(body)) == {"a": "x" * 10}
    assert config_read.read_config(p, max_bytes=len(body) - 1) is None


@pytest.mark.parametrize("text", [DEEP, DEEP_OBJ, HUGE, "{nope", "[]"])
def test_every_policy_reader_falls_back_to_defaults(tmp_path, text):
    p = _write(tmp_path, text)
    assert language_prefs.load(None, path=p) == language_prefs.LanguagePrefs()
    assert cache_policy.configured_cap_mb(p) == cache_policy.DEFAULT_CAP_MB
    assert process_priority.enabled(p) is True
    assert video_policy.load_flags(p) == (False, False)
    assert storage_folder.configured(tmp_path, config_file=p) is None


def test_valid_values_still_honoured(tmp_path):
    p = _write(tmp_path, '{"lower_ffmpeg_priority": false, "auto_crop": true, "cache_cap_mb": 123}')
    assert process_priority.enabled(p) is False
    assert video_policy.load_flags(p) == (True, False)
    assert cache_policy.configured_cap_mb(p) == 123
