"""Subtitles drawn on this computer: transparent PNG pictures with their times, for the browser players.

A browser cannot show Blu-ray, DVD or broadcast subtitles, which are pictures already, nor the
places, colours and stored fonts of an .ass file. FFmpeg can do both, so the page asks for the
pictures of the next few seconds and lays them over the film. Drawn text also shows on a device
that has no letters for the language.
"""
from __future__ import annotations

import base64
import bisect
import contextlib
import hashlib
import json
from pathlib import Path
import re
import subprocess
import threading

import font_attachments
import media_probe_runner
import media_tools
import process_identity
import process_priority
import store
import tv_apps_media
import tv_apps_subtitles
from tv_apps_media import Media, Track

WINDOW = 10.0                       # seconds of film in one answer
CODECS = frozenset({"PGSSUB", "DVDSUB", "DVBSUB"})
STYLED = frozenset({"ass", "ssa"})
_RATE = 100                         # an .ass file counts in hundredths of a second
_MOVING_STEP = 0.08                 # pictures of moving words: about twelve a second
_MOST = 100                         # pictures in one window; with more changes than that, some are left out
_FEW = 20                           # up to here they are drawn at full size, beyond it at two thirds
_NICE = 12           # just below the conversion of a film, which must keep pace with somebody watching
_BEFORE = 120.0                     # a broadcast or Blu-ray picture can build on one sent earlier
_NO_END = 8.0                       # for a last picture that nothing ends
_COPY_SECONDS, _TIMES_SECONDS, _DRAW_SECONDS = 900.0, 180.0, 60.0
_MOST_BYTES = 200 * 1024 * 1024
_EDGE = (1920, 1080)
_FRAME = re.compile(rb"pts_time:([0-9.]+)")
_SIZE = re.compile(rb"\x0f\x14..\x00[\x05\x0d].(..)(..)", re.DOTALL)        # a broadcast's own word for its canvas
_MOVES = re.compile(r"\\(?:t\s*\(|move\s*\(|[kK][fot]?\d)")
_FADES = re.compile(r"\\fad\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)")


class CannotDraw(Exception):
    """FFmpeg could not make these pictures."""


class Programs:
    """Runs FFmpeg for subtitles, a step behind whatever converts a film for somebody watching."""

    def __init__(self) -> None:
        self._change = threading.Lock()
        self._running: set[subprocess.Popen] = set()
        self._closed = False
        self._stop = threading.Event()

    def close(self) -> None:
        self._stop.set()
        with self._change:
            self._closed = True
            for proc in self._running:
                proc.kill()

    def run(self, args: list[str], folder: Path, seconds: float) -> tuple[bytes, bytes]:
        """What a program wrote, and said. Stopped when it takes too long or the room closes."""
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=folder,
                                env=process_identity.tagged_environment("encoder"), **process_priority.launch_kwargs())
        process_priority.lower(proc, nice=_NICE)
        with self._change:
            self._running.add(proc)
            if self._closed:
                proc.kill()
        try:
            out, said = proc.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            raise CannotDraw("took too long") from None
        finally:
            if proc.poll() is None:
                proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.communicate(timeout=5)
            with self._change:
                self._running.discard(proc)
        if proc.returncode:
            raise CannotDraw(said.decode("utf-8", "replace")[-300:])
        return out, said

    def probe(self, args: list[str], folder: Path) -> str:
        """What ffprobe says of something taken out of a film, within the limits every probe has (#10331)."""
        try:
            done = media_probe_runner.in_background(
                media_probe_runner._ffprobe_cancellable, [media_tools.resolve_media_tool("ffprobe"), "-v", "error", *args],
                self._stop, timeout=_TIMES_SECONDS, cwd=folder, wait=_DRAW_SECONDS, stop=self._stop)
        except media_probe_runner.StreamError as exc:
            raise CannotDraw(str(exc)) from None
        if done.returncode:
            raise CannotDraw(done.stderr[-300:])
        return done.stdout


