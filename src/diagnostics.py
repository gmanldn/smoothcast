"""Bounded, redacted diagnostic bundle export for SmoothCast bug reports.

Assembles a small JSON document with version, platform, tool and recent error
detail. The output never exposes the user's home directory, absolute media
paths, private/LAN IP addresses or credentials; it is written atomically with
owner-only permissions and a hard size ceiling. Standard library only and safe
to run without GTK, a display or a prepared virtual environment.
"""
from __future__ import annotations

import paths
import store

import command_trace
import lookup_reason
import jank_watchdog

import collections
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import stat
from contextlib import closing
import subprocess
import sys
import time
import media_tools

MAX_BUNDLE_BYTES = 256 * 1024
MAX_ERROR_LINES = 200
MAX_ACTIVITY_LINES = 100
MAX_SERVER_LINES = 100
MAX_RECEIVER_FIELD = 120
MAX_STRING = 500
MAX_LOG_READ = 2 * 1024 * 1024
MAX_REDACT_INPUT = 32 * 1024
MAX_CONFIG_DEPTH = 8
MAX_CONFIG_ITEMS = 200
MAX_KEY = 80

# IPv4 addresses (private or otherwise) are never useful in a report.
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
# IPv6 candidates; each is confirmed with ``ipaddress`` so clock times
# ("12:30:45") and prose such as "error::" are left alone.
_IPV6 = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:%[\w.-]+)?(?![\w:])")
# Absolute path shapes are collapsed to their basename before export.
_WIN_PATH = re.compile(r"[A-Za-z]:\\[^\s\"']*")
_HOME_PATH = re.compile(r"~[\\/][^\s\"']*")
_ABS_PATH = re.compile(r"(?<![\w~./])/(?:[^\s/\"']+/)+[^\s/\"']*")
# Credentials embedded in URLs, query strings, key=value pairs and auth headers.
_URL_USERINFO = re.compile(r"(?i)(?<![a-z0-9+.-])([a-z0-9+.-]+://)[^\s/@\"']+@")
_SECRET_WORD = "(?:token|password|passwd|secret|apikey|api_key|signature|auth|credential)"
# A name is read once, from its start, and only when it holds a secret word and a value follows:
# trying again at each "-" or word made a long dashed run take minutes (#10330).
_SECRET_PAIR = re.compile(
    rf"(?i)((?:(?<![\w-])(?=[\w-]*{_SECRET_WORD})"
    r"(?=[\w-]+[\"']?\s*[=:]\s*(?:\"[^\"]*\"|'[^']*'|[^\s&\"',;]))"
    rf"[\w-]*{_SECRET_WORD}[\w-]*"
    r"|\b(?:key|sig)))([\"']?\s*[=:]\s*)(?:bearer\s+|basic\s+)?"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s&\"',;]+)")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")
_SENSITIVE_KEY = re.compile(r"(token|password|secret|credential|apikey|api_key)", re.I)


class DiagnosticError(ValueError):
    """The diagnostic bundle could not be assembled or written safely."""


def _mask_ipv6(match: re.Match) -> str:
    try:
        ipaddress.IPv6Address(match.group(0).split("%", 1)[0])
    except ValueError:
        return match.group(0)
    return "[ip]"


def _basename(value: str) -> str:
    cleaned = value.replace("\\", "/").rstrip("/")
    name = cleaned.rsplit("/", 1)[-1]
    return name or "file"


