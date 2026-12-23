"""Core purity ratchet (ARCH-02, #690): pure-domain modules stay free of GTK, subprocess and sockets.

``CORE`` lists modules that are pure today. Add a module when you make it pure;
removing one needs a reason in the commit. Only import-time imports count.
"""
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
BANNED = {"gi", "subprocess", "socket", "socketserver", "http", "urllib", "asyncio", "ssl"}
CORE = [
    "action_state", "api_spec", "audio_delay", "core_liveness", "hw_encoder_state", "paths",
    "picture_adjustments", "parametric_eq",
    "external_identity", "playback_state", "room_layout", "sqlite_busy", "store", "settings", "stream_health", "subtitle_style",
    "ui_tokens", "shutdown_plan", "errors", "settings_catalog",
    "capability_plan", "cast_recovery", "dialogue_compressor", "ffmpeg_version", "mesh_ports",
    "progress_model", "room_events",
    # Mesh core: import-time GTK/subprocess/socket-free (VISION principle 6, #352). Modules
    # that reach a transport/UI import (mesh_udp, mesh_visibility, mesh_transport, mesh_http,
    # mesh_file_wire, mesh_discovery, mesh_files, mesh_library, mesh_ui, mesh_*_ui, ...) stay out.
    "mesh_acquisition_activity", "mesh_acquisition_assignment", "mesh_acquisition_rpc",
    "mesh_acquisition_store", "mesh_authority", "mesh_beacon", "mesh_cache", "mesh_clients",
    "mesh_diagram", "node_profile", "mesh_heartbeat", "mesh_membership", "mesh_model", "mesh_policy",
    "mesh_roles", "mesh_rpc", "mesh_rpc_timing", "mesh_state", "mesh_sync", "mesh_vote_protocol",
    "lan_address", "peer_protocol", "task_runtime", "ui_dispatcher",
    "update_admission",  # stdlib-only import-time process-local admission barrier
]


def _imports_from_tree(tree: ast.Module) -> set[str]:
    found: set[str] = set()

    def visit(body):
        for node in body:
            if isinstance(node, ast.Import):
                found.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
            elif isinstance(node, (ast.If, ast.Try)):
                visit(node.body)
                visit(node.orelse)
                for handler in getattr(node, "handlers", []):
                    visit(handler.body)
    visit(tree.body)
    return found


def _imports(path: Path) -> set[str]:
    return _imports_from_tree(ast.parse(path.read_text(encoding="utf-8")))


def test_core_modules_import_no_gtk_process_or_network():
    bad = {}
    for name in CORE:
        hit = _imports(SRC / f"{name}.py") & BANNED
        if hit:
            bad[name] = sorted(hit)
    assert not bad, f"core module(s) must stay pure: {bad}"