class Pictures(Programs):
    """Draws the windows of a track. What it takes out of a film is kept with the film's texts."""

    def __init__(self, texts: tv_apps_subtitles.Texts) -> None:
        super().__init__()
        self._texts = texts

    def window(self, media: Media, track: Track, name: str, text: str | None, number: int) -> dict:
        """Window *number*: its times, the canvas's shape and ``[start, end, PNG in base64]`` rows.

        *name* tells apart what is drawn; *text* is an .ass file, or None for a track of pictures.
        """
        part = "-drawn-" + hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        start = number * WINDOW
        if text is None:
            folder = self._texts._taken_out(media, part, lambda _key, into: self._copy(media, track, into))
            rows = self._shown(folder, start)
        else:
            folder = self._texts._taken_out(media, part, lambda _key, into: _lay_out(media, track, text, into))
            rows = self._drawn(folder, start, media)
        shape = _shape(rows[0][2], media) if rows else 0
        return {"from": start, "to": start + WINDOW, "shape": shape,
                "pictures": [[a, b, base64.b64encode(png).decode("ascii")] for a, b, png in rows]}

    # -- pictures the film has ---------------------------------------------------------
    def _copy(self, media: Media, track: Track, into: Path) -> None:
        """The one track on its own, so that no window has to read the film, and when each picture shows."""
        beside = track.beside is not None
        source = track.beside or media.path
        self.run([media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
                   "-protocol_whitelist", "file", "-copyts", *([] if beside else ["-start_at_zero"]), "-i", f"file:{source}",
                   "-map", f"0:{track.inside}", "-c", "copy", "-fs", str(_MOST_BYTES), "-f", "matroska", "track.mks",
                   # FFmpeg counts a broadcast's zero from the streams it is asked for, so the picture and sound take part.
                   *([] if beside else ["-map", "0:v:0?", "-map", "0:a?", "-c", "copy", "-f", "null", "-"])], into, _COPY_SECONDS)
        found = self.probe(["-show_entries", "subtitle=pts_time,start_display_time,end_display_time,num_rects",
                            "-of", "json", "track.mks"], into)
        size = _SIZE.search((into / "track.mks").read_bytes()) if track.codec == "DVBSUB" else None
        store.replace_bytes(into / "times.json", json.dumps({
            "spans": spans(json.loads(found or "{}").get("frames") or []),
            "before": 0.0 if beside else tv_apps_media.words_first(media, track),
            "canvas": [int.from_bytes(side, "big") + 1 for side in size.groups()] if size else None}).encode(), durable=False)

    def _shown(self, folder: Path, start: float) -> list[tuple[float, float, bytes]]:
        known = json.loads((folder / "times.json").read_bytes())
        before = known.get("before", 0.0)
        start += before
        end = start + WINDOW
        wanted = [(a, b) for a, b in known["spans"] if b > start and a < end]
        if not wanted:
            return []
        first = wanted[0][0]
        canvas = ["-canvas_size", "{}x{}".format(*known["canvas"])] if known["canvas"] else []
        png, said = self.run([
            media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "info", "-nostdin", "-copyts",
            *(["-ss", str(first - _BEFORE)] if first > _BEFORE else []), *canvas, "-i", "track.mks",
            "-filter_complex", f"[0:s:0]select='between(t,{first - 0.02:.3f},{end:.3f})',showinfo=checksum=0[out]",
            "-map", "[out]", *_PNG], folder, _DRAW_SECONDS)
        frames, times = pngs(png), [float(t) for t in _FRAME.findall(said)]
        rows = []
        for a, b in wanted:
            # FFmpeg repeats the old picture a tick before each change, so the last one in time is right.
            at = bisect.bisect_right(times, a + 0.0015) - 1
            if 0 <= at < len(frames):
                rows.append((a, b, frames[at]))
        return [(a - before, b - before, png) for a, b, png in _joined(rows, start, end)]

    # -- text with a look of its own ---------------------------------------------------
    def _drawn(self, folder: Path, start: float, media: Media) -> list[tuple[float, float, bytes]]:
        events = json.loads((folder / "times.json").read_bytes())
        spans_here = scenes(events, start, start + WINDOW)
        if not spans_here:
            return []
        (wide, high), coded = _canvas(media, 1 if len(spans_here) <= _FEW else 2 / 3), _coded(media)
        frames = "+".join(f"eq(n,{round((a - start) * _RATE)})" for a, _b in spans_here)
        fonts = ":fontsdir=fonts-kept" if (folder / "fonts-kept").is_dir() else ""
        ass = f"setpts=PTS+{start:.0f}/TB,ass=drawn.ass{fonts}:original_size={coded[0]}x{coded[1]}"
        # FFmpeg's own "alpha" squares the see-through parts. Drawn on black and on white, the
        # difference is exactly how much of the background shows.
        graph = (f"color=black:s={wide}x{high}:r={_RATE}:d={WINDOW:.0f},format=gbrp,select='{frames}',split[black][other];"
                 f"[black]{ass},split[b1][b2];[other]negate,{ass}[white];"
                 "[white][b1]blend=all_mode=subtract,negate,split[seen][again];"
                 # A table, not "unpremultiply": new FFmpeg skips that one for a picture it has labelled as
                 # divided already, as it labels this one, and see-through parts came out dark (#10800).
                 f"[b2][seen]lut2=c0='{_DIVIDE}':c1='{_DIVIDE}':c2='{_DIVIDE}'[colour];[again]extractplanes=g[cover];"
                 "[colour][cover]alphamerge,format=rgba[out]")
        png, _said = self.run([media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
                                "-filter_complex", graph, "-map", "[out]", *_PNG], folder, _DRAW_SECONDS)
        frames_made = pngs(png)
        if len(frames_made) < len(spans_here):
            raise CannotDraw("pictures are missing")
        return _joined([(a, b, frame) for (a, b), frame in zip(spans_here, frames_made)], start, start + WINDOW)


