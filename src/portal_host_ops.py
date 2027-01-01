"""GTK-free host operations behind the portal's window-bound commands (#2007).

``cast_portal._portal_handle`` used to run these on the GTK window. Each
operation now takes the config, a ``save`` callable and a small effects port,
so a headless owner (``sc_core_daemon``) serves the same operation with the
no-op ``NO_EFFECTS`` while the desktop window supplies an adapter that touches
widgets. Nothing here imports ``gi``.
"""
from __future__ import annotations

import hashlib
from typing import Callable, Protocol

from portal_errors import PortalRequestError
import settings_catalog
import dialogue_compressor
import parametric_eq

HOST_ONLY_SETTINGS = "Only the host computer can change these settings"


class HostSettingsEffects(Protocol):
    """Presentation side effects of a host setting; headless owners have none."""

    def color_scheme(self, value: object) -> None: ...
    def auto_theme(self) -> None: ...
    def accent(self, value: object) -> None: ...
    def density(self, value: object) -> None: ...
    def widget(self, key: str, value: object) -> None: ...
    def saved(self) -> None: ...


class _NoEffects:
    """A headless owner has no widgets, theme or preferences window to update."""

    def color_scheme(self, value: object) -> None: ...
    def auto_theme(self) -> None: ...
    def accent(self, value: object) -> None: ...
    def density(self, value: object) -> None: ...
    def widget(self, key: str, value: object) -> None: ...
    def saved(self) -> None: ...


NO_EFFECTS: HostSettingsEffects = _NoEffects()


def require_host(server: object, session_key: object, message: str) -> None:
    """Raise 403 unless *session_key* is the host computer's session."""
    check = getattr(server, "session_key_is_host", None)
    if server is None or session_key is None or check is None or not check(session_key):
        raise PortalRequestError(403, message)


def authorise_settings(server: object, session_key: object, operation: str,
                       payload: dict) -> frozenset[str] | None:
    """None for the host. A guest with a live room:write session may write one audio control
    and nothing else; the result then names the only keys the reply may carry back to them."""
    check = getattr(server, "session_key_is_host", None)
    may_write = getattr(server, "session_key_has_capability", None)
    if (operation == "settings_update" and session_key is not None and check is not None
            and may_write is not None and not check(session_key)
            and may_write(session_key, "room:write") and "settings" not in payload
            and isinstance(payload.get("key"), str) and payload["key"] in settings_catalog.AUDIO_KEYS):
        return settings_catalog.AUDIO_KEYS
    require_host(server, session_key, HOST_ONLY_SETTINGS)
    return None


def settings_read(cfg: dict) -> dict[str, object]:
    return settings_catalog.host_setting_values(cfg)


def settings_shared_read(cfg: dict) -> dict[str, object]:
    """Shared media and appearance values only; admin keys never leave the host route (#7615)."""
    values = settings_catalog.host_setting_values(cfg)
    return {key: values[key] for key in values if key in settings_catalog.SHARED_MEDIA_KEYS}


def _restore_compressor(cfg: dict, snapshot: dict, *, save: Callable[[dict], object],
                        effects: HostSettingsEffects) -> dict[str, object]:
    """One validated snapshot, one save; reject a stale restore without mutation."""
    current = settings_catalog.host_setting_values(cfg)
    expected = snapshot["expected"]
    keys = {name: dialogue_compressor.config_key(name) for name in dialogue_compressor.RANGES}
    if (current["compressor_preset"] != expected["preset"]
            or any(current[key] != expected["parameters"][name] for name, key in keys.items())):
        raise PortalRequestError(409, "Compressor settings changed; refresh them before restoring a snapshot")
    if current["audio"] != "dialogue":
        raise PortalRequestError(409, "Select the Dialogue profile before restoring a compressor snapshot")
    updates = {key: snapshot["parameters"][name] for name, key in keys.items()}
    updates["compressor_preset"] = dialogue_compressor.CUSTOM
    candidate = {**cfg, **updates}
    save(candidate)
    cfg.update(updates)
    for key, value in updates.items():
        effects.widget(key, value)
    effects.saved()
    return settings_catalog.host_setting_values(cfg)


def _restore_eq(cfg: dict, snapshot: dict, *, save: Callable[[dict], object],
                effects: HostSettingsEffects) -> dict[str, object]:
    """Restore the complete EQ state in one save, or reject a stale snapshot."""
    current = settings_catalog.host_setting_values(cfg)
    expected = snapshot["expected"]
    if (current["eq_preset"] != expected["preset"]
            or current["eq_bands"] != parametric_eq.format_bands(expected["bands"])
            or current["eq_bypass"] != expected["bypass"]):
        raise PortalRequestError(409, "EQ settings changed; refresh them before restoring a snapshot")
    state = snapshot["state"]
    updates = {"eq_preset": state["preset"], "eq_bands": state["bands"], "eq_bypass": state["bypass"]}
    candidate = {**cfg, **updates}
    save(candidate)
    cfg.update(updates)
    for key, value in updates.items():
        effects.widget(key, value)
    effects.saved()
    return settings_catalog.host_setting_values(cfg)


