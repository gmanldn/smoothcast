"""Lyrics for the song on a room screen: kept ones first, then the file beside it and its own tags."""
from __future__ import annotations

import io
import math
from pathlib import Path
import stat
import time

import error_log
import fingerprint
import karaoke_document
import karaoke_profiles
import lyric_tags
import portal_media

LYRIC_BYTES = 512 * 1024


def local_lyrics(media: str, suffix: str = ".lrc") -> dict:
    """The exact-basename text file beside *media*, a path the host resolved itself."""
    path = Path(media)
    if not path.is_absolute() or not path.is_file():
        return {"state": "missing"}
    sidecar = path.with_suffix(suffix)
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


IDENTIFY_SECONDS = 4.0  # below the page's request timeout; a big file answers "reading" meanwhile
_RANK = {"word": 0, "line": 1}


def _beside(media: str, suffix: str) -> str:
    found = local_lyrics(media, suffix)
    return found.get("text", "")


def _tags(media: str) -> tuple[list[dict], list[str]]:
    """The file's own timed frame and its lyric texts; unreadable tags are no lyrics."""
    from media_probe_runner import _run_ffprobe_json
    timed: list[dict] = []
    try:
        raw, _size = portal_media.open_regular(Path(media))
        with raw:
            head = raw.read(10)
            size = lyric_tags.id3_size(head)
            if size:
                timed = lyric_tags.timed_frame(head + raw.read(size - len(head)))
        return timed, lyric_tags.texts(_run_ffprobe_json(media, cancel=None))
    except Exception as exc:  # noqa: BLE001 - damaged media has many errors, all meaning "no tag lyrics"
        error_log.log(f"Lyric tags unreadable: {type(exc).__name__}")
        return timed, []


def in_the_house(media: str, recording: str) -> tuple[dict | None, str]:
    """The best timed document beside or inside *media*, and untimed words if there are any."""
    timed, texts = _tags(media)
    found = [karaoke_document.from_lrc(recording, _beside(media, ".lrc"), "local-sidecar"),
             karaoke_document.build(recording, timed, "file-tags"),
             *(karaoke_document.from_lrc(recording, text, "file-tags") for text in texts)]
    documents = sorted((d for d in found if d), key=lambda d: _RANK[d["kind"]])
    words = (karaoke_document.plain_words(text) for text in (_beside(media, ".txt"), *texts))
    return documents[0] if documents else None, next((text for text in words if text), "")


class Songs:
    """Lyrics by exact recording for the room's screens; answers on the request's own thread."""

    def __init__(self, profiles: karaoke_profiles.Profiles | None = None) -> None:
        self.profiles = profiles or karaoke_profiles.Profiles()
        self._keys = fingerprint.KeyCache(hasher=fingerprint.exact_hash, limit=256)

    def recording(self, media: str, wait: float = IDENTIFY_SECONDS) -> str | None:
        """The whole file's SHA-256, or None while it is still being read."""
        end = time.monotonic() + wait
        while (key := self._keys.get(media)) is None and time.monotonic() < end:
            time.sleep(0.05)
        return key

    def given(self, media: str, recording: str) -> tuple[dict | None, str]:
        """What a person supplied for this song, never what was made here."""
        return in_the_house(media, recording)

    def lyrics(self, media: str) -> dict:
        beside = local_lyrics(media)
        recording = self.recording(media)
        if recording is None:
            return {"state": "reading"}
        kept = self.profiles.load(recording)
        document = kept.get("document")
        words = ""
        if document is None:
            document, words = in_the_house(media, recording)
        if document is not None:
            delay = self.profiles.delay(recording, document)
            if isinstance(kept.get("melody"), dict) and kept["melody"].get("by") == karaoke_document.MELODY:
                document = {**document, "reference": kept["melody"]}  # the sung notes, for the pitch lane
            return {"state": "candidate", "source": document["source"], "document": document,
                    "revision": karaoke_profiles.revision(document), "delay": delay,
                    "music": self.profiles.music(recording) is not None,
                    **({"text": beside["text"]} if document["source"] == "local-sidecar" else {})}
        if words:
            return {"state": "untimed", "text": words}
        return {"state": beside["state"] if beside["state"] == "unusable" else "missing"}

    def music(self, media: str) -> Path:
        """The file with this song's music and no voice, made when it was prepared."""
        recording = self.recording(media)
        path = self.profiles.music(recording) if recording else None
        if path is None:
            raise portal_media.MediaError(404, "This song has no version without the voice yet")
        return path

    def move(self, media: str, lines: object, seconds: object) -> bool:
        """Keep the timing a person corrected for exactly these lines of this recording."""
        recording = self.recording(media)
        if recording is None or not isinstance(lines, str):
            return False
        if type(seconds) not in (int, float) or not math.isfinite(seconds):  # type: ignore[arg-type]
            return False
        return self.profiles.set_delay(recording, lines, seconds)
