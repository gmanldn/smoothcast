"""Local preview descriptor for the existing authenticated media route (#4420)."""
from __future__ import annotations

import os
from pathlib import Path
import re

import portal_media
import portal_screens


def serve(handler, info, query, *, head, write_headers):
    """Fresh queue resolution by the caller; no path or generation trust from UI."""
    if (set(query) - {"preview", "generation"} or query.get("preview") != ["1"]
            or ("generation" in query and (len(query["generation"]) != 1
                or not re.fullmatch(r"[0-9a-f]{64}", query["generation"][0])))):
        raise portal_media.MediaError(400, "Invalid local preview request")
    path = Path(info["path"])
    mime = portal_screens.direct_mime(path.suffix)
    if not path.is_absolute() or not mime:
        raise portal_media.MediaError(415, "This file needs a compatible local preview format")
    if "generation" not in query:
        if head:
            raise portal_media.MediaError(400, "A local preview generation is required")
        handle, size = portal_media.open_regular(path)
        with handle:
            if size <= 0:
                raise portal_media.MediaError(409, "Media is not ready for local preview")
            generation = portal_media.file_generation(os.fstat(handle.fileno()))
        handler._send(200, {"ok": True, "generation": generation, "mime": mime})
        return
    with portal_media.stream_slot():
        portal_media.serve_direct(handler, path, mime, head=head,
                                  expected_generation=query["generation"][0],
                                  write_headers=write_headers)