def settings_update(cfg: dict, payload: dict, *, save: Callable[[dict], object],
                    effects: HostSettingsEffects = NO_EFFECTS) -> dict[str, object]:
    """Validate and persist an allowlisted setting or a complete audio snapshot."""
    if "settings" in payload:
        return settings_update_project_choices(
            cfg, payload.get("settings"), save=save, effects=effects)
    try:
        key, value = settings_catalog.validate_host_setting(
            payload.get("key"), payload.get("value"))
    except settings_catalog.HostSettingError as exc:
        raise PortalRequestError(400, exc.message) from exc
    if key == "compressor_preset" and isinstance(value, dict):
        return _restore_compressor(cfg, value, save=save, effects=effects)
    if key == "eq_preset" and isinstance(value, dict):
        return _restore_eq(cfg, value, save=save, effects=effects)
    cfg[key] = value
    if key == "portal_port":
        cfg["portal_port_custom"] = value != 0
    if key == "color_scheme":
        # A fixed scheme ends time-of-day switching, as in desktop Preferences.
        cfg["auto_theme"] = False
        effects.color_scheme(value)
    elif key == "auto_theme":
        effects.auto_theme()
    elif key == "accent":
        effects.accent(value)
    elif key == "density":
        effects.density(value)
    if key == "eq_bands" and value:
        cfg["eq_preset"] = "custom"  # edited bands are the custom curve
    if key in ("strip_bass", "strip_mid", "strip_top", "strip_trim") and value != 0:
        cfg["strip_mode"] = "manual"  # outside manual the tone filters are bypassed
        effects.widget("strip_mode", "manual")
    if key == "quality":
        cfg["quality_auto"] = False  # a chosen quality ends automatic selection
    effects.widget(key, value)
    save(cfg)
    effects.saved()
    return settings_catalog.host_setting_values(cfg)


def settings_update_project_choices(cfg: dict, value: object, *,
                                    save: Callable[[dict], object],
                                    effects: HostSettingsEffects = NO_EFFECTS
                                    ) -> dict[str, object]:
    """Validate and persist a project Audio/Captions snapshot in one write."""
    if not isinstance(value, dict) or set(value) != {"mix", "subtitle"}:
        raise PortalRequestError(400, "Project choices must include mix and subtitle objects")
    updates: dict[str, object] = {}
    groups = {"mix": "Audio", "subtitle": "Captions"}
    for section, group in groups.items():
        entries = value[section]
        if not isinstance(entries, dict):
            raise PortalRequestError(400, "Project choices must be objects")
        for key, raw in entries.items():
            descriptor = settings_catalog.HOST_CONTROLS.get(key) if isinstance(key, str) else None
            # What the host decided for the computer, such as keeping transcripts, no project changes.
            if (descriptor is None or descriptor["group"] != group
                    or key in settings_catalog.HOST_ADMIN_KEYS):
                raise PortalRequestError(400, "Project contains an unsupported setting")
            try:
                checked_key, checked = settings_catalog.validate_host_setting(key, raw)
            except settings_catalog.HostSettingError as exc:
                raise PortalRequestError(400, exc.message) from exc
            updates[checked_key] = checked

    candidate = {**cfg, **updates}
    try:
        save(candidate)
    except OSError as exc:
        raise PortalRequestError(503, "Project choices could not be saved") from exc
    cfg.update(updates)
    for key, setting in updates.items():
        effects.widget(key, setting)
    effects.saved()
    return settings_catalog.host_setting_values(cfg)


HOST_ONLY_RENAME = "Only the host computer can rename this room"


def rename_room(cfg: dict, value: object, *, save: Callable[[dict], object],
                changed: Callable[[], object] = lambda: None) -> str:
    """Rename the room in config; *changed* runs only when the name differs."""
    from portal_room import clean_room_name
    from settings import RoomSettings

    name = clean_room_name(value)
    if RoomSettings.from_config(cfg).name != name:
        cfg["room_name"] = name
        save(cfg)
        changed()
    return name


def room_rename(cfg: dict, payload: dict, *, save: Callable[[dict], object],
                changed: Callable[[], object] = lambda: None) -> dict[str, str]:
    """The ``room_rename`` portal operation (host authorisation is the caller's)."""
    return {"name": rename_room(cfg, payload.get("name"), save=save, changed=changed)}


def set_music_autogain(cfg: dict, value: bool, *, save: Callable[[dict], object]) -> str:
    cfg["music_autogain"] = value
    save(cfg)
    return "Music autogain enabled." if value else "Music autogain disabled."


def music_autogain(cfg: dict, payload: dict, *, save: Callable[[dict], object]) -> str:
    """The ``music_autogain`` portal operation: a strict boolean, persisted."""
    value = payload.get("value")
    if type(value) is not bool:
        raise PortalRequestError(400, "Music autogain must be on or off")
    return set_music_autogain(cfg, value, save=save)


NO_RECEIVER = "No reachable TV or speaker. Ask the host to select one."


def upload_target(cfg: dict, *, receiver: str, host: object, state: object,
                  has_info: bool, active: bool) -> dict:
    """Identify the receiver an upload would cast to; reads only, no network I/O.

    A unique discovery route is enough to offer confirmation while the first
    playback poll runs. A manual IP has no discovery proof. The caller (the
    window, or a headless owner's receiver) supplies the observed receiver state.
    """
    from settings import TargetSettings

    targets = TargetSettings.from_config(cfg)
    manual = receiver in targets.cast_targets
    if not receiver or not host or state == "OFFLINE" or (manual and not has_info):
        raise PortalRequestError(409, NO_RECEIVER)
    identity = "\\0".join((receiver, str(host), targets.device_uuid))
    return {"receiver": receiver, "target_id": hashlib.sha256(identity.encode()).hexdigest(),
            "active": bool(active)}
