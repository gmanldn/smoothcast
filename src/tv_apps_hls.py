"""Films as HTTP Live Streaming: playlists that cover the whole film, and their segments on demand.

Every address carries all it needs, sign-in included, so players that only follow links work and a
play goes on after this computer restarted.
"""
from __future__ import annotations

import math
import urllib.parse
from typing import Any

import tv_apps_decide as decide
import tv_apps_encode as encode
import tv_apps_http as web
import tv_apps_keyframes
import tv_apps_media
import tv_apps_subtitles
from tv_apps_media import TICKS, Media

PLAYLIST = "application/vnd.apple.mpegurl"
ONLY = {"mp3": "mp3", "aac": "aac", "flac": "flac", "ogg": "opus", "oga": "opus", "opus": "opus"}       # what the file type means
SEGMENT = {"mp4": "video/mp4", "ts": "video/mp2t"}


def register(router: web.Router) -> None:
    for kind in ("Videos", "Audio"):
        router.add("GET", f"/{kind}/{{id}}/master.m3u8", master)
        router.add("GET", f"/{kind}/{{id}}/main.m3u8", main)
        for container in SEGMENT:
            router.add("GET", f"/{kind}/{{id}}/hls1/{{playlist}}/{{number}}.{container}", segment)


def dashed(item_id: str) -> str:
    return "-".join((item_id[:8], item_id[8:12], item_id[12:16], item_id[16:20], item_id[20:]))


def _play(request: web.Request, item: str) -> str:
    """Whose play this is: the sign-in is part of the name, so nobody can touch another's."""
    return f"{request.session.id}:{request.q('playsessionid') or item}"


def _film(service: Any, request: web.Request, *, unbroken: bool = False, sound: str = "") -> tuple[str, Media, encode.Plan]:
    item = service.library.item(request.args.get("id"))
    if item is None or service.library.path(item) is None:
        raise web.HttpError(404, "This is no longer in the library")
    media = tv_apps_media.media(service, item)
    plan = encode.make_plan(media, lambda name: sound if sound and name == "AudioCodec" else request.q(name),
                            keyframes=tv_apps_keyframes.keyframes, unbroken=unbroken)
    if media.duration <= 0 or not (media.first("Video") or media.track(plan.audio, "Audio")):
        raise web.HttpError(415, "This film cannot be read")
    return item.id, media, plan


def query(request: web.Request, **more: object) -> str:
    """The app's own query again, with the sign-in added when it came in a header."""
    left_out = {"runtimeticks", "actualsegmentlengthticks", *(key.lower() for key in more)}
    pairs = [(key, value) for key, values in request.query.items() for value in values if key not in left_out]
    if not (request.q("apikey") or request.q("api_key")):
        pairs.append(("ApiKey", request.app()["token"]))
    return urllib.parse.urlencode(pairs + [(key, str(value)) for key, value in more.items()])


def master(service: Any, request: web.Request) -> web.Response:
    item, media, plan = _film(service, request)
    texts = tv_apps_subtitles.manifest(media, item, request.q_int("subtitlestreamindex", -1) or 0, plan.container,
                                       request.app()["token"]) if request.q("subtitlemethod").lower() == "hls" else []
    return web.Response(content_type=PLAYLIST, body=master_text(media, plan, query(request), texts).encode())


def master_text(media: Media, plan: encode.Plan, words_after: str, texts: list[str]) -> str:
    video, audio = media.first("Video"), media.track(plan.audio, "Audio")
    rate = plan.audio_bitrate if plan.audio_codec else (audio.info.get("BitRate") or 0) if audio else 0
    if video:
        rate += plan.video_bitrate if plan.video_codec else \
            video.info.get("BitRate") or media.source.get("Bitrate") or 0
    words = [f"BANDWIDTH={max(1, int(rate))}", f"AVERAGE-BANDWIDTH={max(1, int(rate))}"]
    if video:
        kind = "SDR" if plan.video_codec else {"smpte2084": "PQ", "arib-std-b67": "HLG"}.get(
            str(video.info.get("ColorTransfer") or "").lower(), "SDR")
        words.append(f"VIDEO-RANGE={kind}")
    codecs = encode.codecs(media, plan)
    if codecs:
        words.append(f'CODECS="{codecs}"')
    if video:
        width, height = (plan.width, plan.height) if plan.video_codec else (video.info.get("Width"), video.info.get("Height"))
        words.append(f"RESOLUTION={width}x{height}")
        fps = plan.fps or video.info.get("ReferenceFrameRate")
        if fps:
            words.append(f"FRAME-RATE={round(float(fps), 3):g}")
    if texts:
        words.append('SUBTITLES="subs"')
    return "\n".join(["#EXTM3U", *texts, ""]) + f"#EXT-X-STREAM-INF:{','.join(words)}\nmain.m3u8?{words_after}\n"


def main(service: Any, request: web.Request) -> web.Response:
    _item, media, plan = _film(service, request)
    starts, _cuts = encode.timeline(media, plan, tv_apps_keyframes.keyframes)
    # Said outright, so that a segment asked for much later is cut as this playlist was.
    kept = {"AllowVideoStreamCopy": "false"} if plan.video_codec else {}
    return web.Response(content_type=PLAYLIST, body=main_text(starts, plan.container, query(request, **kept)).encode())


