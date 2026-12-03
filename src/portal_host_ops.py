"""GTK-free host operations behind the portal's window-bound commands (#2007).

``cast_portal._portal_handle`` used to run these on the GTK window. Each
operation now takes the config, a ``save`` callable and a small effects port,
so a headless owner (``sc_core_daemon``) serves the same operation with the
no-op ``NO_EFFECTS`` while the desktop window supplies an adapter that touches
widgets. Nothing here imports ``gi``.
"""
from __future__ import annotations

from typing import Callable, Protocol

from portal_errors import PortalRequestError
import settings_catalog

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


def settings_read(cfg: dict) -> dict[str, object]:
    return settings_catalog.host_setting_values(cfg)


def settings_update(cfg: dict, payload: dict, *, save: Callable[[dict], object],
                    effects: HostSettingsEffects = NO_EFFECTS) -> dict[str, object]:
    """Validate, apply, persist and echo one allowlisted host setting."""
    try:
        key, value = settings_catalog.validate_host_setting(
            payload.get("key"), payload.get("value"))
    except settings_catalog.HostSettingError as exc:
        raise PortalRequestError(400, exc.message) from exc
    cfg[key] = value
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
    if key == "quality":
        cfg["quality_auto"] = False  # a chosen quality ends automatic selection
    effects.widget(key, value)
    save(cfg)
    effects.saved()
    return settings_catalog.host_setting_values(cfg)
