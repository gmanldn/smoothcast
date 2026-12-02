"""Host-only playback preferences for the web Settings pane (#2094).

The desktop Playback menu offers a speed list and a sleep timer. The browser
gets the same two controls for the host session only: the choices are validated
here and then applied by the app owner through the desktop's own methods.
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
}


class PlaybackChoiceError(ValueError):
    """A refused request; the message is authored copy safe to show the host."""


def state(cfg: dict) -> dict:
    import time
    deadline = float(cfg.get("sleep_timer_deadline") or 0.0)
    left = max(0, int((deadline - time.time()) // 60) + 1) if deadline > time.time() else 0
    import bookmarks
    saved = [{"index": i, "name": item["name"], "media": item["media"], "position": item["position"]}
             for i, item in enumerate(bookmarks.clean(cfg.get("bookmarks")))]
    import pathlib
    favourites = [pathlib.Path(p).name for p in (cfg.get("favourites") or []) if isinstance(p, str)]
    return {"favourites": favourites, "bookmarks": saved, "speeds": list(SPEEDS), "speed": float(cfg.get("playback_speed") or 1.0),
            "sleep_choices": list(SLEEP_MINUTES), "sleep_minutes_left": left}


def apply(w, payload: dict) -> dict:
    """Run one playback operation on the app owner; returns the new state."""
    from portal_errors import PortalRequestError
    current = getattr(w, "_portal", None)
    key = payload.get("_portal_auth_key")
    if current is None or key is None or not current.server.session_key_is_host(key):
        raise PortalRequestError(403, "Only the host computer can change playback settings")
    op = payload.get("op")
    try:
        if op == "state":
            pass
        elif op == "speed_set":
            value = payload.get("speed")
            if type(value) not in (int, float) or not 0.05 <= value <= 40:
                raise PlaybackChoiceError("Choose a speed between 0.05x and 40x.")
            w._set_speed(float(value))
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
        elif op in OWNER_CALLS:
            getattr(w, OWNER_CALLS[op])()
        elif op == "bookmark_clear":
            w.cfg["bookmarks"] = []
            _save(w)
        else:
            raise PlaybackChoiceError("Unknown playback action.")
    except PlaybackChoiceError as exc:
        raise PortalRequestError(400, str(exc)) from exc
    return state(w.cfg)


def _save(w) -> None:
    from cast_widgets import save_config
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
            w.cfg["bookmarks"] = bookmarks.add(w.cfg.get("bookmarks"), digest, name,
                                               pathlib.Path(path).name, float(position), time.time())
        except ValueError as exc:
            raise PlaybackChoiceError("Enter a bookmark name and use a valid playback position.") from exc
        _save(w)
        return
    item = bookmarks.at(w.cfg.get("bookmarks"), payload.get("index"))
    if item is None:
        raise PlaybackChoiceError("That bookmark no longer exists.")
    if item["fingerprint"] != digest:
        raise PlaybackChoiceError(f"This bookmark belongs to {item['media']}; open that file first.")
    w.seek_to(item["position"])
