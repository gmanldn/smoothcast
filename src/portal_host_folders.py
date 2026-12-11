"""Host-only folder settings for the web Settings pane (#2094).

The desktop Preferences window edits library folders, subtitle search folders,
the screenshot destination and the buffering/upload storage folder with native
folder dialogs. The browser gets the same edits through a server-side directory
browser that is limited to the user's home folder and the usual mount points,
lists directories only, never follows a link out of those roots, and answers
the host session only. Every path is re-validated by the same functions the
desktop uses before it is saved.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import error_log
import library_folders
import paths
import subtitle_search

MAX_ENTRIES = 300
MAX_PATH = 1024
_MOUNT_ROOTS = ("/media", "/mnt", "/run/media", "/Volumes", "/srv")


class FolderError(ValueError):
    """A refused folder request; the message is authored copy safe to show the host."""

    @property
    def message(self) -> str:
        return self.args[0] if self.args else ""


def roots() -> list[Path]:
    """Browsable roots: the home folder, mounted media and (on Windows) existing drives."""
    found = [Path(os.path.realpath(paths.home()))]
    for name in _MOUNT_ROOTS:
        root = Path(name)
        if root.is_dir():
            found.append(Path(os.path.realpath(root)))
    if os.name == "nt":
        found += [Path(f"{letter}:\\") for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ"
                  if Path(f"{letter}:\\").exists()]
    return found


def _real(requested: str, message: str) -> Path:
    """realpath() that turns unencodable names (lone surrogates) into a refusal, not a 500."""
    try:
        return Path(os.path.realpath(requested))
    except (OSError, ValueError):
        raise FolderError(message) from None


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def resolve_allowed(requested: object) -> Path:
    """Resolve *requested* to a real directory under a browsable root, or refuse."""
    if not isinstance(requested, str) or not requested or len(requested) > MAX_PATH or "\0" in requested:
        raise FolderError("Choose a folder from the list.")
    if not os.path.isabs(requested):
        raise FolderError("Choose a folder from the list.")
    real = _real(requested, "Choose a folder from the list.")
    if not real.is_dir() or not any(_inside(real, root) for root in roots()):
        raise FolderError("That folder is outside the places SmoothCast can browse.")
    return real


PLAYLIST_EXTS = {".m3u", ".m3u8"}


def _file_exts(kind: object) -> set[str]:
    import streamer
    return PLAYLIST_EXTS if kind == "playlist" else streamer.SUBTITLE_EXTS


def resolve_playlist_file(requested: object) -> Path:
    """Resolve *requested* to an existing playlist under a browsable root, or refuse."""
    if not isinstance(requested, str) or not requested or len(requested) > MAX_PATH or "\0" in requested \
            or not os.path.isabs(requested):
        raise FolderError("Choose a playlist from the list.")
    real = _real(requested, "Choose an existing .m3u or .m3u8 playlist.")
    if real.suffix.lower() not in PLAYLIST_EXTS or not real.is_file() \
            or not any(_inside(real, root) for root in roots()):
        raise FolderError("Choose an existing .m3u or .m3u8 playlist.")
    return real


def resolve_subtitle_file(requested: object) -> Path:
    """Resolve *requested* to an existing subtitle file under a browsable root, or refuse."""
    import streamer
    if not isinstance(requested, str) or not requested or len(requested) > MAX_PATH or "\0" in requested \
            or not os.path.isabs(requested):
        raise FolderError("Choose a subtitle file from the list.")
    real = _real(requested, "Choose an existing .srt, .vtt, .ttml, .ass or .ssa file.")
    if real.suffix.lower() not in streamer.SUBTITLE_EXTS or not real.is_file() \
            or not any(_inside(real, root) for root in roots()):
        raise FolderError("Choose an existing .srt, .vtt, .ttml, .ass or .ssa file.")
    return real


def browse(requested: object = None, files: object = False) -> dict:
    """List sub-folders of *requested* (the home folder by default).

    ``files`` is ``True``/``"subtitle"`` to list subtitle files too, or ``"playlist"`` to list
    .m3u/.m3u8 playlists, so the host can pick one.
    """
    exts = _file_exts(files)
    base = resolve_allowed(requested) if requested else roots()[0]
    entries = []
    subtitles = []
    try:
        names = sorted(os.listdir(base), key=str.casefold)
    except OSError as exc:
        raise FolderError(f"That folder cannot be read ({exc.strerror or 'denied'}).") from exc
    for name in names:
        if name.startswith("."):
            continue
        child = base / name
        try:
            real = Path(os.path.realpath(child))
            if not any(_inside(real, root) for root in roots()):
                continue
            if files and child.is_file() and real.suffix.lower() in exts:
                if len(subtitles) < MAX_ENTRIES:
                    subtitles.append({"name": name, "path": str(real)})
                continue
            if not child.is_dir():
                continue
        except OSError:
            continue
        entries.append({"name": name, "path": str(real)})
        if len(entries) >= MAX_ENTRIES:
            break
    parent = base.parent
    can_up = parent != base and any(_inside(parent, root) for root in roots())
    return {"path": str(base), "name": base.name or str(base),
            "parent": str(parent) if can_up else None,
            "roots": [{"name": root.name or str(root), "path": str(root)} for root in roots()],
            "folders": entries, "files": subtitles,
            "truncated": len(entries) >= MAX_ENTRIES or len(subtitles) >= MAX_ENTRIES}


def _value(cfg: dict, key: str):
    return cfg.get(key)


def _app_root() -> Path:
    return Path(__file__).resolve().parent.parent


# #5579: the shared-library indexer's start/re-point outcome, shown in the Folders panel so a
# room with no library says why. A fixed message only: no exception text or paths.
_INDEXER_FAILED = False
INDEXER_MESSAGE = ("The shared library could not be indexed, so search is empty. "
                   "Check the folders, then restart SmoothCast to try again.")


def report_indexer(failed: bool) -> None:
    """Record whether the last indexer start or re-point failed (latest outcome wins)."""
    global _INDEXER_FAILED
    _INDEXER_FAILED = bool(failed)


def state(cfg: dict) -> dict:
    """Current folder settings for the host UI."""
    import storage_folder
    configured = storage_folder.configured(_app_root())
    import settings
    screenshot = settings.CaptureSettings.from_config(cfg).screenshot_dir
    screenshot_path = Path(screenshot).expanduser() if screenshot else paths.home() / "Pictures"
    return {
        "library": [{"id": f.id, "label": f.label, "kind": f.kind, "shared": f.shared, "path": f.path}
                    for f in library_folders.load(cfg)],
        "library_kinds": list(library_folders.KINDS),
        "indexer": {"failed": _INDEXER_FAILED, "message": INDEXER_MESSAGE if _INDEXER_FAILED else ""},
        "subtitle": subtitle_search.clean_folders(_value(cfg, "subtitle_search_folders")),
        "subtitle_file": (_value(cfg, "subs_path") or "") if _value(cfg, "subs") == "pick" else "",
        "screenshot": {"custom": bool(screenshot), "path": str(screenshot_path)},
        "storage": {"custom": configured is not None,
                    "path": str(configured if configured is not None else paths.cache_dir())},
    }


class _Repoint:
    """Latest-wins, serialized indexer re-point off the reply path (#3466, #3756).

    First attach imports the sqlite/search stack and starts the indexer; on the
    owner thread that outlasted the 4 s command wait and showed a false 503.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: tuple | None = None
        self._running = False

    def submit(self, notify, folders, *, spawn=None) -> None:
        with self._lock:
            self._pending = (notify, folders)
            if self._running:
                return
            self._running = True
        (spawn or self._spawn)(self._drain)

    @staticmethod
    def _spawn(target) -> None:
        import task_runtime
        runtime, owner = task_runtime.shared(), target.__self__
        # One drain at a time (_running), on the bounded shared "disk" pool with a deadline; a
        # drain that never starts (closed runtime, expired deadline) frees the slot.
        if runtime.submit("disk", runtime.scope(deadline=300.0), lambda _scope: target(),
                          lambda _r, error: error and owner._abandon(error)) is None:
            owner._abandon(RuntimeError("task runtime is closed"))

    def _abandon(self, error: BaseException) -> None:
        with self._lock:
            self._pending, self._running = None, False
        report_indexer(True)
        error_log.log(f"Library indexer re-point did not run: {error}", code="runtime.background_job_failed")

    def _drain(self) -> None:
        while True:
            with self._lock:
                job, self._pending = self._pending, None
                if job is None:
                    self._running = False
                    return
            try:
                job[0](job[1])
                report_indexer(False)
            except Exception:  # noqa: BLE001 - re-point failure is logged; the saved folders stay
                report_indexer(True)
                error_log.log("Library indexer re-point failed after a folder change",
                              exc_info=True, code="runtime.background_job_failed")


_repoint = _Repoint()


def _save_library(w, folders) -> None:
    from config_persistence import save_config
    w.cfg["library_folders"] = library_folders.to_config(folders)
    save_config(w.cfg)
    notify = getattr(w, "on_library_folders_changed", None)
    if callable(notify):
        _repoint.submit(notify, folders)


def _same_folder(existing, path) -> bool:
    real = os.path.realpath(str(path))
    return any(os.path.realpath(f.path) == real for f in existing)


def apply(w, payload: dict) -> dict:
    """Run one folder operation on the app owner; returns the new folder state."""
    import storage_folder
    from config_persistence import save_config
    current = getattr(w, "_portal", None)
    key = payload.get("_portal_auth_key")
    if current is None or key is None or not current.server.session_key_is_host(key):
        from portal_errors import PortalRequestError
        raise PortalRequestError(403, "Only the host computer can change folders")
    op = payload.get("op")
    try:
        existing = library_folders.load(w.cfg)
        if op == "state":
            pass
        elif op == "library_add":
            path = resolve_allowed(payload.get("path"))
            folders, error = library_folders.add(
                existing, str(path), str(payload.get("label") or ""),
                str(payload.get("kind") or "auto"), payload.get("shared") is not False)
            if error and _same_folder(existing, path):
                error = None  # retry of an applied add: already added is success
                folders = existing
            if error:
                raise FolderError(error)
            if folders is not existing:
                _save_library(w, folders)
        elif op in {"library_update", "library_remove"}:
            folder_id = payload.get("id")
            if not any(f.id == folder_id for f in existing):
                raise FolderError("That library folder no longer exists.")
            if op == "library_remove":
                _save_library(w, library_folders.remove(existing, folder_id))
            else:
                changes = {k: payload[k] for k in ("label", "kind", "shared") if k in payload}
                if "shared" in changes and type(changes["shared"]) is not bool:
                    raise FolderError("Sharing must be on or off.")
                _save_library(w, library_folders.update(existing, folder_id, **changes))
        elif op == "subtitle_add":
            path = resolve_allowed(payload.get("path"))
            w.cfg["subtitle_search_folders"] = subtitle_search.clean_folders(
                [*(_value(w.cfg, "subtitle_search_folders") or []), str(path)])
            save_config(w.cfg)
        elif op == "subtitle_remove":
            target = payload.get("path")
            w.cfg["subtitle_search_folders"] = [
                f for f in subtitle_search.clean_folders(_value(w.cfg, "subtitle_search_folders"))
                if f != target]
            save_config(w.cfg)
        elif op == "subtitle_file":
            w.cfg["subs"] = "pick"
            w.cfg["subs_path"] = str(resolve_subtitle_file(payload.get("path")))
            save_config(w.cfg)
        elif op == "subtitle_file_clear":
            w.cfg["subs"] = "auto"
            w.cfg.pop("subs_path", None)
            save_config(w.cfg)
        elif op == "storage_set":
            choice = storage_folder.choose(resolve_allowed(payload.get("path")), app_root=_app_root())
            if not choice.ok:
                raise FolderError(choice.reason)
            w.cfg[storage_folder.CONFIG_KEY] = str(choice.folder.parent)
            save_config(w.cfg)
        elif op == "storage_reset":
            w.cfg.pop(storage_folder.CONFIG_KEY, None)
            save_config(w.cfg)
        elif op == "screenshot_set":
            w.cfg["screenshot_dir"] = str(resolve_allowed(payload.get("path")))
            save_config(w.cfg)
        elif op == "screenshot_reset":
            w.cfg.pop("screenshot_dir", None)
            save_config(w.cfg)
        else:
            raise FolderError("Unknown folder action.")
    except FolderError as exc:
        from portal_errors import PortalRequestError
        raise PortalRequestError(400, exc.message) from exc
    return state(w.cfg)