_DIVIDE = "if(y,min(255,x*255/y),x)"  # the colour itself, from the colour as far as it covers
_PNG = ["-fps_mode", "passthrough", "-c:v", "png", "-compression_level", "3", "-fs", str(_MOST_BYTES), "-f", "image2pipe", "-"]


def _lay_out(media: Media, track: Track, text: str, into: Path) -> None:
    store.replace_bytes(into / "drawn.ass", text.encode("utf-8", "replace"), durable=False)
    store.replace_bytes(into / "times.json", json.dumps(ass_events(text)).encode(), durable=False)
    if media.path is not None and track.beside is None:
        font_attachments.prepare_fonts(media.path, into, "kept")


def spans(frames: list[dict]) -> list[list[float]]:
    """When each picture shows: until the next change, or as long as it says itself."""
    found: list[list[float]] = []
    changes = []
    for frame in frames:
        try:
            at = float(frame["pts_time"])
            changes.append((at + int(frame.get("start_display_time", 0)) / 1000, int(frame.get("end_display_time", 0)) / 1000,
                            int(frame.get("num_rects", 0)) > 0))
        except (KeyError, TypeError, ValueError):
            continue
    changes.sort()
    for n, (at, lasts, something) in enumerate(changes):
        if not something:
            continue
        following = changes[n + 1][0] if n + 1 < len(changes) else at + _NO_END
        end = min(following, at + lasts) if lasts else following
        if end > at:
            found.append([round(at, 3), round(end, 3)])
    return found


def ass_events(text: str) -> list[list]:
    """``[start, end, [[from, to] of each part that moves]]`` for every line that is drawn."""
    names = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
    found: list[list] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("["):
            inside = line.strip().lower() == "[events]"
        elif inside and line.startswith("Format:"):
            names = [name.strip().lower() for name in line[7:].split(",")]
        elif inside and line.startswith("Dialogue:") and len(found) < tv_apps_subtitles.MAX_CUES:
            row = dict(zip(names, line[9:].split(",", len(names) - 1)))
            try:
                start, end = (tv_apps_subtitles._seconds(row[name]) for name in ("start", "end"))
            except (KeyError, ValueError):
                continue
            if end <= start:
                continue
            words, moving = row.get("text", ""), []
            if _MOVES.search(words) or row.get("effect", "").strip().lower().startswith(("banner", "scroll")):
                moving = [[start, end]]
            elif fade := _FADES.search(words):
                comes, goes = int(fade[1]) / 1000, int(fade[2]) / 1000
                moving = [[a, b] for a, b in ((start, min(end, start + comes)), (max(start, end - goes), end)) if b > a]
            found.append([start, end, moving])
    return found


