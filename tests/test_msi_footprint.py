"""Portable checks for the MSI system-footprint proof (#533); never touches Windows."""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import msi_footprint as fp  # noqa: E402


def snap(**kw):
    return {name: kw.get(name, []) for name in fp.CATEGORIES}


def test_parse_accepts_bare_strings_and_lists_and_missing_categories():
    text = "noise\n" + json.dumps({"services": "a|b", "run_keys": ["z", "y"]})
    got = fp.parse_snapshot(text)
    assert got["services"] == ["a|b"] and got["run_keys"] == ["y", "z"] and got["firewall_rules"] == []


def test_identical_snapshots_have_no_difference():
    assert fp.diff_snapshots(snap(services=["a"]), snap(services=["a"])) == {}


def test_added_and_removed_entries_are_reported_per_category():
    diff = fp.diff_snapshots(snap(firewall_rules=["x"]), snap(firewall_rules=["y"], scheduled_tasks=["\\t"]))
    assert diff == {"firewall_rules": {"added": ["y"], "removed": ["x"]},
                    "scheduled_tasks": {"added": ["\\t"], "removed": []}}


def test_any_entry_naming_the_product_is_flagged_case_insensitively():
    found = fp.mentions_product(snap(run_keys=["HKCU|SMOOTHCAST|c:\\x"], services=["other"]))
    assert found == ["run_keys: HKCU|SMOOTHCAST|c:\\x"]


def test_snapshot_script_covers_every_category_and_never_modifies():
    for name in fp.CATEGORIES:
        assert name in fp.SNAPSHOT_SCRIPT
    for verb in ("Set-", "New-", "Remove-", "Add-"):
        assert verb not in fp.SNAPSHOT_SCRIPT
