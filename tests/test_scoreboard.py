"""The outcome scoreboard renders from committed sources only (#9221)."""
from __future__ import annotations

from datetime import date
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "render_scoreboard", ROOT / "scripts" / "ci" / "render_scoreboard.py")
board = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(board)


def put(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_a_checkout_without_sources_says_not_measured_in_every_row(tmp_path):
    table = board.rows(tmp_path)
    assert len(table) == 8
    assert all(value == measured == "not measured" for _, value, measured, _ in table)


def test_every_row_from_fixture_inputs(tmp_path):
    put(tmp_path, "data/devices/a.yaml", "id: a\ndate: '2026-12-01'\n")
    put(tmp_path, "data/devices/b.yaml", "id: b\ndate: '2026-12-03'\n")
    for name, value in (("renderers", "2 of 2"), ("corpus", "11/13"),
                        ("clean_install", "linux 5/5")):
        put(tmp_path, f"data/scoreboard/{name}.json",
            json.dumps({"measured": "2026-12-20", "value": value}))
    put(tmp_path, board.FIRST_SEGMENT, json.dumps(
        {"date": "2026-12-21", "runner": "github-ubuntu-24.04", "medians_s": {"a": 1.5, "b": 1.8, "c": 4.04}}))
    put(tmp_path, board.QUEUE_EDIT, json.dumps(
        {"date": "2026-12-19", "runner": "local", "writers": {"1": {"p95_ms": 14.6}, "8": {"p95_ms": 24}}}))
    put(tmp_path, "data/mesh_basics.yml", 'measured: "2026-12-22"\npromises:\n'
        "  - {id: a, status: proven}\n  - {id: b, status: partial}\n  - {id: c, status: unproven}\n")
    board.refresh(tmp_path, ["2026-12-14T09:00:00Z", "2026-11-30T00:00:00Z"], date(2026, 12, 24))
    assert [row[1:3] for row in board.rows(tmp_path)] == [
        ("2", "2026-12-03"), ("2 of 2", "2026-12-20"), ("11/13", "2026-12-20"),
        ("1.8, slowest of 3 cases 4.0 (hosted runner)", "2026-12-21"),
        ("15 ms with 1 person and 24 ms with 8 people (one local computer; hosted figure owed)", "2026-12-19"),
        ("linux 5/5", "2026-12-20"), ("2, oldest 24 days", "2026-12-24"),
        ("1 of 3", "2026-12-22")]


def test_check_fails_only_when_a_source_changed_without_a_render(tmp_path):
    (tmp_path / "docs").mkdir()
    assert board.main(["--check"], root=tmp_path) == 1
    assert board.main([], root=tmp_path) == 0
    assert board.main(["--check"], root=tmp_path) == 0
    put(tmp_path, "data/scoreboard/corpus.json", '{"measured": "2026-12-20", "value": "1/13"}')
    assert board.main(["--check"], root=tmp_path) == 1


def test_the_committed_page_is_current():
    assert board.main(["--check"]) == 0
