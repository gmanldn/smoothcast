"""What one play turns a film into, and the FFmpeg command for it.

A ``Plan`` holds everything a stream address says, so a segment address still works after this
computer forgot the play. Copying is always preferred; what must be made is made in software.
"""
from __future__ import annotations

import bisect
import contextlib
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import hdr_tonemap
import media_tools
import tv_apps_decide as decide
import tv_apps_media
from tv_apps_media import Media, Track

COPY_SECONDS, ENCODE_SECONDS = 6.0, 3.0         # the reference server's segment lengths
LONGEST_COPY = 60.0                             # keyframes further apart than this make seeking slow
MOST_BYTES = 256 * 1024 * 1024                  # of one copied segment, which is put together in memory
LATE_START = 3.0                                # longest first picture held still to wait for a keyframe
EARLY = 0.004                                   # containers round a frame's time by less than this
MAX_SEGMENTS = 40_000
MOST_ENCODED = 6_000                            # their times all go on FFmpeg's command line; five hours of film
RATE = 48000
FRAME = {"aac": 1024, "mp3": 1152, "ac3": 1536, "opus": 960}       # samples per coded frame
CODERS = {"aac": "aac", "mp3": "libmp3lame", "ac3": "ac3", "opus": "libopus", "flac": "flac"}
LOSSLESS = frozenset({"flac"})
MUXERS = {"mkv": "matroska", "webm": "matroska", "ts": "mpegts", "mp3": "mp3", "aac": "adts", "flac": "flac",
          "ogg": "ogg", "opus": "ogg", "oga": "ogg"}            # anything else is made as MP4
PATIENCE = {False: 25.0, True: 5.0}             # how far sound may trail a copied, an encoded picture
MAX_WIDTH, MAX_HEIGHT = 1920, 1080              # what a home computer can encode while it plays
NO_INDEX, NO_INDEX_PREROLL = frozenset({"ts", "mpeg", "mpg", "vob", "flv", "asf", "wmv"}), 12.0
PREROLL, PICTURE_PREROLL = 1.0, 8.0             # a drawn subtitle can have begun this long before a seek


@dataclass(frozen=True)
class Plan:
    container: str                              # of the segments, "mp4" or "ts"; "file" when there are none
    audio: int | None                           # stream indexes as the app counts them
    burn: int | None
    video_codec: str                            # "" keeps the original
    audio_codec: str
    width: int = 0                              # of an encoded picture
    height: int = 0
    fps: float = 0.0                            # 0 keeps the film's own timing
    video_bitrate: int = 0
    audio_bitrate: int = 0
    channels: int = 2
    seconds: float = COPY_SECONDS


def make_plan(media: Media, ask: Callable[[str], str], *, keyframes: Callable[[Media], list[float] | None],
              unbroken: bool = False) -> Plan:
    """``ask(name)`` reads one value of the stream address, "" when absent. ``unbroken``: not in segments."""
    video = media.first("Video")
    container = "file" if unbroken else "ts" if ask("SegmentContainer").lower() in ("", "ts", "m2ts") else "mp4"
    audio = media.track(_whole(ask("AudioStreamIndex"), -9), "Audio") \
        or media.track(media.source.get("DefaultAudioStreamIndex"), "Audio")
    burn = media.track(_whole(ask("SubtitleStreamIndex"), -1), "Subtitle") \
        if ask("SubtitleMethod").lower() in ("encode", "") and video else None
    if burn and burn.beside and not burn.beside.is_file():
        burn = None                             # taken away while the film plays: go on without it
    keep_audio, sound = _sound(audio, ask, container)
    if unbroken and _rewinds(burn):
        keep_audio = False                      # copied sound cannot be cut where the picture starts
    channels = _channels(audio, ask)
    audio_bitrate = min(_whole(ask("AudioBitrate"), 0) or 640_000, 96_000 * channels if channels != 6 else 448_000)
    plan = Plan(container, audio.index if audio else None, burn.index if burn else None, "", "" if keep_audio else sound,
                audio_bitrate=audio_bitrate, channels=channels)
    if video is None:
        return plan
    if burn is None and _keeps(video, ask, container):
        if unbroken:
            return plan
        found = keyframes(media)
        cuts = copy_cuts(found, media.duration) if found else None
        if cuts and _longest(cuts, media.duration) * (media.source.get("Bitrate") or 0) / 8 <= MOST_BYTES:
            return plan
    return _encoded(plan, video, ask, max(ENCODE_SECONDS, media.duration / MOST_ENCODED))


def _whole(value: str, default: int) -> int:
    try:
        return int(float(value))
    except (ValueError, OverflowError):
        return default


