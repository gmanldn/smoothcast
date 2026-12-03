"""Small transport-adjacent window controls used by the session mixin."""

import settings


class SessionControlsMixin:
    def _skip_back1(self) -> None:
        self._frame_step(-1)

    def _skip_back10(self) -> None:
        self._skip(-10)

    def _skip_back30(self) -> None:
        self._skip(-30)

    def _skip_forward1(self) -> None:
        self._frame_step(1)

    def _skip_forward10(self) -> None:
        self._skip(10)

    def _skip_forward30(self) -> None:
        self._skip(30)

    def _toggle_fullscreen(self) -> None:
        self._remember_normal_geometry()
        # Gtk4 exposes fullscreen()/unfullscreen(), not set_fullscreen().
        if self.is_fullscreen():
            self.unfullscreen()
        else:
            self.fullscreen()

    def _toggle_theater(self) -> None:
        self._remember_normal_geometry()
        if self.is_maximized():
            self.unmaximize()
        else:
            self.maximize()
        self.toast("Theater mode " + ("on" if self.is_maximized() else "off"))

    def _toggle_auto_shutdown(self) -> None:
        from cast_widgets import save_config

        self.cfg["auto_shutdown"] = not settings.PlaybackSettings.from_config(self.cfg).auto_shutdown
        save_config(self.cfg)
        self.toast("Auto-shutdown " + ("on" if self.cfg["auto_shutdown"] else "off"))

    def _toggle_auto_theme(self) -> None:
        from cast_widgets import save_config

        self.cfg["auto_theme"] = not settings.AppearanceSettings.from_config(self.cfg).auto_theme
        save_config(self.cfg)
        self._apply_color_scheme()
        self.toast("Auto theme " + ("on" if self.cfg["auto_theme"] else "off"))
