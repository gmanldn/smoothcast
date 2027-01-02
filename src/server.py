"""Minimal Chromecast HLS server.

Only the playlist and transcoded segments are exposed to the LAN. Internal
session metadata, logs, configuration and directory listings must stay private.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import http.server
from http.server import SimpleHTTPRequestHandler
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import threading
import time
from urllib.parse import urlsplit

import error_log
import hls_timeline
from http_listener import ThreadingHTTPServer
import pid_probe
import stream_health
from stream_health import StreamHealth
import paths
from store import Store
import task_runtime

ROOT = paths.hls_cache_dir()
PORT = 8767
HEALTH_PATH = "/_smoothcast/health"
# v2 added CORS, v3 the full-length playlist, v4 the master playlist above it. A new cast
# must not reuse an older one.
HEALTH_BODY = b"SmoothCast HLS server v4\n"
OLDER_HEALTH_BODIES = (b"SmoothCast HLS server v1\n", b"SmoothCast HLS server v2\n",
                       b"SmoothCast HLS server v3\n")
# A TV's request for a segment that is not there yet waits this long: long enough for the
# next one to be encoded, or for a seek on the TV's own bar to restart the encoder there.
SEGMENT_WAIT = 20.0
# Written by the streamer before each cast; read per request so a server kept
# alive between casts always honours the *current* receiver.
POLICY_NAME = "server_access.json"
LOG_NAME = "server.log"
LOOPBACK = "127.0.0.1"
# Google Cast Default Media Receiver origin (adaptive HLS requires CORS).
CAST_ORIGIN = "https://www.gstatic.com"
CAST_CORS_HEADERS = frozenset({"content-type", "accept-encoding", "range"})
# Address this process was told to listen on (health header, for reuse checks).
BIND = LOOPBACK
# A unique 128-bit media generation binds the playlist and all its
# segments. Legacy names are read-only compatibility for already saved casts;
# new sessions never write those names, so stale requests cannot alias them.
_SEGMENT = re.compile(r"/segment-[0-9]+\.ts\Z")
_GENERATION = re.compile(
    r"/(?:movie-[0-9a-f]{32}(?:-fmp4)?\.m3u8|"
    r"segment-[0-9a-f]{32}-[0-9]+\.(?:ts|m4s)|init-[0-9a-f]{32}\.mp4)\Z"
)


def root_fingerprint(root: Path) -> str:
    """Short, header-safe identity of the cache directory a server serves.

    Servers kept alive by keep-streaming outlive their app; another profile
    (different HOME/XDG cache) probing the same port must not mistake one for
    its own, or every playlist it advertises 404s from the foreign directory.
    """
    return hashlib.sha256(os.fsencode(str(root))).hexdigest()[:16]


def _url_path(url: str) -> str:
    """Path of a request target, or "" when it cannot be parsed.

    ``urlsplit`` raises ValueError for targets such as ``//a]b`` ("Invalid IPv6
    URL"); a hostile or broken client must get a 404, not a dropped connection.
    """
    try:
        return urlsplit(url).path
    except ValueError:
        return ""


def public_resource(url: str, token: str = "") -> bool:
    """Is *url* a servable HLS resource? With *token*, only that generation."""
    path = _url_path(url)
    # Exact basenames only: traversal, encoded slashes, paths and accidental
    # new files under ROOT never become LAN-visible. Query strings don't
    # change the identity of the underlying generation-specific resource.
    if token:
        return (path in {f"/movie-{token}.m3u8", f"/movie-{token}-fmp4.m3u8",
                         f"/{hls_timeline.list_name(token)}"}
                or re.fullmatch(rf"/segment-{token}-[0-9]+\.(?:ts|m4s)", path) is not None
                or path == f"/init-{token}.mp4")
    return (path == "/movie.m3u8" or _SEGMENT.fullmatch(path) is not None
            or _GENERATION.fullmatch(path) is not None)


_RANGE = re.compile(r"bytes=([0-9]*)-([0-9]*)\Z")


def parse_range(value: str | None, size: int) -> tuple[int, int] | None:
    """Parse one RFC 7233 byte range; ``None`` means no/ignored range.

    Multiple ranges are deliberately unsupported (the receiver fetches one
    segment at a time). A syntactically valid but unsatisfiable range raises
    :class:`ValueError` so the caller can answer 416 with ``bytes */size``.
    """
    if not value or size < 0:
        return None
    match = _RANGE.fullmatch(value.strip())
    if match is None:
        raise ValueError("invalid range")
    first, last = match.groups()
    if not first and not last:
        raise ValueError("empty range")
    if first:
        start = int(first)
        end = int(last) if last else size - 1
        if start >= size or end < start:
            raise ValueError("unsatisfiable range")
        return start, min(end, size - 1)
    suffix = int(last)
    if suffix <= 0 or size == 0:
        raise ValueError("unsatisfiable suffix range")
    return max(0, size - suffix), size - 1


def etag_for(info: os.stat_result) -> str:
    """A stable strong-looking validator for an immutable HLS generation file."""
    return f'"{info.st_size:x}-{info.st_mtime_ns:x}"'


@dataclass(frozen=True)
class AccessPolicy:
    """Who may fetch the stream besides loopback (used by the health check).

    ``hosts`` are exact receiver / explicitly allowed private addresses.
    ``any_private`` is the defined fallback when the receiver address is not
    known (e.g. a cast selected by name): private-LAN clients only. Public
    addresses are never allowed. The default is fail-closed: loopback only.
    """
    hosts: frozenset[str] = frozenset()
    any_private: bool = False
    # The active HLS generation (32 hex). When set, only that generation's
    # playlist and segments are served; every other generation and the legacy
    # fixed names get 404, so stale URLs die as soon as a new cast starts or
    # the policy is revoked (#228). Empty = legacy behaviour for older casts.
    token: str = ""
    # The film's whole length, when the TV is given a full-length playlist (#10670).
    timeline: hls_timeline.Timeline | None = None


def _normalise(address: str):
    """Parse a client address; unwrap IPv4-mapped IPv6 and drop a scope id."""
    try:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped if mapped is not None else ip


def _private_lan(ip) -> bool:
    return (ip.is_private or ip.is_link_local) and not (
        ip.is_loopback or ip.is_unspecified or ip.is_multicast
        or ip.is_global)


_TOKEN = re.compile(r"[0-9a-f]{32}\Z")


def make_policy(receiver: str | None, extra: tuple[str, ...] = (),
                token: str = "") -> AccessPolicy:
    """Build a policy; invalid or public ``extra`` entries are ignored.

    A non-empty *token* must be a 32-character lowercase hex generation id;
    anything else raises ValueError rather than silently serving everything.
    """
    if token and not _TOKEN.match(token):
        raise ValueError("HLS token must be 32 lowercase hex characters")
    hosts = set()
    known = _normalise(receiver) if receiver else None
    if known is not None and not known.is_unspecified and not known.is_multicast:
        hosts.add(str(known))
    for item in extra:
        ip = _normalise(item)
        if ip is not None and _private_lan(ip):
            hosts.add(str(ip))
    return AccessPolicy(frozenset(hosts), any_private=known is None and not hosts, token=token)


def client_allowed(address: str, policy: AccessPolicy) -> bool:
    ip = _normalise(address)
    if ip is None:
        return False
    if ip.is_loopback:
        return True
    if str(ip) in policy.hosts:
        return True
    return policy.any_private and _private_lan(ip)


def write_policy(root: Path, policy: AccessPolicy) -> None:
    """Atomically publish *policy* for a running server to pick up."""
    target = root / POLICY_NAME
    record = Store(target, schema=1)
    if not record.write({
        "hosts": sorted(policy.hosts), "any_private": policy.any_private,
        "token": policy.token,
        **({"timeline": policy.timeline.record()} if policy.timeline else {}),
    }):
        # A stale policy may authorize the previous receiver or stream. Keep
        # the existing fail-visible write contract instead of serving it as
        # though publication succeeded.
        raise OSError(f"Could not publish server access policy ({record.last_error or 'io_error'})")


def load_policy(root: Path) -> AccessPolicy:
    try:
        data = Store(root / POLICY_NAME, schema=1).read()
        hosts = frozenset(
            str(ip) for ip in map(_normalise, data.get("hosts", ())) if ip is not None)
        token = data.get("token", "")
        if token and not (isinstance(token, str) and _TOKEN.match(token)):
            return AccessPolicy()  # corrupt token: fail closed rather than serve everything
        return AccessPolicy(hosts, any_private=bool(data.get("any_private")), token=token,
                            timeline=hls_timeline.parse(data.get("timeline")) if token else None)
    except (OSError, ValueError, AttributeError, TypeError):
        return AccessPolicy()  # fail closed: loopback only


_LOGS: dict[str, error_log.ErrorLog] = {}
_LOGS_LOCK = threading.Lock()
# Measured segment outcomes for this server process (#49); never inferred.
STREAM_HEALTH = StreamHealth()
_HEALTH_LOCK = threading.Lock()
_health_pending = False
_health_observed_at = 0.0
_HEALTH_PUBLISH_INTERVAL = 1.0
_MEDIA_SUFFIX = re.compile(r"\.(?:ts|m4s|mp4|aac)$", re.IGNORECASE)


def record_segment(path: str, ok: bool, elapsed_ms: float, delivered_bytes: int) -> None:
    """Count authorised media GET outcomes, not response headers or probes."""
    if not _MEDIA_SUFFIX.search(_url_path(path)):
        return
    global _health_pending, _health_observed_at
    with _HEALTH_LOCK:
        # Never include the capability-bearing HLS filename in diagnostics.
        STREAM_HEALTH.segment(ok, "" if ok else "media_transfer_failed")
        if ok:
            STREAM_HEALTH.latency(elapsed_ms)
            if elapsed_ms > 0:
                STREAM_HEALTH.throughput(delivered_bytes * 8 / elapsed_ms)
        # Coalesce all observations into one pending snapshot. Never touch
        # disk (including advisory locks and fsync) on a media request thread.
        _health_observed_at = time.time()
        _health_pending = True


def _publish_health_if_dirty() -> None:
    """Called by the single runtime-owned writer, never an HTTP handler."""
    global _health_pending
    with _HEALTH_LOCK:
        if not _health_pending:
            return
        snapshot = STREAM_HEALTH.snapshot()
        observed_at = _health_observed_at
        _health_pending = False
    # I/O outside the aggregate lock; newer events remain pending. Preserve
    # observation time, not write time, so stalled storage cannot fake freshness.
    stream_health.write_snapshot(ROOT, snapshot, now=observed_at)


def _health_writer(scope: task_runtime.Scope) -> None:
    while not scope.wait(_HEALTH_PUBLISH_INTERVAL):
        _publish_health_if_dirty()


def stream_health_snapshot() -> dict:
    with _HEALTH_LOCK:
        return STREAM_HEALTH.snapshot()


def server_log() -> error_log.ErrorLog:
    """Bounded server.log in the cache directory (#232).

    Reuses ErrorLog, so it has the same line, byte and compaction limits as the
    application error log. One instance per file, safe across handler threads.
    """
    path = str(ROOT / LOG_NAME)
    with _LOGS_LOCK:
        if path not in _LOGS:
            _LOGS[path] = error_log.ErrorLog(path)
        return _LOGS[path]


def log_event(message: str, *, exc_info: bool = False) -> None:
    """Best-effort: a full disk or bad permissions must never break streaming."""
    try:
        server_log().add(message, exc_info=exc_info)
    except Exception:  # noqa: BLE001 - logging must never raise
        pass


class H(SimpleHTTPRequestHandler):
    # Accurate Content-Length on every response lets receivers reuse the
    # connection instead of reconnecting for every HLS segment.
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def setup(self) -> None:
        super().setup()
        # Slow clients must not occupy a handler thread indefinitely.
        self.connection.settimeout(15.0)

    def _host_allowed(self) -> bool:
        hosts = self.headers.get_all("Host", [])
        if not hosts:
            return self.request_version == "HTTP/1.0"
        if len(hosts) != 1:
            return False
        if not isinstance(self.server, http.server.ThreadingHTTPServer):
            return False
        address = self.server.server_address[0]
        if not isinstance(address, str):
            return False
        host = hosts[0].strip()
        return host in {address, f"{address}:{self.server.server_port}"}

    def log_message(self, format: str, *args) -> None:  # noqa: A002 (stdlib signature)
        # Only errors reach this: successful requests are not logged below.
        log_event(f"{self.address_string()} {format % args}")

    def log_request(self, code="-", size="-") -> None:
        # A film is thousands of 200 responses; log only failed requests.
        try:
            failed = int(code) >= 400
        except (TypeError, ValueError):
            failed = True
        if failed:
            super().log_request(code, size)

    def guess_type(self, path: "str | os.PathLike[str]") -> str:
        """Use stable Cast/HLS MIME types, independent of OS MIME tables."""
        suffix = Path(path).suffix.lower()
        if suffix == ".m3u8":
            return "application/vnd.apple.mpegurl"
        if suffix == ".ts":
            return "video/mp2t"
        if suffix in {".m4s", ".mp4"}:
            return "video/mp4"
        return super().guess_type(path)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _cast_origin_allowed(self) -> bool:
        return self.headers.get_all("Origin", []) == [CAST_ORIGIN]

    def _send_cast_cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", CAST_ORIGIN)
        self.send_header("Access-Control-Expose-Headers", "Content-Range, Accept-Ranges")

    def do_OPTIONS(self) -> None:
        """Allow only the default receiver's read-only active-HLS preflight."""
        policy = load_policy(ROOT)
        if not client_allowed(self.client_address[0], policy):
            self.send_error(403, "Forbidden")
            return
        if not self._host_allowed():
            self.send_error(400, "Invalid HLS Host header")
            return
        if not policy.token or not public_resource(self.path, policy.token):
            self.send_error(404, "Not found")
            return
        methods = self.headers.get_all("Access-Control-Request-Method", [])
        requested = self.headers.get_all("Access-Control-Request-Headers", [])
        fields = {field.strip().lower() for value in requested for field in value.split(",")}
        if (not self._cast_origin_allowed() or methods not in (["GET"], ["HEAD"])
                or not fields.issubset(CAST_CORS_HEADERS)):
            self.send_error(403, "Forbidden")
            return
        self.send_response(204)
        self._send_cast_cors()
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept-Encoding, Range")
        self.send_header("Vary", "Origin, Access-Control-Request-Method, Access-Control-Request-Headers")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _serve(self, head: bool) -> None:
        policy = load_policy(ROOT)
        if not client_allowed(self.client_address[0], policy):
            self.send_error(403, "Forbidden")
        elif not self._host_allowed():
            # The HLS URL uses an interface IP, not an arbitrary hostname.
            # Reject DNS-rebinding and duplicate Host headers.
            self.send_error(400, "Invalid HLS Host header")
        elif _url_path(self.path) == HEALTH_PATH:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(HEALTH_BODY)))
            self.send_header("X-SmoothCast-Bind", BIND)
            self.send_header("X-SmoothCast-Pid", str(os.getpid()))
            self.send_header("X-SmoothCast-Root", root_fingerprint(ROOT))
            self.end_headers()
            if not head:
                self.wfile.write(HEALTH_BODY)
        elif public_resource(self.path, policy.token):
            _note_media_request()
            cors = bool(policy.token) and self._cast_origin_allowed()
            if policy.timeline is None:
                self._serve_media(head, cors=cors)
            else:
                self._serve_timeline(head, policy, cors=cors)
        else:
            self.send_error(404, "Not found")

    def _serve_timeline(self, head: bool, policy: AccessPolicy, *, cors: bool) -> None:
        """The film's master and full-length playlists, and its segments once they are encoded."""
        timeline, name = policy.timeline, _url_path(self.path).lstrip("/")
        assert timeline is not None
        if name.endswith(".m3u8"):
            master = timeline.master(policy.token) if name == f"movie-{policy.token}.m3u8" else None
            body = master or timeline.playlist(policy.token)
            self.send_response(200)
            self.send_header("Vary", "Origin")
            if cors:
                self._send_cast_cors()
            self.send_header("Content-Type", self.guess_type(name))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head:
                self.wfile.write(body)
            return
        local = timeline.local_name(name)
        give_up = time.monotonic() + SEGMENT_WAIT
        while local is None or not hls_timeline.ready(ROOT, f"movie-{policy.token}.m3u8", local):
            if time.monotonic() >= give_up or load_policy(ROOT).token != policy.token:
                self.send_error(404, "Not found")
                return
            time.sleep(0.1)
        self._serve_media(head, cors=cors, local=local)

    def _serve_media(self, head: bool, *, cors: bool = False, local: str = "") -> None:
        """Measure completed server writes, not inferred receiver playback."""
        measured = not head and bool(_MEDIA_SUFFIX.search(_url_path(self.path)))
        started = time.monotonic() if measured else 0.0
        ok, delivered = False, 0
        try:
            ok, delivered = self._serve_media_body(head, cors=cors, local=local)
        except OSError:
            # A failed body/header write must not leave a reusable connection.
            self.close_connection = True
        finally:
            if measured:
                record_segment(self.path, ok, (time.monotonic() - started) * 1000,
                               delivered)

    def _serve_media_body(self, head: bool, *, cors: bool = False, local: str = "") -> tuple[bool, int]:
        """Serve one allow-listed HLS file with ranges and cache validators."""
        path = local or _url_path(self.path).lstrip("/")
        target = ROOT / path
        try:
            # Exact allow-listed basenames only; never follow a symlink that
            # could expose another file under the same name.
            if target.is_symlink():
                raise OSError("refusing a symlinked HLS resource")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(target, flags)
        except OSError:
            self.send_error(404, "Not found")
            return False, 0
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                self.send_error(404, "Not found")
                return False, 0
            size = info.st_size
            etag = etag_for(info)
            last_modified = self.date_time_string(info.st_mtime)
            if_range = self.headers.get("If-Range")
            range_header = self.headers.get("Range")
            if if_range and if_range.strip() not in {etag, last_modified}:
                range_header = None  # validator changed: send the whole file
            try:
                requested = parse_range(range_header, size)
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                return False, 0
            start, end = requested if requested is not None else (0, size - 1)
            length = max(0, end - start + 1)
            status = 206 if requested is not None else 200
            self.send_response(status)
            self.send_header("Vary", "Origin")
            if cors:
                self._send_cast_cors()
            self.send_header("Content-Type", self.guess_type(target))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", last_modified)
            self.send_header("Content-Length", str(length))
            if requested is not None:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if head or length == 0:
                return False, 0
            os.lseek(fd, start, os.SEEK_SET)
            remaining = length
            while remaining > 0:
                chunk = os.read(fd, min(64 * 1024, remaining))
                if not chunk:
                    # The advertised Content-Length can no longer be met.
                    self.close_connection = True
                    return False, length - remaining
                remaining -= len(chunk)
                if remaining == 0:
                    # Release the file before the last bytes leave: once the client has the
                    # whole body it may delete the segment, which Windows refuses while open.
                    os.close(fd)
                    fd = -1
                self.wfile.write(chunk)
            return True, length
        finally:
            if fd >= 0:
                os.close(fd)

    def do_GET(self):
        self._serve(False)

    def do_HEAD(self):
        self._serve(True)