def _names(text: str) -> list[str]:
    return [decide.codec(part) for part in text.split(",") if part.strip()]


def _channels(audio: Track | None, ask: Callable[[str], str]) -> int:
    limits = [n for n in (_whole(ask(name), 0) for name in ("TranscodingMaxAudioChannels", "MaxAudioChannels", "AudioChannels")) if n > 0]
    most = min([*limits, 6])
    have = audio.info.get("Channels") or 2 if audio else 2
    return have if have <= most and have in (1, 2, 6) else 6 if most >= 6 and have > 6 else min(2, most)


def _sound(audio: Track | None, ask: Callable[[str], str], container: str) -> tuple[bool, str]:
    wanted = _names(ask("AudioCodec"))
    # Segments need sound cut on a known grid; an unbroken file may hold anything FFmpeg makes.
    fits = {name for name in (decide.HLS_AUDIO[container] if container in decide.HLS_AUDIO else CODERS)
            if name in (FRAME if container in decide.HLS_AUDIO else CODERS)}
    makes = next((name for name in wanted if name in fits), "aac")
    if audio is None:
        return True, makes
    limits = [n for n in (_whole(ask("TranscodingMaxAudioChannels"), 0), _whole(ask("MaxAudioChannels"), 0)) if n > 0]
    keep = (ask("AllowAudioStreamCopy").lower() != "false" and (container not in decide.HLS_AUDIO or audio.codec in decide.HLS_AUDIO[container])
            and (not wanted or audio.codec in wanted) and all(audio.info.get("Channels", 2) <= n for n in limits))
    return keep, makes


def _keeps(video: Track, ask: Callable[[str], str], container: str) -> bool:
    """May the picture stay as it is? The app's own words decide; ``AllowVideoStreamCopy`` carries ours."""
    wanted, info = _names(ask("VideoCodec")), video.info
    limits = (("MaxWidth", "Width"), ("MaxHeight", "Height"), ("Width", "Width"), ("Height", "Height"),
              ("VideoBitrate", "BitRate"), (f"{video.codec}-level", "Level"), (f"{video.codec}-videobitdepth", "BitDepth"))
    if any(0 < _whole(ask(name), 0) < (info.get(have) or 0) for name, have in limits):
        return False
    ranges = [r.strip().upper() for r in ask(f"{video.codec}-rangetype").split(",") if r.strip()]
    return (ask("AllowVideoStreamCopy").lower() != "false" and (container not in decide.HLS_VIDEO or video.codec in decide.HLS_VIDEO[container])
            and (not wanted or video.codec in wanted) and (not ranges or str(info.get("VideoRangeType")).upper() in ranges))


def _encoded(plan: Plan, video: Track, ask: Callable[[str], str], seconds: float) -> Plan:
    info = video.info
    width, height = info.get("Width") or 1280, info.get("Height") or 720
    if info.get("IsAnamorphic"):
        across, _, down = str(info.get("AspectRatio") or "").partition(":")
        width = round(height * float(across) / float(down)) if down and float(down) else width
    room = _whole(ask("VideoBitrate"), 0) or decide.PLENTY
    level = _whole(ask("h264-level"), 0) or 51
    most_wide, most_high = (MAX_WIDTH, MAX_HEIGHT) if room >= 3_000_000 and level > 32 else \
        (1280, 720) if room >= 1_500_000 and level > 30 else (854, 480) if room >= 700_000 else (640, 360)
    limits = [(most_wide, width), (most_high, height)]
    limits += [(_whole(ask(n), 0) or have, have) for n, have in
               (("MaxWidth", width), ("MaxHeight", height), ("Width", width), ("Height", height))]
    scale = min([1.0] + [limit / have for limit, have in limits if limit > 0])
    width, height = (max(2, round(side * scale / 2) * 2) for side in (width, height))
    own, most = float(info.get("ReferenceFrameRate") or 25), _whole(ask("MaxFramerate"), 0)
    fps = own / math.ceil(own / most - 0.01) if 0 < most < own - 0.5 else 0.0
    fps = own / math.ceil(own / 60 - 0.01) if (fps or own) > 60.5 else fps
    normal = width * height * (6 if (fps or own) <= 31 else 9)
    return Plan(**{**vars(plan), "video_codec": "h264", "width": width, "height": height, "fps": round(fps, 6),
                   "video_bitrate": max(200_000, min(room, max(1_000_000, normal))), "seconds": seconds})