def redact(text: object, *, home: str | None = None) -> str:
    """Mask private addresses and reduce absolute file paths to basenames.

    The home directory is replaced before path collapsing, so a path such as
    ``/home/alice/Movies/Film.mkv`` becomes ``Film.mkv`` while non-path prose
    is left intact. Long values are trimmed to keep bundles bounded.
    """
    value = str(text)
    clipped = len(value) > MAX_REDACT_INPUT
    if clipped:
        # Bound regex work on hostile or runaway lines; drop the cut-off word.
        value = value[:MAX_REDACT_INPUT]
        value = value.rsplit(None, 1)[0] if len(value.split(None, 1)) > 1 else ""
    value = _URL_USERINFO.sub(r"\1[redacted]@", value)
    value = _BEARER.sub(r"\1 [redacted]", value)
    value = _SECRET_PAIR.sub(r"\1\2[redacted]", value)
    if home:
        # HOME may point at a sandbox; the account's real folder must not show either.
        forms = {str(home), str(Path(str(home)).expanduser()), str(paths.account_home() or "")}
        value = paths.hide_home(value, forms, lambda rest: _basename("~" + rest))
    value = _IPV6.sub(_mask_ipv6, value)
    value = _IPV4.sub("[ip]", value)
    value = _WIN_PATH.sub(lambda match: _basename(match.group(0)), value)
    value = _HOME_PATH.sub(lambda match: _basename(match.group(0)), value)
    value = _ABS_PATH.sub(lambda match: _basename(match.group(0)), value)
    if len(value) > MAX_STRING or clipped:
        value = value[:MAX_STRING] + "…"
    return value


