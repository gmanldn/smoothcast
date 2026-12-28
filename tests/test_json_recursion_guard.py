"""DRAFT guard: a json.load(s) inside a try that catches ValueError must also catch RecursionError.

Deeply nested JSON (depth > ~5000) raises RecursionError, which is not a ValueError, so a
reader that promises "malformed means a miss" crashes instead. Ratchet: no new offenders (stale ALLOWED entries are fine).
Sites are keyed "file:function" so line drift does not churn the baseline.
"""
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
CATCHES_OK = {"RecursionError", "RuntimeError", "Exception", "BaseException"}  # RecursionError subclasses RuntimeError
JSON_ERRORS = {"ValueError", "JSONDecodeError"}
CAP_HINTS = ("MAX_", "max_bytes", "st_size", ".read(", "[:")
# Baseline ratchet (one-way): known readers still to fix. Never add to it; a fixed or deleted
# site may stay listed, a new unlisted site fails. Sorted, one file:function per line.
ALLOWED = (
    "applied_identity.py:_read",
    "daemon_launch.py:clear_endpoint",
    "daemon_launch.py:read_endpoint",
    "daemon_service.py:consume_stop_request",
    "dialogue_presets.py:import_text",
    "external_metadata_cache.py:_hot_get",
    "external_metadata_cache.py:_upgrade_legacy",
    "ffmpeg_compat.py:_persist",
    "font_attachments.py:list_fonts",
    "hls_cache_migration.py:migrate",
    "house_cli.py:_request",
    "house_health.py:validate",
    "lan_entry_check.py:verify",
    "library_index.py:_probe",
    "library_index.py:scan",
    "library_index_v2.py:probe_tags",
    "library_index_v2.py:technical_facts",
    "link_sandbox_probe.py:qualify",
    "local_api_transport.py:_read_endpoint",
    "low_end_policy.py:_record",
    "media_knowledge.py:observations",
    "media_knowledge.py:title_duration",
    "mesh_service.py:load_identity",
    "portal_uploads.py:_recover_uploads",
    "preflight.py:check_media",
    "still_index.py:meta",
    "streamer.py:load_session",
    "transfer_session.py:_rebuild",
    "version.py:live_revision",
)


def _is_json_call(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("load", "loads") and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "json")


def offenders() -> dict[str, bool]:
    """Map 'file:function' -> capped (heuristic: a size bound is visible in the function)."""
    found: dict[str, bool] = {}
    for path in sorted(SRC.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try) or not any(
                    _is_json_call(c) for b in node.body for c in ast.walk(b)):
                continue
            names = set()
            for h in node.handlers:
                if h.type is None:
                    names.add("Exception")
                else:
                    names |= {n.id for n in ast.walk(h.type) if isinstance(n, ast.Name)}
                    names |= {n.attr for n in ast.walk(h.type) if isinstance(n, ast.Attribute)}
            if not names & JSON_ERRORS or names & CATCHES_OK:
                continue
            fn = node
            while fn in parents and not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn = parents[fn]
            name = getattr(fn, "name", "<module>")
            seg = ast.get_source_segment(text, fn) or ""
            found[f"{path.name}:{name}"] = any(h in seg for h in CAP_HINTS)
    return found


def test_json_readers_that_catch_valueerror_also_catch_recursionerror():
    bad = sorted(k for k in offenders() if k not in ALLOWED)
    assert not bad, "catch RecursionError with ValueError around json.load(s): " + ", ".join(bad)


def test_deeply_nested_saved_eq_falls_back_and_valid_lists_survive():
    """Behavioural #7040: real nested JSON must not break session recovery."""
    import sys
    from types import SimpleNamespace
    sys.path.insert(0, str(SRC))
    import streamer
    nested = "[" * 200_000 + "]" * 200_000
    assert streamer._saved_eq_bands(SimpleNamespace(eq_bands=nested)) is None
    assert streamer._saved_eq_bands(SimpleNamespace(eq_bands="not json")) is None
    assert streamer._saved_eq_bands(SimpleNamespace(eq_bands='{"a": 1}')) is None
    assert streamer._saved_eq_bands(SimpleNamespace(eq_bands="[1, 2]")) == [1, 2]
    state = SimpleNamespace(eq_bands=nested)
    assert streamer.state_master_strip(state) is not None  # recovery still builds a strip


def test_confirmed_matches_nested_cache_is_a_miss(tmp_path):
    """A sub-limit but over-nested cache cannot break room lookup."""
    import sys
    sys.path.insert(0, str(SRC))
    from portal_external_memory import ConfirmedMatches, MAX_BYTES

    path = tmp_path / "matches.json"
    depth = 10_000
    payload = "[" * depth + "]" * depth
    assert len(payload) < MAX_BYTES
    path.write_text(payload, encoding="utf-8")
    matches = ConfirmedMatches(path)
    assert matches.find("Arrival (2016)") is None
    assert matches.find("Arrival (2016)") is None
