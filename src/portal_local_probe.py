"""Bounded worker-side source evidence for local lossless routing (#5062).

Only call for freshly authorised complete media. Unknown or stale evidence is
not permission to remux. No browser path, track index or digest is trusted.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

import media_probe_facts
import media_probe_runner
import media_tools
import portal_local_rendition as worker
import portal_media
import process_priority

MAX_OUTPUT = 128 * 1024
MAX_SECONDS = 12.0
_ENTRIES = ("format=format_name,duration:stream=index,codec_type,codec_name,"
            "profile,pix_fmt,level,width,height,channels,nb_frames,start_time:"
            "stream_disposition=default,attached_pic")


def command(ffprobe, source):
    return [ffprobe, "-v", "error", "-protocol_whitelist", "file",
            "-format_whitelist", worker.DEMUXERS, "-show_entries", _ENTRIES,
            "-of", "json", "-i", "file:" + str(source)]


def facts(raw):
    """Refuse incomplete stream inventories rather than truncate into a plan."""
    if not isinstance(raw, dict):
        return {}
    streams = raw.get("streams")
    if (not isinstance(streams, list) or not 1 <= len(streams) <= media_probe_facts.MAX_TRACKS
            or any(not isinstance(row, dict) for row in streams)):
        return {}
    indices = [row.get("index") for row in streams]
    if (any(type(index) is not int or not 0 <= index <= 65535 for index in indices)
            or len(set(indices)) != len(indices)):
        return {}
    if any(row.get("codec_type") not in ("video", "audio", "subtitle", "data", "attachment")
           for row in streams):
        return {}
    return media_probe_facts.extract(raw)


def probe(source, generation, *, cancelled=lambda: False, clock=time.monotonic,
          popen=subprocess.Popen, timeout=MAX_SECONDS):
    """Return sanitized facts only for the same verified file generation.

    Unknown, malformed, oversized, cancelled or stale probes return {} so the
    existing transcode fallback remains available. Run off the HTTP/UI thread.
    """
    source = Path(source)
    if not source.is_absolute() or not 0 < timeout <= MAX_SECONDS:
        raise ValueError("invalid local probe arguments")
    proc = None
    try:
        if cancelled() or worker._generation(source) != generation:
            return {}
        ffprobe = media_tools.find_media_tool("ffprobe")
        if ffprobe is None:
            return {}
        deadline = clock() + timeout
        memory = media_tools.probe_memory(str(source))
        with tempfile.TemporaryFile() as out:
            try:
                proc = popen(media_tools.start_limited(media_tools.limited_probe(command(ffprobe, source)), memory), stdin=subprocess.DEVNULL,
                             stdout=out, stderr=subprocess.DEVNULL, close_fds=True,
                             **process_priority.launch_kwargs())
                media_tools.limit_memory(proc, memory)
                process_priority.lower(proc)
                while proc.poll() is None:
                    if (cancelled() or clock() >= deadline
                            or os.fstat(out.fileno()).st_size > MAX_OUTPUT):
                        return {}
                    try:
                        proc.wait(timeout=.1)
                    except subprocess.TimeoutExpired:
                        continue
                if (proc.returncode or cancelled() or clock() >= deadline
                        or os.fstat(out.fileno()).st_size > MAX_OUTPUT):
                    return {}
                out.seek(0)
                raw = out.read(MAX_OUTPUT + 1)
                if len(raw) > MAX_OUTPUT:
                    return {}
                raw = json.loads(raw)
                result = facts(raw)
                media_probe_runner.check_index(raw)
                if (cancelled() or clock() >= deadline
                        or worker._generation(source) != generation):
                    return {}
                return result
            finally:
                if proc is not None:
                    portal_media._reap(proc)
    except (OSError, ValueError, RecursionError, portal_media.MediaError, media_probe_runner.StreamError):
        return {}
