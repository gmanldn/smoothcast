"""Export job plan and lifecycle for a saved project revision (#6855). Pure: no ffmpeg or disk I/O.

``plan`` validates the choices before anything is written and explains why a route is unavailable.
``Jobs`` tracks one bounded job per (room, project, revision, format): duplicate submissions
return the running job, cancel and failure discard the partial output, originals are never a
destination, and a download is only offered to the room that owns the job.
"""
from __future__ import annotations

import re
from typing import Any

from mix_projects import ProjectError

FORMATS = {"mp3": "audio", "flac": "audio", "wav": "audio", "mp4": "video", "mkv": "video"}
SUBTITLES = ("none", "burn_in", "sidecar")
MAX_ACTIVE = 2
_NAME = re.compile(r"[A-Za-z0-9._ -]{1,80}")


def plan(project: dict[str, Any], base_revision: int, source: dict[str, Any] | None, master: str,
         fmt: str, subtitles: str, filename: str, originals: set[str]) -> dict[str, Any]:
    """Everything shown before start, or a typed refusal naming the incompatibility."""
    if project["revision"] != base_revision:
        raise ProjectError("stale_revision", "Save and review the latest revision before exporting")
    if not source or not source.get("available"):
        raise ProjectError("source_unavailable", "The source media is not available to export")
    if fmt not in FORMATS:
        raise ProjectError("format_invalid", "Choose a supported format")
    if master not in ("A", "B"):
        raise ProjectError("master_invalid", "Choose master A or B")
    if subtitles not in SUBTITLES:
        raise ProjectError("subtitles_invalid", "Choose how subtitles are handled")
    if FORMATS[fmt] == "audio" and subtitles == "burn_in":
        raise ProjectError("route_incompatible", "Subtitles can only be burned into a video format")
    if FORMATS[fmt] == "video" and not source.get("has_video"):
        raise ProjectError("route_incompatible", "This source has no video to export as video")
    if not isinstance(filename, str) or not _NAME.fullmatch(filename) or filename in originals \
            or filename.startswith("."):
        raise ProjectError("destination_invalid", "Choose a new file name; originals are never overwritten")
    return {"project": project["id"], "revision": base_revision, "source": source["id"], "master": master,
            "format": fmt, "subtitles": subtitles, "destination": f"{filename}.{fmt}"}


class Jobs:
    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._n = 0

    def _key(self, room: str, p: dict[str, Any]) -> str:
        return f"{room}|{p['project']}|{p['revision']}|{p['format']}|{p['master']}|{p['subtitles']}"

    def submit(self, room: str, host: bool, p: dict[str, Any]) -> dict[str, Any]:
        if not host:
            raise ProjectError("host_only", "Only the host can export")
        key = self._key(room, p)
        for job in self._jobs.values():
            if job["key"] == key and job["state"] in ("running", "done"):
                return {**self.view(room, job["id"]), "duplicate": True}
        if sum(1 for j in self._jobs.values() if j["state"] == "running") >= MAX_ACTIVE:
            raise ProjectError("too_many_jobs", "Wait for a running export to finish")
        self._n += 1
        job = {"id": f"job{self._n}", "room": room, "key": key, "plan": dict(p), "state": "running",
               "progress": 0.0, "partial": True}
        self._jobs[job["id"]] = job
        return self.view(room, job["id"])

    def _own(self, room: str, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if job is None or job["room"] != room:  # a foreign room's job is indistinguishable from none
            raise ProjectError("job_missing", "No such export")
        return job

    def progress(self, room: str, job_id: str, fraction: float) -> None:
        job = self._own(room, job_id)
        if job["state"] == "running" and isinstance(fraction, (int, float)) and 0 <= fraction <= 1:
            job["progress"] = max(job["progress"], float(fraction))  # never goes backwards

    def finish(self, room: str, job_id: str, error: str = "") -> dict[str, Any]:
        job = self._own(room, job_id)
        if job["state"] != "running":
            return self.view(room, job_id)
        job.update(state="failed" if error else "done", partial=bool(error), error=error or None,
                   progress=job["progress"] if error else 1.0)
        return self.view(room, job_id)

    def cancel(self, room: str, host: bool, job_id: str) -> dict[str, Any]:
        job = self._own(room, job_id)
        if not host:
            raise ProjectError("host_only", "Only the host can cancel an export")
        if job["state"] == "running":
            job.update(state="cancelled", partial=False)
        return self.view(room, job_id)

    def download(self, room: str, job_id: str) -> str:
        job = self._own(room, job_id)
        if job["state"] != "done":
            raise ProjectError("not_ready", "This export is not finished")
        return job["plan"]["destination"]

    def view(self, room: str, job_id: str) -> dict[str, Any]:
        j = self._own(room, job_id)
        return {k: j[k] for k in ("id", "state", "progress", "partial", "error") if k in j} | {
            "destination": j["plan"]["destination"]}
