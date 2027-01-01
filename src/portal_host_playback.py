"""Playback preferences for the web Settings pane (#2094, guests #10007).

The browser gets the desktop Playback menu's controls. Speed, the sleep timer,
bookmarks and shuffle are shared with guests; everything else is for the host.
Choices are validated here and applied by the app owner.
"""
from __future__ import annotations

SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
SLEEP_MINUTES = (0, 15, 30, 45, 60)


# Desktop menu items the browser can trigger: op -> the window method the menu itself calls.
OWNER_CALLS = {
    "recents_clear": "_clear_recents",
    "favourites_clear": "_clear_favourites",
    "favourite_toggle": "_toggle_favourite",
    "history_clear": "_clear_watch_history",
    "queue_shuffle": "_shuffle_queue",
    "receiver_pin_toggle": "_toggle_device_favourite",
    "screenshot": "_screenshot",
}

# Shared with every joined guest (owner 2026-12-27). Anything not listed is host-only:
# files on the host, other people's history, clearing and saving.
GUEST_OPS = frozenset({"state", "queue_shuffle", "speed_set", "sleep_set",
                       "bookmark_target", "bookmark_add", "bookmark_open"})


def _value(cfg: dict, key: str):
    return cfg.get(key)


MAX_SKIPPED = 100_000


class PlaybackChoiceError(ValueError):
    """A refused request; the message is authored copy safe to show the host."""

    @property
    def message(self) -> str:
        return self.args[0] if self.args else ""