def copy_cuts(found: list[float], duration: float) -> list[float] | None:
    """Keyframes at least a segment apart; None when they are too rare or too late to cut at."""
    if not found or found[0] > LATE_START or duration <= 0:
        return None
    cuts = [0.0]
    for when in found[1:]:
        if when - cuts[-1] >= COPY_SECONDS - 0.5 and duration - when > 1.0:
            cuts.append(when)
    return cuts if _longest(cuts, duration) <= LONGEST_COPY and len(cuts) <= MAX_SEGMENTS else None


def _longest(cuts: list[float], duration: float) -> float:
    return max(b - a for a, b in zip(cuts, [*cuts[1:], duration]))


def timeline(media: Media, plan: Plan, keyframes: Callable[[Media], list[float] | None]) -> tuple[list[float], list[float]]:
    """(segment starts and the film's end, the thresholds frames are sorted by)."""
    video, duration = media.first("Video"), media.duration
    if video and not plan.video_codec:
        cuts = copy_cuts(keyframes(media) or [], duration) or [0.0]
        return [*cuts, duration], [when - EARLY for when in cuts] + [duration]
    count = min(MAX_SEGMENTS, max(1, math.ceil((duration - 1.0) / plan.seconds)))
    marks = [n * plan.seconds for n in range(count)]
    starts, fps = marks, plan.fps or _steady(video)
    if video and fps:                           # the first picture at or after each mark
        first = 0.0 if plan.fps else max(0.0, _began(media, video))
        starts = [0.0, *(first + math.ceil((when - EARLY - first) * fps) / fps for when in marks[1:])]
    return [*starts, duration], [when - EARLY for when in marks] + [duration]


def _steady(video: Track | None) -> float:
    if video is None:
        return 0.0
    average, real = video.info.get("AverageFrameRate") or 0.0, video.info.get("RealFrameRate") or 0.0
    if not average or abs(average - real) > average / 1000:
        return 0.0
    # The stated rate is measured over the file, and hours of film show its rounding.
    return next((exact for exact in (round(real), round(real * 1.001) / 1.001) if abs(exact - real) < 0.0005), real)


def _began(media: Media, video: Track) -> float:
    """When the first picture is shown; sound often starts a few milliseconds before it."""
    rows = media.facts.get("streams") or ()
    raw = next((row.get("start_time") for row in rows if row.get("index") == video.inside), None)
    return _seconds(raw) - max(0.0, _seconds(media.facts.get("start_time")))


def lead(media: Media) -> float:
    """How far sound starts before the picture's zero; FFmpeg counts from there, the film does not."""
    start = _seconds(media.facts.get("start_time"))
    return -start if start < 0 else 0.0


def delay(media: Media) -> float:
    """More than any picture waits between being decoded and being shown: six frames."""
    video = media.first("Video")
    fps = float(video.info.get("ReferenceFrameRate") or 25) if video else 0.0
    return round(min(1.0, 6 / fps), 3) if fps else 0.0


def _seconds(value: object) -> float:
    try:
        return float(str(value))
    except ValueError:
        return 0.0


def level(width: int, height: int, fps: float) -> int:
    """The H.264 level an encoded picture is labelled with."""
    blocks = math.ceil(width / 16) * math.ceil(height / 16)
    table = ((1620, 40_500, 30), (3600, 108_000, 31), (5120, 216_000, 32), (8192, 245_760, 40), (8704, 522_240, 42))
    return next((n for size, rate, n in table if blocks <= size and blocks * fps <= rate * 1.01), 51)


