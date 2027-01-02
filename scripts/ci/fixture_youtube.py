#!/usr/bin/env python3
"""A local stand-in for YouTube: one search answer and one short film (#10696).

    fixture_youtube.py --address 192.31.196.20 --folder DIR

``DIR`` holds ``cert.pem``, ``key.pem``, ``video.mp4`` and ``audio.m4a``. Like most real videos now,
the film comes only as separate picture and sound. It answers on port 443 for the names in HOSTS,
which the caller points at this address on a disposable machine, and notes every request in
``DIR/requests.jsonl``. It shows that the app, its sandbox and yt-dlp work together. It says
nothing about what YouTube itself answers today, and it needs no JavaScript challenge.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import ssl
import threading
import time
from urllib.parse import urlsplit

VIDEO, TITLE, CHANNEL = "scFixture01", "SmoothCast fixture film", "SmoothCast fixtures"
MEDIA_HOST = "rr1---sn-smoothcast.googlevideo.com"
HOSTS = ("www.youtube.com", "youtubei.googleapis.com", "i.ytimg.com", MEDIA_HOST)
SECONDS = 8
FILES = {"/videoplayback/video": ("video.mp4", "video/mp4"), "/videoplayback/audio": ("audio.m4a", "audio/mp4")}


def search_reply() -> dict:
    row = {"videoRenderer": {"videoId": VIDEO, "title": {"runs": [{"text": TITLE}]},
                             "ownerText": {"runs": [{"text": CHANNEL}]},
                             "lengthText": {"simpleText": f"0:{SECONDS:02d}"},
                             "viewCountText": {"simpleText": "1 view"}}}
    return {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {"sectionListRenderer": {
        "contents": [{"itemSectionRenderer": {"contents": [row]}}]}}}}}


def player_reply(folder: Path) -> dict:
    def stream(itag: int, name: str, mime: str, **more) -> dict:
        size = (folder / name).stat().st_size
        return {"itag": itag, "url": f"https://{MEDIA_HOST}/videoplayback/{name.split('.')[0]}?itag={itag}&source=youtube",
                "mimeType": mime, "bitrate": size * 8 // SECONDS, "contentLength": str(size),
                "approxDurationMs": str(SECONDS * 1000), **more}
    return {"playabilityStatus": {"status": "OK", "playableInEmbed": True},
            "videoDetails": {"videoId": VIDEO, "title": TITLE, "lengthSeconds": str(SECONDS), "author": CHANNEL,
                             "channelId": "UC" + "f" * 22, "isLiveContent": False, "viewCount": "1"},
            "streamingData": {"expiresInSeconds": "21540", "adaptiveFormats": [
                stream(134, "video.mp4", 'video/mp4; codecs="avc1.4d401e"', width=640, height=360, fps=25,
                       qualityLabel="360p", quality="medium"),
                stream(140, "audio.m4a", 'audio/mp4; codecs="mp4a.40.2"', audioQuality="AUDIO_QUALITY_MEDIUM",
                       audioSampleRate="48000", audioChannels=1)]}}


def handler(folder: Path) -> type[BaseHTTPRequestHandler]:
    lock = threading.Lock()

    class Fixture(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def answer(self) -> None:
            path = urlsplit(self.path).path
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            with lock, (folder / "requests.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps([self.command, self.headers.get("Host", ""), path]) + "\n")
            while (folder / "hold").exists():  # a check wants to cancel a download that is under way
                time.sleep(0.2)
            if path in FILES:
                return self.media(folder / FILES[path][0], FILES[path][1])
            if path == "/youtubei/v1/search":
                return self.send(json.dumps(search_reply()).encode(), "application/json")
            if path == "/youtubei/v1/player":
                return self.send(json.dumps(player_reply(folder)).encode(), "application/json")
            if path == "/youtubei/v1/next":  # comments and chapters: this film has none
                return self.send(b"{}", "application/json")
            if path in ("/", "/watch", "/tv"):
                return self.send(b"<!doctype html><title>Fixture</title>", "text/html")
            return self.send(b"{}", "application/json", 404)

        do_GET = do_POST = do_HEAD = answer

        def media(self, path: Path, kind: str) -> None:
            data = path.read_bytes()
            wanted = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
            if not wanted:
                return self.send(data, kind)
            first, last = int(wanted[1]), min(int(wanted[2] or len(data) - 1), len(data) - 1)
            if first > last:
                return self.send(b"", kind, 416)
            return self.send(data[first:last + 1], kind, 206, f"bytes {first}-{last}/{len(data)}")

        def send(self, body: bytes, kind: str, status: int = 200, part: str = "") -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            if part:
                self.send_header("Content-Range", part)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def log_message(self, format, *args) -> None:
            pass
    return Fixture


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        """yt-dlp drops a connection whenever it has what it wants; that is no error here."""


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--address", required=True)
    parser.add_argument("--folder", type=Path, required=True)
    args = parser.parse_args()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.folder / "cert.pem", args.folder / "key.pem")
    server = Server((args.address, 443), handler(args.folder))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    (args.folder / "ready").write_text("ready", encoding="ascii")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
