"""What the room is told about the subtitles of the film on a TV: the picker's rows and the Live card's line.

Nothing here reads a file or changes a cast; ``cast_receiver_subtitles`` does both.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from cast_subtitle_beside import file_label
import closed_captions
import streamer
import subtitle_opened_files

SIDECAR = 4096  # picker index of the sidecar file; embedded tracks keep their own index
OFF = 8191      # picker index of "Subtitles off"
GENERATED = 8190  # picker index of speech-recognised captions, offered only on request (#8530)
OPENED = subtitle_opened_files.PICKER_INDEX  # picker index of a file opened from the room page (#8528)
PEER = 5000           # and up: files beside the film on another computer (mesh_subtitles), in the order they came
HIDDEN = 7000         # and up: closed captions inside the picture, by service
KEPT = "kept"         # the film goes on as it is, for now or for good
PICTURE_FILE = "a file of subtitle pictures can be shown in the browser, not on this TV"
NEEDS_COPY = "these can be shown once the whole film is on this computer"
WAITING = "The subtitles can be chosen once the whole film has been copied to this computer."
PEER_MISSING = "Subtitle files on the other computer could not be fetched. The film plays without them."
UNREADABLE = "SmoothCast cannot read this kind of captions"
TAKING_OUT = "Getting the captions out of the film. {} It goes on without them until then."
NOT_TAKEN_OUT = "The captions could not be taken out of this film. It goes on without them."
GENERATED_LABEL = "Generated (may be wrong)"  # the picker keeps 24 characters
FAILED_LABEL = "Off: could not burn in"  # the OFF row after a cast lost its captions


def _wait_words(seconds: float) -> str:
    if not seconds:
        return "This can take several minutes."
    minutes = round(seconds / 60)
    return "This takes less than a minute." if minutes < 1 else f"This takes about {minutes} minute{'s' if minutes > 1 else ''}."


class CastSubtitleViewMixin:
    """For ``CastReceiverSubtitlesMixin``, which keeps these."""

    _subtitle_loaded: dict | None
    _captions_blamed: str
    preview_media: Any

    def takes_subtitles(self, media: str) -> bool:
        """Whether *media* is the film on the receiver, ready for a change."""
        loaded = self._subtitle_loaded
        elsewhere = loaded.get("awaits_copy") if loaded is not None and loaded["media"] == media else None
        if loaded is not None and elsewhere is not None and elsewhere is getattr(self, "_loaded_media", None):
            return True
        return self.preview_media(media) is not None

    def _awaits_copy(self, loaded: dict) -> bool:
        """Whether *loaded* is a film still read from another computer with no complete copy here.

        The copy appears under its name only when it is whole; the LOAD that follows a choice verifies it.
        """
        info = loaded.get("awaits_copy")
        return info is not None and (info is not getattr(self, "_loaded_media", None) or not Path(info.path).is_file())

    def subtitle_view(self, media: str) -> dict | None:
        """Cached picker facts for the loaded film; None when it cannot take subtitles. No I/O."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or not self.takes_subtitles(media):
            return None
        blamed = self._captions_blamed == media and loaded["selected"] == OFF
        rows = [{"index": OFF, "label": FAILED_LABEL if blamed else "Subtitles off"}]
        if loaded["sidecar"] is not None:
            rows.append({"index": SIDECAR, "label": file_label(media, loaded["sidecar"])})
        if loaded.get("opened") is not None:
            rows.append({"index": OPENED, "label": f"Opened: {loaded['opened'][2]}"})
        rows += [{"index": index, "label": file_label(media, path),
                  **({} if path.suffix.lower() in streamer.SUBTITLE_EXTS else {"reason": PICTURE_FILE})}
                 for index, path in loaded.get("files", {}).items()]
        later, peer = self._awaits_copy(loaded), loaded.get("peer")
        rows += [{"index": PEER + number, "label": file.label, "forced": file.forced, **({"reason": NEEDS_COPY} if later else {})}
                 for number, file in enumerate(peer.files if peer is not None else ())]
        rows += [{"index": t.index, "label": t.label, "codec": t.codec, "forced": t.forced,
                  **({"reason": NEEDS_COPY} if later and not t.is_bitmap else {})} for t in loaded["tracks"][:32]]
        hidden = loaded.get("hidden")
        for service in hidden.services if hidden is not None else ():
            rows.append({"index": HIDDEN + service, "label": closed_captions.SERVICES.get(service, "Digital closed captions"),
                         **({} if service else {"reason": UNREADABLE})})
        if loaded.get("generated") is not None:
            rows.append({"index": GENERATED, "label": GENERATED_LABEL})
        missing = peer is not None and peer.missing and not peer.looking
        if len(rows) == 1 and not missing:
            return None
        view = {"rows": rows, "selected": loaded["selected"], "delay_ms": loaded["delay"]}
        if missing:
            view["note"] = PEER_MISSING
        elif later and all(row.get("reason") for row in rows[1:]):
            view["note"] = WAITING
        if len(rows) > 1 and all(row.get("reason") for row in rows[1:]):
            view["changes_live"] = False    # there is nothing to turn on
        if hidden is not None and hidden.wanted:
            view.update(selected=HIDDEN + hidden.wanted, note=TAKING_OUT.format(_wait_words(hidden.wait)))
        elif hidden is not None and hidden.failed:
            view["note"] = NOT_TAKEN_OUT
        return view

    def subtitle_summary(self, media: str) -> dict | None:
        """What the loaded film has, for the Live card. None means unknown, never "none". No I/O."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or not self.takes_subtitles(media):
            return None
        found = [row for row in (self.subtitle_view(media) or {"rows": []})["rows"] if row["index"] != OFF]
        rows = [row for row in found if not row.get("reason")]
        unsupported = loaded["unsupported"] + sum(bool(row.get("reason")) and row["reason"] != NEEDS_COPY for row in found)
        hidden = loaded.get("hidden")
        peer = loaded.get("peer")
        if not rows and ((hidden is not None and hidden.looking) or (peer is not None and (peer.looking or peer.missing))
                         or any(row["reason"] == NEEDS_COPY for row in found)):
            return None
        if not rows:
            return {"state": "none", "count": 0, "unsupported": unsupported}
        # What the picture has now: captions still on their way out of the film are not on yet.
        showing = next((row["label"] for row in rows if row["index"] == loaded["selected"]), "")
        return {"state": "on" if showing else "available", "count": len(rows),
                "unsupported": unsupported, "showing": showing,
                "failed": self._captions_blamed == media and not showing}
