"""Read the lyric file that sits beside a room screen's current media file."""
from __future__ import annotations

import io
from pathlib import Path
import stat

import portal_media

LYRIC_BYTES = 512 * 1024


def local_lyrics(media: str) -> dict:
    """The exact-basename ``.lrc`` beside *media*, a path the host resolved itself."""
    path = Path(media)
    if not path.is_absolute() or not path.is_file():
        return {"state": "missing"}
    sidecar = path.with_suffix(".lrc")
    try:
        # Checked before opening: opening a named pipe would wait for a writer.
        before = sidecar.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > LYRIC_BYTES:
            return {"state": "unusable"}
        raw, size = portal_media.open_regular(sidecar)
        with io.BufferedReader(raw) as stream:
            data = stream.read(LYRIC_BYTES + 1)
        after = sidecar.lstat()
        if (len(data) != size or size != before.st_size
                or (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)):
            return {"state": "unusable"}
        text = data.decode("utf-8-sig")
    except FileNotFoundError:
        return {"state": "missing"}
    except (OSError, UnicodeError, ValueError, portal_media.MediaError):
        return {"state": "unusable"}
    if not text.strip() or "\x00" in text:
        return {"state": "unusable"}
    return {"state": "candidate", "source": "local-sidecar", "text": text}