def state(cfg: dict) -> dict:
    import time
    deadline = float(_value(cfg, "sleep_timer_deadline") or 0.0)
    left = max(0, int((deadline - time.time()) // 60) + 1) if deadline > time.time() else 0
    import bookmarks
    saved = [{"index": i, "name": item["name"], "media": item["media"], "position": item["position"]}
             for i, item in enumerate(bookmarks.clean(_value(cfg, "bookmarks")))]
    import pathlib
    favourites = [pathlib.Path(p).name for p in (_value(cfg, "favourites") or []) if isinstance(p, str)]
    recents = [pathlib.Path(p).name for p in (_value(cfg, "recents") or []) if isinstance(p, str)]
    return {"recents": recents, "favourites": favourites, "bookmarks": saved, "speeds": list(SPEEDS), "speed": float(_value(cfg, "playback_speed") or 1.0),
            "sleep_choices": list(SLEEP_MINUTES), "sleep_minutes_left": left}


def apply(w, payload: dict) -> dict:
    """Run one playback operation on the app owner; returns the new state.

    A guest never sees the host's recent or favourite files.
    """
    from portal_errors import PortalRequestError
    current = getattr(w, "_portal", None)
    key = payload.get("_portal_auth_key")
    if current is None or key is None:
        raise PortalRequestError(403, "Join the room to change playback settings")
    host = current.server.session_key_is_host(key)
    op = payload.get("op")
    if not host and not (isinstance(op, str) and op in GUEST_OPS):
        raise PortalRequestError(403, "Only the host computer can do that")
    if not isinstance(op, str):
        raise PortalRequestError(400, "Unknown playback action.")
    result = _run(w, op, payload)
    if not host:
        result.update(recents=[], favourites=[])
    return result


def _run(w, op: str, payload: dict) -> dict:
    from portal_errors import PortalRequestError
    try:
        if op == "state":
            pass
        elif op == "speed_set":
            value = payload.get("speed")
            if type(value) not in (int, float) or not 0.05 <= value <= 40:
                raise PlaybackChoiceError("Choose a speed between 0.05x and 40x.")
            w._set_speed(float(value))
            if getattr(w, "speed_applies_live", True) is False:
                # No faked readiness: a windowless host only saves the speed for the next cast.
                return {**state(w.cfg), "speed_applied": "next_session",
                        "speed_note": "Saved. This speed applies to the next cast, not the current one."}
        elif op == "sleep_set":
            minutes = payload.get("minutes")
            if type(minutes) is not int or minutes not in SLEEP_MINUTES:
                raise PlaybackChoiceError("Choose Off, 15, 30, 45 or 60 minutes.")
            w._sleep_timer(minutes)
        elif op == "bookmark_target":
            path, position = w._bookmark_current()
            if not path or position is None:
                raise PlaybackChoiceError("Open or play a local video before using bookmarks.")
            return {**state(w.cfg), "target": {"path": str(path), "position": max(0.0, float(position))}}
        elif op in {"bookmark_add", "bookmark_open"}:
            _bookmark_change(w, op, payload)
        elif op == "playlist_load":
            items = payload.get("items")
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
                raise PlaybackChoiceError("Choose a playlist from the list.")
            additions = [item for item in items if item not in w.queue]
            if additions:
                w._enqueue(additions)
            result = state(w.cfg)
            skipped = payload.get("skipped")  # advisory display count from the client: never trust its type
            if type(skipped) is not int or not 0 <= skipped <= MAX_SKIPPED:
                skipped = 0
            result["playlist"] = {"added": len(additions), "skipped": skipped}
            return result
        elif op == "playlist_save":
            result = state(w.cfg)
            result["playlist"] = {"saved": _save_playlist(w, payload.get("folder"), payload.get("name"))}
            return result
        elif op == "recent_open":
            index = payload.get("index")
            recents = _value(w.cfg, "recents") or []
            if type(index) is not int or not 0 <= index < len(recents):
                raise PlaybackChoiceError("That recent file is no longer in the list.")
            w.open_recent(index)
        elif op == "benchmark_input":
            media = getattr(w, "media", None)
            fps = getattr(media, "fps", 0) if media is not None else 0
            result = state(w.cfg)
            result["fps"] = float(fps) if type(fps) in (int, float) and 0 < fps <= 240 else 30.0
            return result
        elif op == "report_link":
            import issue_report
            import version
            result = state(w.cfg)
            result["report_url"] = issue_report.report_url(version.label())
            return result
        elif op in OWNER_CALLS:
            getattr(w, OWNER_CALLS[op])()
        elif op == "bookmark_clear":
            w.cfg["bookmarks"] = []
            _save(w)
        else:
            raise PlaybackChoiceError("Unknown playback action.")
    except PlaybackChoiceError as exc:
        raise PortalRequestError(400, exc.message) from exc
    return state(w.cfg)


def _save(w) -> None:
    from config_persistence import save_config
    save_config(w.cfg)
    button = getattr(w, "menu_button", None)
    if button is not None:
        button.set_menu_model(w._build_menu())


def _bookmark_change(w, op: str, payload: dict) -> None:
    """Add or open a bookmark once the handler has hashed the film off the owner thread."""
    import pathlib
    import time

    import bookmarks
    digest, path = payload.get("digest"), payload.get("path")
    if not isinstance(digest, str) or not bookmarks.HASH_RE.match(digest) or not isinstance(path, str):
        raise PlaybackChoiceError("Could not identify this film for the bookmark.")
    active, _ = w._bookmark_current()
    if str(active) != path:
        raise PlaybackChoiceError("Playback changed; try the bookmark again.")
    if op == "bookmark_add":
        position = payload.get("position")
        name = payload.get("name")
        if type(position) not in (int, float) or not isinstance(name, str):
            raise PlaybackChoiceError("Enter a bookmark name and use a valid playback position.")
        try:
            w.cfg["bookmarks"] = bookmarks.add(_value(w.cfg, "bookmarks"), digest, name,
                                               pathlib.Path(path).name, position, time.time())  # bookmarks validates; float() overflows on huge ints
        except ValueError as exc:
            raise PlaybackChoiceError("Enter a bookmark name and use a valid playback position.") from exc
        _save(w)
        return
    item = bookmarks.at(_value(w.cfg, "bookmarks"), payload.get("index"))
    if item is None:
        raise PlaybackChoiceError("That bookmark no longer exists.")
    if item["fingerprint"] != digest:
        raise PlaybackChoiceError(f"This bookmark belongs to {item['media']}; open that file first.")
    w.seek_to(item["position"])


def _save_playlist(w, folder: object, name: object) -> str:
    """Write the queue as an .m3u under an allowed folder; never replaces an existing file."""
    import playlist_control
    import portal_host_folders
    import server_films
    items = [item for item in w.queue if server_films.parts(item) is None]
    if not items:
        raise PlaybackChoiceError("A playlist cannot hold films from the home's media server." if w.queue
                                  else "The queue is empty.")
    if (not isinstance(name, str) or not name or len(name) > 120 or "/" in name or "\\" in name
            or "\0" in name or name.startswith(".")):
        raise PlaybackChoiceError("Use a plain file name such as smoothcast_playlist.m3u.")
    if not name.lower().endswith((".m3u", ".m3u8")):
        name += ".m3u"
    try:
        base = portal_host_folders.resolve_allowed(folder)
    except portal_host_folders.FolderError as exc:
        raise PlaybackChoiceError(str(exc)) from exc
    target = base / name
    if target.exists():
        raise PlaybackChoiceError(f"{name} already exists there; choose another name.")
    try:
        playlist_control.save_playlist(target, items)
    except playlist_control.PlaylistError as exc:
        raise PlaybackChoiceError(str(exc)) from exc
    except OSError as exc:
        raise PlaybackChoiceError(f"Could not save the playlist ({exc.strerror or 'denied'}).") from exc
    return name
