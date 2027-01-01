"""A Jellyfin app on a TV, as far as the SmoothCast container can tell (#9942).

Sends what the unmodified Android TV app 0.20.3 was recorded sending: the same paths, sign-in header
and playback reports, over the network, knowing only the address and the PIN. ``container_check.py`` drives it.
"""
from __future__ import annotations

import http.client
import json
import urllib.parse
from typing import Any

TICKS = 10_000_000
HLS_ONLY: dict[str, Any] = {          # an app that can play nothing as it is, so the film has to be converted
    "Name": "converts", "MaxStreamingBitrate": 2_000_000, "DirectPlayProfiles": [], "CodecProfiles": [],
    "TranscodingProfiles": [{"Container": "ts", "Type": "Video", "VideoCodec": "h264", "AudioCodec": "aac",
                             "Protocol": "hls", "Conditions": []}],
    "ContainerProfiles": [], "SubtitleProfiles": [{"Format": "srt", "Method": "External"}]}
PLAYS_AS_IT_IS: dict[str, Any] = {
    "Name": "AndroidTV-Default", "MaxStreamingBitrate": 100_000_000, "MaxStaticBitrate": 100_000_000,
    "DirectPlayProfiles": [{"Container": "m4v,mkv,mov,mp4,ts,webm", "Type": "Video", "AudioCodec": "aac,ac3,eac3,flac,mp3,opus",
                            "VideoCodec": "av1,h264,hevc,vp8,vp9"}],
    "TranscodingProfiles": HLS_ONLY["TranscodingProfiles"], "ContainerProfiles": [], "CodecProfiles": [],
    "SubtitleProfiles": [{"Format": "srt", "Method": "Embed"}, {"Format": "srt", "Method": "External"},
                         {"Format": "subrip", "Method": "External"}]}


class TvApp:
    def __init__(self, host: str, port: int) -> None:
        self.host, self.port, self.token, self.user = host, port, "", ""

    def send(self, method: str, path: str, body: Any = None, **headers: str) -> tuple[int, bytes]:
        token = f', Token="{self.token}"' if self.token else ""
        who = 'MediaBrowser Client="Jellyfin+for+Android+TV", Version="0.20.3", DeviceId="check", Device="check"' + token
        link = http.client.HTTPConnection(self.host, self.port, timeout=30)
        try:
            link.request(method, path, None if body is None else json.dumps(body),
                         {"Authorization": who, "Content-Type": "application/json; charset=utf-8", **headers})
            reply = link.getresponse()
            return reply.status, reply.read()
        finally:
            link.close()

    def ask(self, method: str, path: str, body: Any = None) -> Any:
        status, data = self.send(method, path, body)
        assert status in (200, 204), f"{method} {path.split('?')[0]} answered {status}"
        return json.loads(data) if data else None

    def sign_in(self, name: str, pin: str) -> int:
        status, data = self.send("POST", "/Users/AuthenticateByName", {"Username": name, "Pw": pin})
        if status == 200:
            told = json.loads(data)
            self.token, self.user = told["AccessToken"], told["User"]["Id"]
        return status

    def films(self) -> list[dict[str, Any]]:
        views = [view for view in self.ask("GET", "/UserViews?includeHidden=false")["Items"]
                 if view.get("CollectionType") == "movies"]
        return [film for view in views for film in self.ask(
            "GET", f"/Items?userId={self.user}&parentId={view['Id']}&recursive=true&includeItemTypes=Movie")["Items"]]

    def open(self, film: str, profile: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """The media source this app would play, and the session it plays in."""
        told = self.ask("POST", f"/Items/{film}/PlaybackInfo", {
            "StartTimeTicks": 0, "MediaSourceId": film, "DeviceProfile": profile, "EnableDirectPlay": True,
            "EnableDirectStream": True, "EnableTranscoding": True, "AutoOpenLiveStream": True})
        return told["MediaSources"][0], told["PlaySessionId"]

    def stream(self, film: str, source: dict[str, Any]) -> str:
        """The film itself. The app asks for it with no sign-in, only the tag it was given."""
        return f"/Videos/{film}/stream?" + urllib.parse.urlencode({
            "container": source["Container"], "static": "true", "tag": source["ETag"], "mediaSourceId": film})

    def part(self, path: str, start: int) -> bytes:
        status, data = self.send("GET", path, Range=f"bytes={start}-{start + 65535}")
        assert status == 206, f"a jump in the film answered {status}"
        return data

    def report(self, what: str, film: str, session: str, seconds: float) -> None:
        self.ask("POST", "/Sessions/Playing" + what, {
            "ItemId": film, "MediaSourceId": film, "PositionTicks": round(seconds * TICKS), "PlaySessionId": session,
            "CanSeek": True, "IsPaused": False, "PlayMethod": "DirectPlay"})

    def subtitle(self, film: str, source: dict[str, Any]) -> str | None:
        """The first text subtitle, or None when the film has none."""
        for track in source["MediaStreams"]:
            if track["Type"] == "Subtitle" and track.get("IsTextSubtitleStream"):
                status, data = self.send("GET", f"/Videos/{film}/{film}/Subtitles/{track['Index']}/0/Stream.srt?ApiKey={self.token}")
                assert status == 200, f"the subtitle answered {status}"
                return data.decode("utf-8")
        return None

    def resumes(self) -> dict[str, float]:
        """What "Continue watching" offers: film id -> seconds."""
        rows = self.ask("GET", "/UserItems/Resume?limit=50&mediaTypes=Video&enableTotalRecordCount=false")["Items"]
        return {row["Id"]: row["UserData"]["PlaybackPositionTicks"] / TICKS for row in rows}
