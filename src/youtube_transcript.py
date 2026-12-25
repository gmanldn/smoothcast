"""Live transcript of a YouTube cast from YouTube's own caption text (#9753).

Runs only when the host presses Start and the online video lookup setting is on. One
exact-video yt-dlp lookup lists the tracks, then the sandboxed curl reads one
``/api/timedtext`` json3 file. No audio or video is downloaded, nothing is written to
disk, and the signed caption address is neither kept nor logged. YouTube offers no
official interface for this and its terms restrict such access, so it may stop working.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.parse

import error_log
import native_youtube
import settings
import subtitle_asr
import youtube_captions

MAX_BYTES = 2 * 1024 * 1024
MAX_CUES = 20000
MAX_CUE_CHARS = 500
LABELS = {"creator": "YouTube captions (creator)", "auto": "YouTube captions (auto)"}
OFF = "Turn on \"Look up external video duration\" in Settings to fetch YouTube captions."
NONE = "YouTube lists no untranslated captions for this video."
FAILED = "YouTube captions could not be fetched. Press Start to try again."
SETUP = ("YouTube captions need link isolation set up first: Settings → Maintenance → "
         "Set up link isolation, then restart SmoothCast.")
_SUFFIX = re.compile(r"-[A-Za-z0-9_-]{11}\Z")  # yt-dlp's suffix for a named creator track


def _url(entries: object, video: str) -> str | None:
    """The json3 address among one track's formats, if it is exactly YouTube's own."""
    for entry in entries if isinstance(entries, list) else ():
        url = entry.get("url") if isinstance(entry, dict) and entry.get("ext") == "json3" else None
        if not isinstance(url, str) or len(url) > 8192:
            continue
        try:
            parts = urllib.parse.urlsplit(url)
            query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        except ValueError:
            continue
        if (parts.scheme == "https" and parts.netloc == "www.youtube.com"
                and parts.path == "/api/timedtext" and query.get("fmt") == ["json3"]
                and query.get("v") == [video] and "tlang" not in query):  # tlang translates
            return url
    return None


def pick(info: dict, video: str, preferred: object) -> tuple[str, str] | None:
    """(address, "creator" or "auto") of the track ``choose_captions`` would ask for."""
    youtube_captions.remember_captions(video, info)
    track = youtube_captions.choose_captions(video, preferred)
    if track is None:
        return None
    creator, auto = info.get("subtitles"), info.get("automatic_captions")
    creator = creator if isinstance(creator, dict) else {}
    auto = auto if isinstance(auto, dict) else {}
    found = [("creator", creator[key]) for key in creator
             if isinstance(key, str) and (key == track or _SUFFIX.sub("", key) == track)]
    found += [("auto", auto.get(key)) for key in (f"{track}-orig", track)]
    for kind, entries in found:
        url = _url(entries, video)
        if url:
            return url, kind
    return None


def cues(raw: bytes) -> list[subtitle_asr.Cue]:
    """json3 events as cues: none overlaps the next or lasts over the cue limit."""
    if len(raw) > MAX_BYTES:
        raise ValueError("caption data is too large")
    data = json.loads(raw)
    events = data.get("events") if isinstance(data, dict) else None
    rows = []
    for event in events if isinstance(events, list) else ():
        try:
            text = "".join(seg.get("utf8", "") for seg in event["segs"])
            text = " ".join(text.split())[:MAX_CUE_CHARS]
            start = float(event["tStartMs"]) / 1000
            end = start + float(event.get("dDurationMs", 0)) / 1000
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
        # Rolling captions append bare newlines; those carry no text.
        if text and math.isfinite(start) and math.isfinite(end) and start >= 0:
            rows.append((start, end, text))
    rows.sort(key=lambda row: row[0])
    result = []
    for index, (start, end, text) in enumerate(rows[:MAX_CUES]):
        if index + 1 < len(rows):
            end = min(end, rows[index + 1][0])
        end = min(end, start + subtitle_asr.MAX_CUE_SECONDS)
        if end > start:
            result.append(subtitle_asr.Cue(start, end, text))
    return result


class _Sandboxed:
    """The owner's verified yt-dlp and curl, behind the link sandbox launcher."""

    def __init__(self, provider) -> None:
        self.provider = provider

    def lookup(self, video: str, cancelled) -> dict | None:
        import link_acquisition  # first use: not at daemon import (import budget)
        provider, found = self.provider, []
        if cancelled() or not provider._read_only_verified("yt-dlp", provider.tools["youtube"]):
            return None
        link_acquisition._youtube_search_command(
            provider.launcher, str(provider.tools["youtube"]), video, cancelled,
            exact_video=True, record=found.append)
        return found[0] if found else None

    def download(self, url: str, cancelled) -> bytes | None:
        import link_acquisition
        provider = self.provider
        if cancelled() or not provider._read_only_verified("curl", provider.archive_curl):
            return None
        return link_acquisition._archive_fetch(
            provider.launcher, str(provider.archive_curl), url, MAX_BYTES, cancelled,
            time.monotonic() + 10, max_seconds=8, redirects=0)


def _enabled(w) -> bool:
    return settings.ExternalLookupSettings.from_config(w.cfg).video


def start(w, engine, item: str) -> str:
    """Begin fetching off the caller; returns "" or why it cannot."""
    video = native_youtube.video_id(item)
    if not _enabled(w):
        return OFF
    fetcher = getattr(w, "caption_fetcher", None)
    if fetcher is None:
        if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
            return FAILED  # tests must inject a fake fetcher
        provider = w.owner.external.provider()
        if provider is None or not provider.launcher:
            return SETUP
        fetcher = _Sandboxed(provider)
    token = engine.begin_captions(item)
    if token is None:
        return ""  # already fetching this video
    preferred = list(settings.SubtitleSettings.from_config(w.cfg).preferred_languages)

    def cancelled() -> bool:
        return not engine.captions_current(token) or not _enabled(w)

    def work() -> None:
        found, label, error = [], "", FAILED
        try:
            info = fetcher.lookup(video, cancelled)
            if info is not None and info.get("id") == video:
                chosen = pick(info, video, preferred)
                if chosen is None:
                    error = NONE
                else:
                    raw = fetcher.download(chosen[0], cancelled)
                    found = cues(raw) if raw else []
                    if found:
                        label, error = LABELS[chosen[1]], ""
        except Exception as exc:  # noqa: BLE001 - blocked, busy or changed: one honest state
            if not cancelled():  # the type only: an error's text may hold the signed address
                error_log.log(f"YouTube caption fetch failed: {type(exc).__name__}",
                              code="cast.backend_failure")
        finally:
            if _enabled(w):
                engine.finish_captions(token, found, label, error)
            elif engine.captions_current(token):
                engine.stop(discard=True)  # lookup was switched off meanwhile

    try:
        engine._spawn("youtube-transcript", "sc-youtube-transcript", work)
    except RuntimeError:  # closing down: never leave the panel fetching
        engine.finish_captions(token, [], "", FAILED)
        return FAILED
    return ""
