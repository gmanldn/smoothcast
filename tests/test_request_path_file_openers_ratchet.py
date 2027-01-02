"""Ratchet (#702): every place a request-handling module opens a filesystem path.
# Snapshot repair: reviewed opener set maintained by the develop commits named in the ship message.

Portal, mesh and link request handlers must never open a path built from request
data. Media is served only from queue/library entries resolved by the host through
``portal_media.open_regular`` (O_NOFOLLOW, regular files only). This lists every
opener call in those modules; adding one must be a deliberate edit here.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPENERS = {"open", "open_regular", "read_bytes", "read_text", "send_file", "fdopen"}
MODULES = ("portal_*.py", "cast_portal*.py", "mesh_files.py", "mesh_service.py",
           "mesh_library.py", "link_*.py")
# (file, opener) -> call count. Reviewed: none receives a client-supplied path.
#  - portal_media: open_regular is the single hardened media opener.
#  - portal_uploads: opens only its own generated partial/meta files under the upload root.
#  - mesh_service: reads the node's own config/identity files.
ALLOWED = {
    ("link_acquisition.py", "open"): 3,      # job-owned files, O_NOFOLLOW locks/streams
    ("link_acquisition.py", "read_bytes"): 1,
    ("link_acquisition.py", "fdopen"): 1,
    ("link_provision.py", "read_text"): 1,
    ("link_provision.py", "read_bytes"): 1,
    ("link_tools.py", "read_text"): 1,   # the pinned list in the release, scripts/link_tools.json
    ("link_tools.py", "read_bytes"): 1,  # our own program, to check its SHA-256; the name is one of three
    ("link_ubuntu_limit.py", "read_text"): 3,  # a /proc/sys setting, /proc/self/status, the host's launcher
    ("link_sandbox_probe.py", "open"): 2,    # host-side sandbox self-test, no request data
    ("link_sandbox_probe.py", "fdopen"): 2,
    ("link_sandbox_probe.py", "read_text"): 3,  # the third is the fixed test beside the launchers
    ("link_sandbox_probe.py", "read_bytes"): 1,
    # One left: the node's own stored identity file. load_settings now reads config.json
    # through config_read.read_config (bounded, BOM-tolerant; #5759), which is not a
    # request-path module, so the second mesh_service read_text is gone, not unreviewed.
    ("mesh_service.py", "read_text"): 1,
    ("portal_local_preview_http.py", "open_regular"): 1,  # freshly owner-resolved queue file
    ("portal_local_rendition.py", "open_regular"): 2,  # worker generation and bounded full digest
    ("portal_media.py", "open_regular"): 3,  # def + serve_direct + serve_transcode
    ("portal_media.py", "open"): 1,          # os.open(O_NOFOLLOW) inside open_regular
    ("portal_media.py", "fdopen"): 1,
    # The .lrc beside the screen's own current item: host-resolved, size-bounded, hardened opener.
    ("portal_screen_lyrics.py", "open_regular"): 2,  # the queue item's own tags, and the text beside it
    # The host's own Plex database (#10591): a fixed name in a random private folder, made O_EXCL.
    ("portal_plex_move.py", "open"): 2,
    ("portal_upload_mp4.py", "open"): 2,  # incremental index scan + tail-index layout probe (#7784) of the upload partial
    # Sampled fingerprint moved here unchanged from portal_uploads (#5543): O_NOFOLLOW,
    # O_BINARY, regular fstat; the path is the upload manager's own stored file.
    ("portal_sign_ins.py", "open"): 1,       # the room's own saved sign-ins, a fixed path, O_NOFOLLOW (#10860)
    ("portal_sign_ins.py", "fdopen"): 1,
    ("portal_upload_identity.py", "fdopen"): 1,
    ("portal_upload_identity.py", "open"): 1,
    # Digest of the rendition cache's own entry or a host-fetched output being adopted;
    # the hardened opener, never a path from request or peer data (peers send digests only).
    ("portal_local_rendition_cache.py", "open_regular"): 1,
    # The segment cache's own slot file: O_NOFOLLOW, name derived from a 64-hex digest
    # (_slot), size and digest re-verified; never a client path. Writes go via store.
    ("portal_local_segments.py", "open"): 1,
    ("portal_local_segments.py", "fdopen"): 1,
    ("portal_uploads.py", "open"): 7,
    ("portal_uploads.py", "read_text"): 1,
}


def _found() -> dict[tuple[str, str], int]:
    out: dict[tuple[str, str], int] = {}
    files = sorted({p for pattern in MODULES for p in (ROOT / "src").glob(pattern)})
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef) and node.name in OPENERS and path.name == "portal_media.py":
                out[(path.name, node.name)] = out.get((path.name, node.name), 0) + 1
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name not in OPENERS:
                continue
            if isinstance(func, ast.Attribute) and name == "open" and not (
                    isinstance(func.value, ast.Name) and func.value.id in {"os", "io", "Path"}):
                continue  # feed.open / Image.open / indexedDB are not filesystem openers
            if path.name == "portal_join.py":
                continue  # QR image from in-memory bytes
            out[(path.name, name)] = out.get((path.name, name), 0) + 1
    return out


def test_request_path_file_openers_are_exactly_the_reviewed_set():
    found = _found()
    assert found == ALLOWED, f"new/removed file opener in a request path module: {found}"


def test_no_request_module_serves_a_path_without_the_hardened_opener():
    for name in ("portal_screens_http.py", "portal_library_http.py", "portal_mesh_http.py",
                 "portal_queue_http.py", "portal_update_http.py"):
        text = (ROOT / "src" / name).read_text(encoding="utf-8")
        assert "open(" not in text.replace(".open(", ""), name
        assert "send_file" not in text and "FileResponse" not in text, name