def scenes(events: list[list], start: float, end: float) -> list[tuple[float, float]]:
    """The stretches of ``start``…``end`` that need a picture of their own."""
    near = [event for event in events if event[1] > start and event[0] < end]
    if not near:
        return []
    marks = {start, end}
    moving = [(max(a, start), min(b, end)) for event in near for a, b in event[2] if b > start and a < end]
    step = _MOVING_STEP
    for event in near:
        marks.update(t for t in event[:2] if start < t < end)
    for a, b in _merged(moving):
        marks.update(a + n * step for n in range(int((b - a) / step) + 1))
        marks.add(b)
    times = sorted({round(t * _RATE) / _RATE for t in marks})
    if len(times) > _MOST:
        spaced = [times[0]]
        for t in times[1:-1]:
            if t - spaced[-1] >= (end - start) / _MOST:
                spaced.append(t)
        times = [*spaced, times[-1]]
    return [(a, b) for a, b in zip(times, times[1:]) if any(event[0] < b and event[1] > a for event in near)]


def _merged(parts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    whole: list[tuple[float, float]] = []
    for a, b in sorted(parts):
        if whole and a <= whole[-1][1]:
            whole[-1] = (whole[-1][0], max(b, whole[-1][1]))
        else:
            whole.append((a, b))
    return whole


def pngs(data: bytes) -> list[bytes]:
    """The pictures of one stream of PNG files."""
    found, begin = [], 0
    while (at := data.find(b"IEND\xaeB`\x82", begin)) >= 0:
        found.append(data[begin:at + 8])
        begin = at + 8
    return found


def _joined(rows: list[tuple[float, float, bytes]], start: float, end: float) -> list[tuple[float, float, bytes]]:
    """Only what lies in the window, and one row for a picture that stays."""
    kept: list[tuple[float, float, bytes]] = []
    for a, b, png in rows:
        a, b = max(a, start), min(b, end)
        if kept and kept[-1][2] == png and a - kept[-1][1] < 0.02:
            kept[-1] = (kept[-1][0], b, png)
        elif b > a:
            kept.append((a, b, png))
    return kept


def _coded(media: Media) -> tuple[int, int]:
    video = media.first("Video")
    info = video.info if video else {}
    return (int(info.get("Width") or 0) or _EDGE[0], int(info.get("Height") or 0) or _EDGE[1])


def _film_shape(media: Media) -> float:
    """Width over height as it is seen, which for a DVD is not that of its dots."""
    video = media.first("Video")
    wide, high = _coded(media)
    known = re.fullmatch(r"([\d.]+):([\d.]+)", str((video.info if video else {}).get("AspectRatio") or ""))
    if known and video and video.info.get("IsAnamorphic") and float(known[2]):
        return float(known[1]) / float(known[2])
    return wide / high


def _canvas(media: Media, part: float) -> tuple[int, int]:
    shape = _film_shape(media)
    wide = min(_EDGE[0] * part, _EDGE[1] * part * shape)
    return round(wide / 2) * 2, round(wide / shape / 2) * 2


def _shape(png: bytes, media: Media) -> float:
    """The canvas's width over height. DVD and SD broadcast dots are not square: their canvas is a 4:3 or 16:9 screen."""
    wide, high = int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
    if high <= 576 and wide in (704, 720):
        return round(16 / 9 if _film_shape(media) > 1.5 else 4 / 3, 4)
    return round(wide / high, 4) if high else 0