def command(media: Media, plan: Plan, cuts: list[float], first: int, threads: int, subtitle_file: str = "", *,
            every_frame: list[str] | None = None, keyframes: list[float] | None = None) -> list[str]:
    """FFmpeg from segment *first* to its pipe, every time counted from the film's beginning.

    ``every_frame`` is this FFmpeg's way of saying: neither repeat nor drop pictures.
    """
    start = max(0.0, cuts[first])
    video, audio = media.first("Video"), media.track(plan.audio, "Audio")
    burn = media.track(plan.burn, "Subtitle")
    ahead = lead(media)
    # One stored picture subtitle can stay up for a while, so look for its start before the seek.
    seek = start - (PICTURE_PREROLL if _rewinds(burn) else PREROLL)
    if plan.video_codec and str(media.source.get("Container")) in NO_INDEX:
        # FFmpeg lands anywhere in these and shows nothing before the next keyframe: aim before the last one.
        at = bisect.bisect_right(keyframes or [], start)
        seek = min(seek, keyframes[at - 1] - PREROLL if keyframes and at else start - NO_INDEX_PREROLL)
    seek = max(0.0, seek)
    args = _open(media, seek, threads, burn)
    if video:
        args += _picture(plan, video, burn, cuts[first:-1], ahead, threads, subtitle_file, every_frame or [])
    if audio:
        args += ["-map", f"0:{audio.inside}"]
        if plan.audio_codec:
            size = FRAME[plan.audio_codec]
            # Coded frames always sit on the same grid, so sound made by two runs joins sample to sample.
            # FFmpeg counts first_pts at the rate coming in, hence the plain change of rate before it.
            first = math.ceil(max(0.0, start - PREROLL / 2) * RATE / size) * size
            args += ["-c:a", CODERS[plan.audio_codec], *_quality(plan), "-af",
                     f"asetpts=PTS-{ahead:.6f}/TB,aresample={RATE},aresample={RATE}:async=1:first_pts={first}"]
        else:
            # Named outright: FFmpeg only adds it by itself when the first packet is not damaged.
            args += ["-c:a", "copy", *(["-bsf:a", "aac_adtstoasc"] if audio.codec == "aac" else [])]
    return args + ["-max_muxing_queue_size", "4096", "-max_interleave_delta",
                   str(round(PATIENCE[bool(plan.video_codec)] * 800_000)), "-avoid_negative_ts", "disabled",
                   "-strict", "-2", "-f", "mp4", "-movflags", "empty_moov+default_base_moof+frag_discont+delay_moov",
                   "-use_editlist", "0", "-frag_duration", "400000", "pipe:1"]


def _rewinds(burn: Track | None) -> bool:
    """A picture subtitle inside the film that began earlier is only seen when it is read again."""
    return burn is not None and not burn.text and burn.beside is None


def _pictures(path: Path) -> list[str]:
    """FFmpeg's words for opening a file of picture subtitles, its times counted as the film's are."""
    late: list[str] = []
    if path.suffix.lower() == ".idx":
        late = ["-sub_name", str(tv_apps_media.vobsub_pictures(path) or path.with_suffix(".sub"))]
    else:                                       # -start_at_zero counts it from its first picture: put that back
        with contextlib.suppress(OSError), open(path, "rb") as film:
            late = ["-itsoffset", f"{int.from_bytes(film.read(6)[2:], 'big') / 90000:.6f}"]
    return [*late, "-protocol_whitelist", "file,pipe", "-i", "file:" + str(path)]


def _open(media: Media, seek: float, threads: int, burn: Track | None = None) -> list[str]:
    # A file of pictures is read from its start: it is small, has no index, and one may be up for minutes.
    beside = _pictures(burn.beside) if burn and burn.beside and not burn.text else []
    return [media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-protocol_whitelist",
            "file,pipe", *(["-ss", f"{seek + lead(media):.6f}"] if seek > 0 else []), "-copyts", "-start_at_zero", "-threads",
            str(threads), "-i", "file:" + str(media.path), *beside, "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn"]


def straight(media: Media, plan: Plan, container: str, start: float, threads: int, *, every_frame: list[str],
             subtitle_file: str = "", keep_times: bool = False) -> list[str]:
    """One unbroken file from about *start* seconds, for apps that do not take segments."""
    video, audio, ahead = media.first("Video"), media.track(plan.audio, "Audio"), lead(media)
    burn = media.track(plan.burn, "Subtitle")
    seek = max(0.0, start - PICTURE_PREROLL) if _rewinds(burn) else start
    args = _open(media, seek, threads, burn)
    if video:
        args += _picture(plan, video, burn, [start], ahead, threads, subtitle_file, every_frame)
    if audio:
        args += ["-map", f"0:{audio.inside}", *(["-c:a", CODERS[plan.audio_codec], *_quality(plan), "-af",
                 f"asetpts=PTS-{ahead:.6f}/TB,atrim=start={start:.6f},aresample={RATE}:async=1"] if plan.audio_codec else ["-c:a", "copy"])]
    muxer = MUXERS.get(container, "mp4")
    return args + [*([] if keep_times else ["-output_ts_offset", f"{-start:.6f}"]), "-avoid_negative_ts", "make_zero",
                   "-max_muxing_queue_size", "4096", "-strict", "-2", "-f", muxer,
                   *(["-movflags", "empty_moov+default_base_moof+delay_moov", "-frag_duration", "1000000"] if muxer == "mp4" else []),
                   "pipe:1"]


def _quality(plan: Plan) -> list[str]:
    return ([] if plan.audio_codec in LOSSLESS else ["-b:a", str(plan.audio_bitrate)]) + ["-ac", str(plan.channels)]


