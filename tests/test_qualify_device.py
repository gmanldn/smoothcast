from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "qualify_device.py"
sys.path.insert(0, str(SCRIPT.parent))
import generate_compatibility  # noqa: E402

spec = importlib.util.spec_from_file_location("qualify_device", SCRIPT)
qualify_device = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(qualify_device)


def metadata(**changes):
    values = dict(ident="living-room-cast", model="Chromecast HD",
                  protocol="cast", firmware="1.56", version="2.3.567",
                  os_name="Debian 13", tester="test-user", record_date="2026-11-29",
                  notes="", scenarios={name: "not_tested" for name in qualify_device.SCENARIOS})
    values.update(changes)
    return values


def test_collect_scenarios_fills_unprovided_results_as_not_tested():
    result = qualify_device.collect_scenarios(supplied=["direct_play=passed", "seek=failed"])
    assert result["direct_play"] == "passed"
    assert result["seek"] == "failed"
    assert result["subtitles"] == "not_tested"
    assert tuple(result) == qualify_device.SCENARIOS


@pytest.mark.parametrize("entry", ["unknown=passed", "seek=maybe", "broken", "seek=passed", "seek=passed"])
def test_collect_scenarios_rejects_invalid_or_duplicate_entries(entry):
    entries = ["seek=passed", entry] if entry == "seek=passed" else [entry]
    with pytest.raises(ValueError):
        qualify_device.collect_scenarios(supplied=entries)


def test_interactive_scenario_collection_retries_invalid_and_defaults_to_not_tested():
    answers = iter(["wat", "passed", ""] + ["not_tested"] * (len(qualify_device.SCENARIOS) - 2))
    result = qualify_device.collect_scenarios(input_fn=lambda _: next(answers))
    assert result["direct_play"] == "passed"
    assert result["transcode"] == "not_tested"


def test_make_record_requires_at_least_one_observed_scenario():
    with pytest.raises(ValueError, match="at least one observed"):
        qualify_device.make_record(**metadata())


def test_make_record_rejects_invalid_identity_and_date():
    with pytest.raises(ValueError, match="id"):
        qualify_device.make_record(**metadata(ident="../bad"))
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        qualify_device.make_record(**metadata(record_date="yesterday"))


def test_write_record_is_schema_compatible_and_does_not_overwrite_by_default(tmp_path):
    values = metadata(scenarios={**metadata()["scenarios"], "direct_play": "passed"})
    record = qualify_device.make_record(**values)
    saved = qualify_device.write_record(record, tmp_path)
    assert saved.name == "living-room-cast.yaml"
    assert yaml.safe_load(saved.read_text(encoding="utf-8")) == record
    assert generate_compatibility.load_records(tmp_path) == [record]
    with pytest.raises(FileExistsError):
        qualify_device.write_record(record, tmp_path)
    assert not list(tmp_path.glob("*.tmp"))


def test_failed_write_does_not_leave_a_partial_record(tmp_path, monkeypatch):
    record = qualify_device.make_record(
        **metadata(scenarios={**metadata()["scenarios"], "direct_play": "passed"}))
    monkeypatch.setattr(qualify_device.os, "link", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        qualify_device.write_record(record, tmp_path)
    assert not (tmp_path / "living-room-cast.yaml").exists()
    assert list(tmp_path.iterdir()) == []
