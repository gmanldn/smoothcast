"""Complexity ratchet (#516): measure growth; fail only on large unexplained jumps."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import textwrap

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("complexity_report", ROOT / "scripts/ci/complexity_report.py")
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)


def _tree(tmp_path, files):
    (tmp_path / "src").mkdir()
    for name, body in files.items():
        (tmp_path / "src" / name).write_text(textwrap.dedent(body), encoding="utf-8")
    return tmp_path


def test_measure_counts_lines_functions_and_top_level_imports(tmp_path):
    root = _tree(tmp_path, {
        "a.py": "import os\nimport sys\n\ndef big():\n    x = 1\n    y = 2\n    return x + y\n",
        "b.py": "def small():\n    return 1\n\ndef lazy():\n    import json\n    return json\n",
        "broken.py": "def (:\n",
    })
    report = cr.measure(root, with_git=False)
    assert report["src_modules"] == 3
    assert report["modules"]["a.py"] == 7
    assert report["longest_functions"][0] == ("a.py:big", 4)
    assert dict(report["most_top_level_imports"])["a.py"] == 2
    assert dict(report["most_top_level_imports"])["b.py"] == 0  # function-level import is not startup cost
    assert report["modules_added_since_last_tag"] is None


def test_compare_tolerates_small_growth_and_flags_big_jumps():
    base = {"src_lines": 1000, "modules": {"a.py": 400, "tiny.py": 50}}
    cur = lambda total, a, tiny=50, extra=None: {  # noqa: E731
        "src_lines": total, "modules": {"a.py": a, "tiny.py": tiny, **(extra or {})}}
    assert cr.compare(cur(1100, 498), base) == []
    assert any("over baseline" in p for p in cr.compare(cur(1300, 450), base))
    assert any("a.py grew" in p for p in cr.compare(cur(1100, 501), base))
    assert any("a.py grew" in p for p in cr.compare(cur(1100, 600), base))
    assert any("tiny.py grew" in p for p in cr.compare(cur(1100, 498, tiny=260), base))
    # Small-module floor: a feature may grow a small file up to SMALL_MODULE lines unflagged.
    assert cr.compare(cur(1100, 498, tiny=cr.SMALL_MODULE), base) == []
    assert any("grew" in p for p in cr.compare(cur(1100, 498, tiny=cr.SMALL_MODULE + 1), base))
    assert any("new module" in p for p in cr.compare(cur(1100, 498, extra={"huge.py": 1500}), base))


def test_repository_stays_within_the_committed_baseline():
    baseline = json.loads(cr.BASELINE.read_text(encoding="utf-8"))
    problems = cr.compare(cr.measure(ROOT, with_git=False, with_ast=False), baseline)
    assert not problems, "\n".join(problems) + (
        "\nIf justified, run python3 scripts/ci/complexity_report.py --write-baseline "
        "and say why in the commit message.")


def test_ticket_digest_bytes_measured_only_with_explicit_opt_in(tmp_path, monkeypatch):
    root = _tree(tmp_path, {"a.py": "pass\n"})
    (root / "scripts").mkdir()
    (root / "scripts" / "ticket_digest.py").write_text("pass\n", encoding="utf-8")
    called = []

    def fake_run(args, **kwargs):
        called.append((args, kwargs))
        return type("Result", (), {"returncode": 0, "stdout": b"issue #42\n"})()

    monkeypatch.setattr(cr.subprocess, "run", fake_run)
    assert cr.measure(root, with_git=False)["ticket_digest_next_bytes"] is None
    assert called == []  # routine tests never query GitHub
    result = cr.measure(root, with_git=False, with_issue_digest=True)
    assert result["ticket_digest_next_bytes"] == len(b"issue #42\n")
    assert called[0][0][-1] == "--next"
    assert called[0][1]["timeout"] == 30

    monkeypatch.setattr(
        cr.subprocess, "run",
        lambda *args, **kwargs: type("Result", (), {"returncode": 1, "stdout": b""})(),
    )
    assert cr.measure(root, with_git=False, with_issue_digest=True)["ticket_digest_next_bytes"] is None


def test_room_page_asset_fragments_remain_in_served_order():
    from portal_page_css import CSS
    from portal_page_finish_css import CSS as finish_css
    from portal_page_js import JS
    from portal_page_live_css import LIVE_CSS
    from portal_page_update_js import JS as update_js
    import portal_first_run
    import portal_launcher_tab
    import portal_music_folder

    assert CSS.endswith(LIVE_CSS + finish_css)
    assert CSS.count(finish_css) == 1
    assert JS.endswith(update_js + portal_launcher_tab.SCRIPT + portal_music_folder.SCRIPT
                       + portal_first_run.SCRIPT)
    assert JS.count(update_js) == 1
    assert 'id="updateBtn"' not in update_js  # JS binds the existing button, not a new one


def test_final_queue_css_fragment_preserves_order_and_valid_selector_boundaries():
    from portal_page_css import CSS
    from portal_page_finish_css import CSS as finish_css
    from portal_page_queue_finish_css import CSS as queue_css

    assert finish_css.endswith(queue_css)
    assert CSS.count(queue_css) == 1
    markers = (
        '#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned){',
        '#queuePanel #queue .queue-thumbnail{',
        '#queueAddDialog{',
        '#queueAddDialog .queue-add-option{',
        '#queuePanel #clearUploadSelection[hidden]{display:none}',
    )
    positions = [queue_css.index(marker) for marker in markers]
    assert positions == sorted(positions)
    assert all(queue_css[position - 1] == "\n" for position in positions)
    assert r"\n#queue" not in queue_css
    assert '"portal_page_queue_finish_css"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_upload_pipeline_is_present_once_and_in_original_execution_order():
    from portal_page_js import JS

    markers = (
        '$("musicAutogain").addEventListener',
        "// A bounded, in-page diagnostic trail.",
        "function monitorText(id,value){",
        "async function runBrowserRangeSource(",
        "function scQuickKey(",
        "async function restoreUpload(",
        '$("pauseUpload").addEventListener',
        "// Smart Upload is storage-only;",
        "function resetSmartUpload(",
    )
    assert all(JS.count(marker) == 1 for marker in markers)
    positions = [JS.index(marker) for marker in markers]
    assert positions == sorted(positions)