def main_text(starts: list[float], container: str, words_after: str) -> str:
    lengths = [b - a for a, b in zip(starts, starts[1:])]
    lines = ["#EXTM3U", "#EXT-X-PLAYLIST-TYPE:VOD", f"#EXT-X-VERSION:{7 if container == 'mp4' else 3}",
             f"#EXT-X-TARGETDURATION:{math.ceil(max(lengths) - 1e-6)}", "#EXT-X-MEDIA-SEQUENCE:0"]
    if container == "mp4":
        lines.append(f'#EXT-X-MAP:URI="hls1/main/-1.mp4?{words_after}&runtimeTicks=0&actualSegmentLengthTicks=0"')
    for number, length in enumerate(lengths):
        # Lengths are the difference of rounded starts, so their sum never drifts from the film.
        shown = round(starts[number + 1], 6) - round(starts[number], 6)
        lines += [f"#EXTINF:{shown:.6f}, nodesc",
                  f"hls1/main/{number}.{container}?{words_after}&runtimeTicks={round(starts[number] * TICKS)}"
                  f"&actualSegmentLengthTicks={round(length * TICKS)}"]
    return "\n".join([*lines, "#EXT-X-ENDLIST", ""])


def segment(service: Any, request: web.Request) -> web.Response:
    number = request.args["number"]
    if not number.removeprefix("-").isdecimal() or len(number) > 9:
        raise web.HttpError(404)
    item, media, plan = _film(service, request)
    if not request.path.lower().endswith("." + plan.container):
        raise web.HttpError(404)
    conversions = service.playback.conversions
    play_id = _play(request, item)
    job = conversions.job(play_id, item, media, plan)
    kind = SEGMENT[plan.container]
    if int(number) == -1 and plan.container == "mp4":
        return web.Response(content_type=kind, body=conversions.head(job))
    return web.Response(content_type=kind, file=conversions.segment(job, int(number)))


def address(media: Media, item_id: str, choice: decide.Decision, body: dict[str, Any], device: str, token: str,
            play_id: str) -> str:
    """The TranscodingUrl of a PlaybackInfo answer, in the reference server's words."""
    target, video, audio = choice.target or {}, media.first("Video"), choice.audio
    hls = str(target.get("Protocol") or "http").lower() == "hls"
    container = str(target.get("Container") or "ts").lower().split(",")[0]
    room = min(choice.bitrate, choice.limits.get("VideoBitrate", decide.PLENTY))
    channels = choice.limits.get("AudioChannels", 0)
    sound = min(640_000 if (audio and audio.info.get("Channels") or 2) > 2 and channels not in (1, 2) else 192_000, max(64_000, room // 8))
    fields: list[tuple[str, object]] = [
        ("DeviceId", device), ("MediaSourceId", item_id),
        ("VideoCodec", (video.codec if choice.copy_video else decide.ENCODE_VIDEO[0]) if video else ""),
        ("AudioCodec", audio.codec if audio and choice.copy_audio else target.get("AudioCodec") or "aac"),
        ("AudioStreamIndex", audio.index if audio else ""),
        ("VideoBitrate", max(100_000, room - sound) if video and not choice.copy_video and room < decide.PLENTY else ""),
        ("AudioBitrate", "" if choice.copy_audio else sound), ("TranscodingMaxAudioChannels", channels or ""),
        ("SegmentContainer", container if hls else ""), ("StartTimeTicks", "" if hls else body.get("StartTimeTicks") or ""),
        ("PlaySessionId", play_id), ("ApiKey", token),
        ("AllowVideoStreamCopy", "" if choice.copy_video or not video else "false"),
        ("AllowAudioStreamCopy", "" if choice.copy_audio or not audio else "false")]
    if video and not choice.copy_video:
        fields += [("MaxWidth", choice.limits.get("Width", "")), ("MaxHeight", choice.limits.get("Height", "")),
                   ("MaxFramerate", choice.limits.get("VideoFramerate", "")),
                   ("h264-level", choice.limits.get("VideoLevel", "") if video.codec == "h264" else "")]
    if choice.subtitle and choice.delivery.get(choice.subtitle.index, ("",))[0] == "Encode":
        fields += [("SubtitleStreamIndex", choice.subtitle.index), ("SubtitleMethod", "Encode")]
    elif hls and any(way == "Hls" for way, _kind in choice.delivery.values()):
        fields += [("SubtitleStreamIndex", choice.subtitle.index if choice.subtitle else -1), ("SubtitleMethod", "Hls")]
    fields.append(("TranscodeReasons", ",".join(choice.reasons)))
    words = urllib.parse.urlencode([(name, value) for name, value in fields if value != ""], safe=",")
    kind = "videos" if video else "audio"
    return f"/{kind}/{dashed(item_id)}/{'master.m3u8' if hls else 'stream.' + container}?{words}"


def straight(service: Any, request: web.Request, container: str, content_type: str) -> web.Response:
    """The film converted into one unbroken file, for apps that do not take segments."""
    item, media, plan = _film(service, request, unbroken=True, sound=ONLY.get(container, ""))
    start = max(0, request.q_int("starttimeticks") or 0) / TICKS
    if start >= media.duration:
        raise web.HttpError(416)
    play_id = _play(request, item)
    keep = bool(request.q_bool("copytimestamps"))
    chunks = () if request.method == "HEAD" else \
        service.playback.conversions.pipe(play_id, media, plan, container, start, keep_times=keep)
    return web.Response(content_type=content_type, chunks=chunks, headers={"Accept-Ranges": "none"})
