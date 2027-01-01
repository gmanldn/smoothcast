"""The platform table is generated from measurements only (#9438)."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import platform_journey
import render_platform_status as status


def cells(table: str) -> dict[str, list[str]]:
    rows = [line.strip("| ").split(" | ") for line in table.splitlines()[2:]]
    return {row[0]: row[1:] for row in rows}


def measured(root: Path, system: str, /, **changes) -> None:
    data = {"system": system, "measured": "2026-12-27", "commit": "a" * 40, "runner": "test",
            "run_url": "https://github.com/gmanldn/smoothcast/actions/runs/1", "encoder": "libx264", "install": {"result": "pass", "detail": ""},
            "journey": {name: {"result": "pass", "detail": ""} for name in status.JOURNEY},
            "budgets": {"web_js_css_gzip_kb": {"limit": 60, "unit": "KB", "value": 318.0}},
            "skips": {"needs Linux": 2}, **changes}
    path = root / status.DATA / f"{system}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_without_a_measurement_every_cell_says_so_and_links_the_issue(tmp_path):
    for row in cells(status.table(tmp_path)).values():
        assert row == [status.UNMEASURED] * 3
    assert "#9438" in status.UNMEASURED


def test_a_failure_an_overrun_and_a_skip_each_link_an_issue(tmp_path):
    journey = {name: {"result": "pass", "detail": ""} for name in status.JOURNEY}
    journey["pause"] = {"result": "fail", "detail": "never paused"}
    journey["seek"] = {"result": "not run", "detail": ""}
    measured(tmp_path, "windows", journey=journey, install={"result": "fail", "detail": "x"})
    table = cells(status.table(tmp_path))
    for label in ("Journey: pause", "Journey: seek", "Install from the packaged artefact",
                  "Web JS + CSS, gzipped", "Acceptance tests skipped"):
        linux, macos, windows = table[label]
        assert linux == macos == status.UNMEASURED
        number = 9432 if label == "Web JS + CSS, gzipped" else 9438
        assert f"issues/{number}" in windows, (label, windows)
    assert table["Journey: stop"][2] == "pass"
    assert table["Idle node CPU"][2] == status.UNMEASURED  # not in the report: never a pass


@pytest.mark.parametrize("changes, reason", [
    ({"run_url": ""}, "names no hosted run"),
    ({"run_url": "https://example.com/actions/runs/1"}, "names no hosted run"),
    ({"commit": "abc123"}, "names no full commit"),
    ({"system": "linux"}, "is a report for 'linux'"),
    ({"install": {"result": "passed"}}, "unknown result for: install"),
])
def test_a_typed_in_result_is_refused(tmp_path, capsys, changes, reason):
    measured(tmp_path, "macos", **changes)
    page = tmp_path / status.PAGE
    page.parent.mkdir(parents=True)
    page.write_text(f"{status.BEGIN}\nold\n{status.END}\n", encoding="utf-8")
    assert status.main([], root=tmp_path) == 1
    assert reason in capsys.readouterr().err
    assert "old" in page.read_text("utf-8")  # nothing was written


def test_the_render_replaces_only_the_marked_table(tmp_path):
    page = tmp_path / status.PAGE
    page.parent.mkdir(parents=True)
    page.write_text(f"before\n{status.BEGIN}\nstale\n{status.END}\nafter\n", encoding="utf-8")
    assert status.main(["--check"], root=tmp_path) == 1
    assert status.main([], root=tmp_path) == 0
    text = page.read_text("utf-8")
    assert text.startswith("before\n") and text.endswith("after\n") and "stale" not in text
    assert status.main(["--check"], root=tmp_path) == 0


def test_the_committed_table_is_current():
    assert status.main(["--check"]) == 0


def test_the_journey_and_the_table_name_the_same_steps():
    assert platform_journey.JOURNEY == status.JOURNEY


def test_the_encoder_is_read_from_the_last_video_command():
    commands = [["ffmpeg", "-c:v", "h264_videotoolbox", "-i", "a"], ["ffmpeg", "-version"]]
    assert platform_journey.encoder_of(commands) == "h264_videotoolbox"
    assert platform_journey.encoder_of([["ffmpeg", "-version"]]) is None


def test_the_hosted_lane_installs_every_module_its_budgets_import():
    """Without Playwright the first-paint budget read "not measured" on every hosted run (#9431)."""
    lanes = (ROOT / ".github/workflows/advisory-lanes.yml").read_text("utf-8")
    lane = lanes.partition("\n  platform-journey:\n")[2]
    installed = next(line for line in lane.splitlines() if "pip install" in line)
    budgets = (ROOT / "scripts/ci/vision_budgets.py").read_text("utf-8")
    for module in ("playwright", "psutil"):
        assert re.search(rf"^\s*(import|from) {module}\b", budgets, re.M), f"{module} is no longer used: drop it here"
        assert module in installed, f"the lane never installs {module}"