def _listen_addresses(bind: str | None) -> list[str]:
    """Loopback (health check) plus the one chosen interface; never 0.0.0.0."""
    ip = _normalise(bind) if bind else None
    if ip is None or ip.version != 4 or ip.is_unspecified or ip.is_multicast:
        return [LOOPBACK]
    return [LOOPBACK] if ip.is_loopback else [LOOPBACK, str(ip)]


def listen_port(args: list[str]) -> int:
    """``--port N`` if it is a valid unprivileged TCP port, else the default."""
    try:
        port = int(args[args.index("--port") + 1]) if "--port" in args[:-1] else PORT
    except ValueError:
        return PORT
    return port if 1024 <= port <= 65535 else PORT


# Kept-stream watchdog. With "keep streaming" the encoder and this server
# outlive the app; if the receiver then stops fetching (another sender took
# over, TV off), nothing would ever stop a full-length transcode. Only an
# orphaned encoder of the current 128-bit generation is ever stopped.
IDLE_STOP_SECONDS = 600.0
_last_media_request = time.monotonic()


def _note_media_request() -> None:
    global _last_media_request
    _last_media_request = time.monotonic()


def _orphaned(pid: int, proc: Path = Path("/proc")) -> bool:
    """True when ``pid`` was reparented to init/systemd, i.e. the app is gone."""
    try:
        fields = (proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
        ppid = int(fields[1])
        if ppid == 1:
            return True
        return (proc / str(ppid) / "comm").read_text().strip() in {"systemd", "init"}
    except (OSError, ValueError, IndexError):
        return False


_KEPT_PLAYLIST = re.compile(rb"movie-[0-9a-f]{32}(?:-fmp4)?\.m3u8\Z")


def _encoder_argv_matches(pid: int, root: Path, proc: Path = Path("/proc")) -> bool:
    """True when ``pid``'s command line is an FFmpeg writing ``root``'s HLS generation.

    A live PID alone is not identity: a recycled PID belonging to an unrelated
    process must never be mistaken for this session's encoder (#799).
    """
    try:
        argv = (proc / str(pid) / "cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    if not argv or not Path(os.fsdecode(argv[0])).name.startswith("ffmpeg"):
        return False
    prefix = os.fsencode(str(root)) + b"/"
    return any(arg.startswith(prefix) and _KEPT_PLAYLIST.search(arg) for arg in argv)


def kept_encoder_pids(root: Path, proc: Path = Path("/proc")) -> list[int]:
    """Orphaned FFmpeg processes writing a SmoothCast HLS generation under ``root``."""
    found: list[int] = []
    try:
        entries = [entry for entry in proc.iterdir() if entry.name.isdigit()]
    except OSError:
        return found
    for entry in entries:
        pid = int(entry.name)
        if pid > 1 and _orphaned(pid, proc) and _encoder_argv_matches(pid, root, proc):
            found.append(pid)
    return found


def _session_encoder_alive(root: Path, proc: Path = Path("/proc")) -> bool:
    try:
        pid = int(json.loads((root / "session.json").read_text("utf-8")).get("ffmpeg_pid") or 0)
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        return False
    if pid <= 1 or not pid_probe.alive(pid):
        return False
    # Without /proc (Windows, macOS) liveness is the strongest signal available.
    # On Linux, require the PID still be this session's encoder so a recycled PID
    # cannot pin the idle server forever (#799).
    if not proc.exists():
        return True
    return _encoder_argv_matches(pid, root, proc)


def _idle_exit_due(stopped: bool) -> bool:
    """Whether this orphaned server has no remaining session encoder and may exit."""
    return _orphaned(os.getpid()) and (stopped or not _session_encoder_alive(ROOT))


def _idle_watchdog(servers: list[ThreadingHTTPServer], scope: task_runtime.Scope,
                   *, interval: float = 60.0) -> None:
    while not scope.wait(interval):
        if time.monotonic() - _last_media_request < IDLE_STOP_SECONDS:
            continue
        stopped = False
        for pid in kept_encoder_pids(ROOT):
            try:
                os.kill(pid, signal.SIGTERM)
                stopped = True
                log_event(f"stopped kept encoder {pid}: receiver idle for "
                          f"{IDLE_STOP_SECONDS:.0f}s after the app exited")
            except OSError:
                pass
        # A server reused by a newer app instance stays while that app's own
        # encoder is alive; exit only when no saved session encoder remains.
        if _idle_exit_due(stopped):
            log_event("idle with no app; server exiting")
            for httpd in servers:
                httpd.shutdown()
            return


def _log_fatal_signal(signum: int, _frame) -> None:
    """Name the signal that ends this server, then die exactly as the default would.

    The daemon starts the server with its output discarded, so a SIGTERM used to leave
    only "listening" in server.log and e2e flakes showed ConnectionRefused with no cause
    (#7487). Restoring the default action and re-sending keeps the exit status unchanged.
    """
    try:
        log_event(f"server received signal {signum}")
    finally:
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)


def main(argv: list[str] | None = None) -> None:
    global BIND
    args = sys.argv[1:] if argv is None else argv
    port = listen_port(args)
    bind = args[args.index("--bind") + 1] if "--bind" in args[:-1] else None
    addresses = _listen_addresses(bind)
    BIND = addresses[-1]
    ROOT.mkdir(parents=True, exist_ok=True)
    servers: list[ThreadingHTTPServer] = []
    try:
        for address in addresses:
            servers.append(ThreadingHTTPServer((address, port), H))
    except OSError:
        # Partial listen failures must not leak a loopback socket. Otherwise
        # each retry can consume the port and prevent healthy restarts.
        for httpd in servers:
            httpd.server_close()
        log_event(f"cannot listen on {addresses} port {port}", exc_info=True)
        raise
    log_event(f"listening on {', '.join(addresses)} port {port}")
    if hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _log_fatal_signal)
    runtime = task_runtime.Runtime(limits={"network": max(1, len(servers))})
    scope = runtime.scope()
    serving: list[ThreadingHTTPServer] = []

    def serve_extra(httpd: ThreadingHTTPServer, index: int) -> None:
        try:
            httpd.serve_forever()
        except Exception:  # noqa: BLE001 - log any serve_forever exit, then re-raise to the task runtime
            log_event(f"HLS server {index} stopped unexpectedly", exc_info=True)
            raise

    def serve_extra_task(httpd: ThreadingHTTPServer, index: int):
        def serve(_scope: task_runtime.Scope) -> None:
            serve_extra(httpd, index)
        return serve

    def run_watchdog(owner_scope: task_runtime.Scope) -> None:
        try:
            _idle_watchdog(servers, owner_scope)
        except Exception:  # noqa: BLE001 - log any watchdog exit, then re-raise to the task runtime
            log_event("HLS idle watchdog stopped unexpectedly", exc_info=True)
            raise

    try:
        if runtime.spawn_daemon("hls-health-writer", scope, _health_writer) is None:
            log_event("HLS health writer unavailable")
        for index, extra in enumerate(servers[:-1]):
            thread = runtime.spawn_daemon(
                f"hls-server-{index}", scope,
                serve_extra_task(extra, index),
            )
            if thread is None:
                raise RuntimeError("HLS server task could not start")
            serving.append(extra)
        if sys.platform.startswith("linux"):
            runtime.spawn_daemon("hls-idle-watchdog", scope, run_watchdog)
        serving.append(servers[-1])
        servers[-1].serve_forever()
    except Exception:  # noqa: BLE001 - log the unexpected stop
        log_event("server stopped unexpectedly", exc_info=True)
        raise
    finally:
        scope.cancel()
        for httpd in serving:
            httpd.shutdown()
        if not runtime.shutdown(budget=1.0):
            log_event("server background tasks exceeded the 1s shutdown budget")
        for httpd in servers:
            httpd.server_close()


if __name__ == "__main__":
    main()