def tool_version(command: str, *args: str, timeout: float = 4.0) -> str:
    """Return the first line of a tool's version output, or '' if unavailable."""
    executable = (media_tools.find_media_tool(command) if command in media_tools.TOOLS
                  else shutil.which(command))
    if executable is None:
        return ""
    try:
        result = subprocess.run(
            [executable, *(args or ("-version",))],
            capture_output=True, text=True, timeout=timeout, errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = (result.stdout or result.stderr or "").strip().splitlines()
    return lines[0].strip() if lines else ""


def _tail(source, limit: int) -> list[str]:
    """Return at most *limit* non-blank trailing lines from a path or iterable."""
    if source is None:
        return []
    if isinstance(source, (str, os.PathLike)):
        path = Path(source)
        try:
            size = path.stat().st_size
            with path.open("rb") as handle:
                if size > MAX_LOG_READ:
                    handle.seek(size - MAX_LOG_READ)
                data = handle.read()
        except OSError:
            return []
        lines = data.decode("utf-8", "replace").splitlines()
    else:
        kept: collections.deque = collections.deque(maxlen=limit)
        try:
            for item in source:
                line = str(item)[:MAX_REDACT_INPUT]
                if line.strip():
                    kept.append(line)
        except (TypeError, ValueError):
            return list(kept)
        return list(kept)
    return [line for line in lines if line.strip()][-limit:]


def redact_config(config: object, *, home: str | None = None, _depth: int = 0,
                  _seen: frozenset = frozenset()) -> object:
    """Recursively redact credential keys and path/address values in settings.

    Bounded: depth, entries per container and key length are capped and
    self-referencing containers are cut, so hostile or corrupt settings cannot
    crash or bloat the export. Keys are redacted like values.
    """
    if isinstance(config, (dict, list, tuple)):
        if _depth >= MAX_CONFIG_DEPTH or id(config) in _seen:
            return "[truncated]"
        _seen = _seen | {id(config)}
    if isinstance(config, dict):
        result = {}
        for count, (key, value) in enumerate(config.items()):
            if count >= MAX_CONFIG_ITEMS:
                result["[truncated]"] = len(config) - MAX_CONFIG_ITEMS
                break
            raw = str(key)
            name = redact(raw[:MAX_KEY], home=home)
            if _SENSITIVE_KEY.search(raw):
                result[name] = "[redacted]"
            else:
                result[name] = redact_config(value, home=home, _depth=_depth + 1, _seen=_seen)
        return result
    if isinstance(config, (list, tuple)):
        items = [redact_config(item, home=home, _depth=_depth + 1, _seen=_seen)
                 for item in list(config)[:MAX_CONFIG_ITEMS]]
        if len(config) > MAX_CONFIG_ITEMS:
            items.append("[truncated]")
        return items
    if isinstance(config, str):
        return redact(config, home=home)
    if config is None or type(config) in (bool, int, float):
        return config
    return redact(repr(config)[:MAX_STRING], home=home)


def receiver_report(dlna_renderer=None, cast_device=None) -> dict:
    """Comparable receiver facts for device-compatibility reports (#275).

    Duck-typed over the DLNA ``Renderer`` and Cast ``Device`` objects; keeps
    only protocol, model and maker. Network addresses and names are left out.
    """
    if dlna_renderer is not None:
        return {"protocol": "dlna", "model": str(getattr(dlna_renderer, "model", "") or "")}
    if cast_device is not None:
        return {"protocol": "cast", "model": str(getattr(cast_device, "model", "") or ""),
                "manufacturer": str(getattr(cast_device, "manufacturer", "") or "")}
    return {}


def _clean_receiver(receiver: object, home: str) -> dict:
    """Allow-list, bound and redact receiver fields from any caller."""
    if not isinstance(receiver, dict):
        return {}
    clean: dict = {}
    protocol = receiver.get("protocol")
    if protocol in ("cast", "dlna"):
        clean["protocol"] = protocol
    for key in ("model", "manufacturer"):
        value = receiver.get(key)
        if isinstance(value, str) and value.strip():
            clean[key] = redact(value.strip()[:MAX_RECEIVER_FIELD], home=home)
    return clean


_ENTRY_START = re.compile(r"^(?:\d{4}-\d\d-\d\dT|\{)")


def error_code_counts(lines: list[str]) -> dict[str, int]:
    """Entries per stable error code; traceback continuation lines are skipped."""
    import error_log as _error_log
    return _error_log.group_by_code([ln for ln in lines if _ENTRY_START.match(ln)])


def background_job_site_counts(lines: list[str]) -> dict[str, int]:
    """Background-job failures per closed job label; continuation lines are skipped."""
    import error_log as _error_log
    return _error_log.group_by_site([ln for ln in lines if _ENTRY_START.match(ln)])


def _sqlite_file_bytes(path: Path, *, missing=None) -> int | None:
    """Stat only a regular file; never follow a final-component symlink."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return missing
    if not stat.S_ISREG(info.st_mode):
        raise OSError("not a regular database file")
    return info.st_size


def sqlite_storage(path: Path) -> dict:
    """Bounded read-only storage metadata, never a repair or integrity scan.

    File sizes are sampled separately from the SQLite transaction. A read-only
    WAL connection may participate in SQLite shared-memory bookkeeping.
    """
    result: dict = {"status": "unavailable", "main_bytes": None,
                    "wal_bytes": None, "journal_bytes": None,
                    "page_size": None, "page_count": None, "free_pages": None,
                    "free_bytes": None, "journal_mode": None, "schema_version": None}
    try:
        result["main_bytes"] = _sqlite_file_bytes(path)
        if result["main_bytes"] is None:
            result["status"] = "missing"
            return result
        for suffix, key in (("-wal", "wal_bytes"), ("-journal", "journal_bytes")):
            result[key] = _sqlite_file_bytes(path.with_name(path.name + suffix), missing=0)
        _sqlite_file_bytes(path.with_name(path.name + "-shm"))
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro",
                                    uri=True, timeout=0.05, isolation_level=None)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            facts = {name: db.execute("PRAGMA " + pragma).fetchone()[0]
                     for name, pragma in (("page_size", "page_size"), ("page_count", "page_count"),
                                          ("free_pages", "freelist_count"),
                                          ("journal_mode", "journal_mode"),
                                          ("schema_version", "user_version"))}
            db.rollback()
        if facts["journal_mode"] not in {"delete", "truncate", "persist", "wal", "memory", "off"}:
            facts["journal_mode"] = None
        facts["free_bytes"] = facts["free_pages"] * facts["page_size"]
        result.update(facts, status="available")
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        if store.is_sqlite_corruption(exc):
            result["status"] = "corrupt"
        elif ((isinstance(code, int) and code & 0xff in (5, 6))
              or (code is None and str(exc) in ("database is locked", "database table is locked"))):
            result["status"] = "busy"
    except (OSError, ValueError):
        pass  # never publish a path, raw exception or false zero
    return result


def sqlite_diagnostics(home: Path) -> dict:
    """Actual runtime capability and fixed customer database inventory."""
    capabilities: dict = {"fts5": None, "trigram": None}
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            for name, tokenizer in (("fts5", "unicode61"), ("trigram", "trigram")):
                try:
                    db.execute(f"CREATE VIRTUAL TABLE {name} USING fts5(text, tokenize='{tokenizer}')")
                    capabilities[name] = True
                except sqlite3.Error as exc:
                    # Only an explicit missing module/tokenizer proves unsupported.
                    if str(exc) in ("no such module: fts5", "no such tokenizer: trigram"):
                        capabilities[name] = False
    except sqlite3.Error:
        pass
    cache = paths.legacy_cache_dir(home)
    data = paths.data_dir(home)
    import sqlite_observe
    observed = sqlite_observe.metrics.snapshot()
    return {"runtime_version": sqlite3.sqlite_version, "capabilities": capabilities,
            # This process only: closed counters/latency buckets, no SQL, paths or errors.
            "process_metrics": observed if sqlite_observe.valid(observed) else None,
            "coverage": "default paths only; storage metadata, not integrity or latency proof",
            "databases": {
                "library": sqlite_storage(cache / "library_v2.sqlite3"),
                "replicas": sqlite_storage(cache / "replicas.sqlite3"),
                "media_knowledge": sqlite_storage(data / "media-knowledge" / "metadata.sqlite3"),
            }}


def collect(*, error_log=None, activity=None, config=None, home=None, server_log=None,
            receiver=None, reliability=None, receiver_learning=None, supervisor=None) -> dict:
    """Assemble the redacted diagnostic document over known-safe inputs."""
    from version import __version__, label
    from reliability_metrics import recent as recent_reliability
    import errors
    import shutdown_plan
    import startup_timeline
    import receiver_memory
    import media_activity

    home_value = str(home) if home is not None else str(paths.home())
    config_root = (Path(home_value) / ".config" / paths.APP_DIR if home is not None
                   else paths.config_dir())
    learning_path = (Path(receiver_learning) if receiver_learning is not None else
                     config_root / receiver_memory.STATE_NAME)
    error_lines = _tail(error_log, MAX_ERROR_LINES)
    payload: dict = {
        "smoothcast": {"version": __version__, "label": label()},
        "generated": int(time.time()),
        "python": platform.python_version(),
        "platform": redact(platform.platform(), home=home_value),
        "machine": platform.machine(),
        "tools": {},
        "sqlite": sqlite_diagnostics(Path(home_value)),
        "errors": [redact(line, home=home_value) for line in error_lines],
        # Counts per stable [code:X] tag; uncoded entries stay visible (#694).
        "error_groups": error_code_counts(error_lines),
        # Background-job failures per fixed job label (#5558).
        "background_job_sites": background_job_site_counts(error_lines),
        "activity": [redact(line, home=home_value)
                     for line in _tail(activity, MAX_ACTIVITY_LINES)],
        # HLS server errors (bad requests, bind failures, crashes), redacted.
        "server_log": [redact(line, home=home_value)
                       for line in _tail(server_log, MAX_SERVER_LINES)],
        "config": redact_config(config or {}, home=home_value),
        "receiver": _clean_receiver(receiver, home_value),
        # Aggregate only; never include UUIDs, addresses, codec hashes or media names.
        "receiver_learning": receiver_memory.ReceiverMemory(learning_path).summary(),
        "reliability": recent_reliability(reliability),
        # Deliberately excludes paths, media titles, receiver names and payloads.
        "command_traces": command_trace.recent(),
        # Why details or artwork are absent: fixed labels and counts only (#10755).
        "lookup_reasons": lookup_reason.summary(),
        # Process-local, coarse counters only; never include the host-only flow rows.
        "network_flows": media_activity.shared.flows.aggregate_summary(time.monotonic()),
        # Main-loop jank: stall count and p99 lag when the detector is wired (#442).
        "jank": jank_watchdog.diagnostics_summary(),
        # Milliseconds since SmoothCast code started: where the first second goes.
        "startup": startup_timeline.snapshot(),
        # Clean vs unclean previous exits and how long the last shutdown took (#465).
        "shutdown": shutdown_plan.ShutdownLedger().summary(),
        # Last error codes shown to the user, with clipped and redacted context (#207).
        "error_codes": [
            {**entry, **({"context": {k: redact(v, home=home_value)
                                      for k, v in entry["context"].items()}}
                         if isinstance(entry.get("context"), dict) and entry["context"] else {})}
            for entry in errors.recent() if isinstance(entry, dict)],
    }
    # Exhausted or STUCK supervised services must be visible (#2815); with no
    # explicit supervisor, fall back to every live one.
    try:
        import supervisor_health
        found = supervisor.snapshot() if supervisor is not None else supervisor_health.live_snapshot()
        if found is not None:
            payload["supervisor"] = found
    except Exception as exc:  # noqa: BLE001 - diagnostics must never fail on a probe
        payload["supervisor"] = {"error": type(exc).__name__}
    for name, args in (
        ("ffmpeg", ("-version",)), ("ffprobe", ("-version",)),
        ("ffplay", ("-version",)), ("catt", ("--version",)),
    ):
        version = tool_version(name, *args)
        payload["tools"][name] = redact(version, home=home_value) if version else "missing"
    return payload


def write_bundle(destination, payload: dict, *, max_bytes: int = MAX_BUNDLE_BYTES) -> Path:
    """Atomically write *payload* as owner-only JSON, refusing oversized output."""
    target = Path(destination)
    encoded = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True).encode("utf-8")
    if len(encoded) > max_bytes:
        raise DiagnosticError(f"Diagnostic bundle exceeds the {max_bytes}-byte limit")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        store.replace_bytes(target, encoded)
    except OSError as exc:
        raise DiagnosticError(f"Could not write diagnostic bundle: {exc}") from exc
    return target


def default_error_log_path() -> Path:
    return paths.config_dir() / "errors.log"


def default_server_log_path() -> Path:
    return paths.cache_dir() / "server.log"


def default_path(*, directory=None, now: float | None = None) -> Path:
    base = Path(directory) if directory else paths.config_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
    return base / f"diagnostics-{stamp}.json"


def export(*, destination=None, error_log=None, activity=None, config=None,
           home=None, server_log=None, receiver=None, reliability=None,
           receiver_learning=None) -> Path:
    """Collect and write a bounded, redacted bundle; return the written path."""
    if error_log is None:
        error_log = default_error_log_path()
    if server_log is None:
        server_log = default_server_log_path()
    payload = collect(error_log=error_log, activity=activity, config=config, home=home,
                      server_log=server_log, receiver=receiver, reliability=reliability,
                      receiver_learning=receiver_learning)
    return write_bundle(destination or default_path(), payload)


def main(argv: list[str] | None = None) -> int:
    """CLI entry: ``smoothcast --diagnostics [PATH]`` (GTK-free)."""
    args = list(sys.argv[1:] if argv is None else argv)
    destination = Path(args[0]).expanduser() if args and not args[0].startswith("-") else None
    try:
        path = export(destination=destination)
    except DiagnosticError as exc:
        print(f"SmoothCast diagnostics: {exc}", file=sys.stderr)
        return 1
    print(f"SmoothCast diagnostic bundle written to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
