"""Bounded, deterministic AST symbol navigation for agents (#855)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import textwrap

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "smoothcast_agent_context_symbols", ROOT / "scripts" / "agent_context.py"
)
router = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(router)

FILES = {
    "src/cast_queue.py": '''
        import json
        from pathlib import Path

        class CastQueue:
            def move(self, item):
                self._flush(item)
                notify(item)

            class Nested:
                pass

        def move(item):
            return item

        def _flush(item):
            pass

        def notify(item):
            pass
    ''',
    "src/portal.py": '''
        def retry_window():
            reopen(1)
    ''',
    "src/uses_queue.py": '''
        from cast_queue import move

        def wire():
            return move
    ''',
    "setup/install.py": '''
        def install():
            pass
    ''',
    "scripts/tool.py": '''
        def move():
            pass
    ''',
    "src/broken.py": "def (:\n",
    "src/unicode_cafe.py": '''
        def café():
            pass
    ''',
    "src/__pycache__/cached.py": "def cached():\n    pass\n",
    "vendor/skipped.py": "def vendor_only():\n    pass\n",
}


def _tree(tmp_path):
    for relative, text in FILES.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return tmp_path


def _search(tmp_path, query, max_bytes=router.SYMBOL_DEFAULT_BYTES):
    return router.search_symbols(query, router.build_symbol_index(tmp_path), max_bytes)


def test_index_finds_nested_symbols_with_exact_line_ranges(tmp_path):
    index = router.build_symbol_index(_tree(tmp_path))
    by_symbol = {entry["symbol"]: entry for entry in index["entries"]}
    move = by_symbol["move"]
    assert move["path"] == "src/cast_queue.py"
    assert move["start"] == 13 and move["end"] == 14
    nested = by_symbol["CastQueue.Nested"]
    assert (nested["start"], nested["end"]) == (10, 11)
    assert nested["kind"] == "class"
    assert by_symbol["café"]["path"] == "src/unicode_cafe.py"


def test_syntax_errors_caches_vendor_and_hidden_dirs_are_not_indexed(tmp_path):
    index = router.build_symbol_index(_tree(tmp_path))
    assert index["skipped"] == 1  # only src/broken.py
    paths = {entry["path"] for entry in index["entries"]}
    assert "src/broken.py" not in paths
    assert "vendor/skipped.py" not in paths
    assert "src/__pycache__/cached.py" not in paths


def test_ranking_prefers_exact_symbol_then_path_then_import_proximity(tmp_path):
    tree = _tree(tmp_path)
    result = _search(tree, "move")
    order = [entry["symbol"] for _score, entry in result["ranked"]]
    assert order[:3] == ["move", "move", "CastQueue.move"]
    scores = [score for score, _entry in result["ranked"]]
    assert scores == sorted(scores)
    assert result["ranked"][-1][1]["symbol"] == "wire"  # imports move, ranked last
    assert result["ranked"][-1][0] == 4
    assert "src/uses_queue.py" == result["ranked"][-1][1]["path"]
    rendered = router.render_symbols(result)
    assert "calls: _flush, notify" in rendered  # lazy call hints for shown matches


def test_output_is_byte_bounded_and_counts_omitted_matches(tmp_path):
    body = "\n".join(f"def handler_{n}():\n    pass" for n in range(60))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "many.py").write_text(body, encoding="utf-8")
    result = _search(tmp_path, "handler_", max_bytes=400)
    assert result["total"] == 60
    text = router.render_symbols(result)
    assert len(text.encode("utf-8")) <= 400
    assert "omitted " in text and "of 60" in text
    assert "rg -n" in text and "line ranges" in text


def test_output_is_deterministic_across_rebuilds(tmp_path):
    tree = _tree(tmp_path)
    first = router.render_symbols(_search(tree, "move"))
    second = router.render_symbols(_search(tree, "move"))
    assert first == second


def test_edited_file_never_returns_stale_line_numbers(tmp_path):
    tree = _tree(tmp_path)
    before = {e["symbol"]: e["start"] for _s, e in _search(tree, "retry_window")["ranked"]}
    path = tree / "src" / "portal.py"
    path.write_text("\n\n\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    after = {e["symbol"]: e["start"] for _s, e in _search(tree, "retry_window")["ranked"]}
    assert after["retry_window"] == before["retry_window"] + 3


def test_symlinks_escaping_the_root_are_not_indexed(tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("def escape_hatch():\n    pass\n", encoding="utf-8")
    tree = _tree(tmp_path / "tree")
    (tree / "src").mkdir(parents=True, exist_ok=True)
    (tree / "src" / "link.py").symlink_to(outside)
    index = router.build_symbol_index(tree)
    assert "src/link.py" not in {entry["path"] for entry in index["entries"]}
    assert all(e["symbol"] != "escape_hatch" for e in index["entries"])


def test_no_match_and_empty_query_are_explicit(tmp_path):
    result = _search(tmp_path, "zzz_not_here")
    assert result["total"] == 0
    text = router.render_symbols(result)
    assert "0 match(es)" in text and "omitted 0 of 0" in text
    assert router.main(["symbols", "   "]) == 2
    assert router.main(["symbols", "move", "--max-bytes", "10"]) == 2


def test_cli_symbols_bounds_output_and_never_loads_the_handbook(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(router, "ROOT", _tree(tmp_path))
    assert router.main(["symbols", "CastQueue.move", "--max-bytes", "400"]) == 0
    captured = capsys.readouterr()
    assert len(captured.out.encode("utf-8")) <= 400
    assert "src/cast_queue.py" in captured.out
    assert "unindexed" in captured.out  # broken.py is reported, not hidden


def test_broad_query_resolves_calls_only_for_visible_matches(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    source = "\n".join(f"def handler_{n}():\n    work()" for n in range(1000))
    (tmp_path / "src" / "many.py").write_text(source, encoding="utf-8")
    result = _search(tmp_path, "handler_")
    resolved = []

    def calls(entry, root):
        resolved.append(entry["symbol"])
        return ["work"]

    monkeypatch.setattr(router, "_calls_for", calls)
    output = router.render_symbols(result)
    visible = [line for line in output.splitlines() if line.startswith("src/")]
    assert result["total"] == 1000
    assert 0 < len(visible) < 100
    assert len(output.encode("utf-8")) <= 3000
    assert len(resolved) <= len(visible)
    assert all(any(f"def {symbol}(" in line for line in visible) for symbol in resolved)
    assert f"omitted {1000 - len(visible)} of 1000" in output


def test_compact_signature_retains_qualified_name_and_no_duplicate(tmp_path):
    output = router.render_symbols(_search(_tree(tmp_path), "CastQueue.move"))
    line = next(line for line in output.splitlines() if line.startswith("src/"))
    assert "def CastQueue.move(self, item)" in line
    assert "def move(" not in line
    assert "calls: _flush, notify" in line


def test_minimum_budget_preserves_accounting_with_long_unicode_query(tmp_path):
    result = _search(_tree(tmp_path), "界" * 1000, max_bytes=200)
    output = router.render_symbols(result)
    assert len(output.encode("utf-8")) <= 200
    assert "0 match(es)" in output
    assert "omitted 0 of 0" in output
    assert "1 file(s) unindexed" in output