def _picture(plan: Plan, video: Track, burn: Track | None, cuts: list[float], ahead: float, threads: int,
             subtitle_file: str, every_frame: list[str]) -> list[str]:
    source = f"0:{video.inside}"
    if not plan.video_codec:
        return ["-map", source, "-c:v", "copy", *(["-tag:v", "hvc1"] if video.codec == "hevc" else [])]
    chain = [f"setpts=PTS-{ahead:.6f}/TB"] if ahead else []
    if video.info.get("IsInterlaced"):
        chain.append("bwdif=mode=send_frame")
    if plan.fps:
        chain.append(f"fps={plan.fps:.6f}")
    if cuts[0] > 0:
        chain.append(f"trim=start={cuts[0]:.6f}")
    chain.append(f"scale={plan.width}:{plan.height}:flags=bicubic,setsar=1")
    colours = SimpleNamespace(color_transfer=video.info.get("ColorTransfer"), color_primaries=video.info.get("ColorPrimaries"),
                              color_space=video.info.get("ColorSpace"))
    tone = hdr_tonemap.filter_for(colours)
    if tone and hdr_tonemap.filters_available():
        chain.append(tone)
    if burn and burn.text:
        chain.append(f"subtitles=filename={subtitle_file}")
    chain.append("format=yuv420p")
    if burn and not burn.text:
        # A disc's canvas can be taller than the picture kept from it, with the words in the bar that was cut
        # off: fit all of it, so that no line is lost. DVD and broadcast canvases cover the picture, whatever
        # the shape of their pixels.
        fit = ":force_original_aspect_ratio=decrease" if burn.codec == "PGSSUB" else ""
        where = f"1:{burn.inside}" if burn.beside else f"0:{burn.inside}"
        shift = chain[0] + "," if ahead and not burn.beside else ""
        graph = (f"[{source}]{','.join(chain)}[v];[{where}]{shift}scale={plan.width}:{plan.height}{fit}[s];"
                 "[v][s]overlay=(W-w)/2:(H-h)/2:eof_action=pass:repeatlast=0,format=yuv420p[out]")
        args = ["-filter_complex", graph, "-map", "[out]"]
    else:
        args = ["-map", source, "-vf", ",".join(chain)]
    fps = plan.fps or float(video.info.get("ReferenceFrameRate") or 25)
    named = level(plan.width, plan.height, fps)
    return [*args, *every_frame, "-enc_time_base:v", "1:90000", "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high",
            "-level:v", f"{named / 10:.1f}", "-crf", "21", "-maxrate", str(plan.video_bitrate), "-bufsize",
            str(plan.video_bitrate * 2), "-threads", str(threads), "-g", "600",
            *(["-force_key_frames", ",".join(f"{when:.3f}" for when in cuts[1:])] if cuts[1:] else [])]


def codecs(media: Media, plan: Plan) -> str:
    """The CODECS words of a master playlist; "" when a codec has none we are sure of."""
    words, video, audio = [], media.first("Video"), media.track(plan.audio, "Audio")
    if video:
        words.append(_video_word(video, plan))
    if audio:
        name, profile = plan.audio_codec or audio.codec, str(audio.info.get("Profile") or "")
        words.append({"aac": "mp4a.40.5" if "HE" in profile and not plan.audio_codec else "mp4a.40.2", "mp3": "mp4a.40.34",
                      "mp2": "mp4a.40.33", "ac3": "ac-3", "eac3": "ec-3", "opus": "Opus", "flac": "fLaC", "alac": "alac",
                      "dts": "dtsc"}.get(name, ""))
    return "" if "" in words else ",".join(words)


def _video_word(video: Track, plan: Plan) -> str:
    info = video.info
    if plan.video_codec:
        fps = plan.fps or float(info.get("ReferenceFrameRate") or 25)
        return f"avc1.6400{level(plan.width, plan.height, fps):02x}"
    profile, number = str(info.get("Profile") or "").lower(), int(info.get("Level") or 0)
    if video.codec == "h264" and number:
        kind = {"constrained baseline": "42e0", "baseline": "4200", "main": "4d40", "high": "6400", "high 10": "6e00"}.get(profile)
        return f"avc1.{kind}{number:02x}" if kind else ""
    if video.codec == "hevc" and number:
        return f"hvc1.{'2.4' if '10' in profile else '1.6'}.L{number}.B0"
    if video.codec == "av1":
        return f"av01.0.{number:02d}M.{info.get('BitDepth', 8):02d}"
    return f"vp09.00.41.{info.get('BitDepth', 8):02d}" if video.codec == "vp9" else ""


def segment_at(starts: list[float], when: float) -> int:
    return max(0, min(len(starts) - 2, bisect.bisect_right(starts, when + EARLY) - 1))
