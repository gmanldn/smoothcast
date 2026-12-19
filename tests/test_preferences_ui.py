"""Preferences: pure mapping and source wiring, with no GTK or display.

Running these tests never opens SmoothCast, a receiver, or a window.
"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

import preference_choices
from settings import UpdateSettings
from gui_source import requires_gui_modules

ROOT = Path(__file__).resolve().parents[1]


def source(name: str) -> str:
    return (ROOT / "src" / name).read_text(encoding="utf-8")


class PreferenceChoiceTests(unittest.TestCase):
    def test_options_roundtrip_and_fallback(self):
        for key, options in preference_choices.OPTIONS.items():
            with self.subTest(key=key):
                self.assertEqual(preference_choices.labels(key),
                                 [label for label, _ in options])
                for index, (_label, value) in enumerate(options):
                    self.assertEqual(preference_choices.selected_index(key, value), index)
                    self.assertEqual(preference_choices.selected_value(key, index), value)
                self.assertEqual(preference_choices.selected_index(key, object()), 0)

    def test_reject_invalid_index_even_boolean(self):
        for key in preference_choices.OPTIONS:
            for index in (-1, 999, True, "1", 1.0):
                with self.subTest(key=key, index=index):
                    with self.assertRaises(ValueError):
                        preference_choices.selected_value(key, index)

    def test_index_order_matches_existing_player_controls(self):
        # Direct handlers receive Gtk.DropDown indices, not raw text.
        self.assertEqual(
            [v for _label, v in preference_choices.OPTIONS["quality"]],
            ["high", "balanced", "saver"],
        )
        self.assertEqual(
            [v for _label, v in preference_choices.OPTIONS["audio"]],
            ["original", "dialogue", "night"],
        )
        self.assertEqual(
            [v for _label, v in preference_choices.OPTIONS["rotation"]],
            [0, 90, 180, 270],
        )
        self.assertEqual(
            [v for _label, v in preference_choices.OPTIONS["subs"]],
            ["off", "auto", "pick", "embedded"],
        )
        self.assertEqual(
            [value for _label, value in preference_choices.OPTIONS["subtitle_style"]],
            ["default", "large", "high-contrast", "raised"],
        )

    def test_update_channel_is_explicit_and_defaults_to_develop(self):
        import settings_catalog
        choices = preference_choices.OPTIONS["update_channel"]
        self.assertEqual([value for _label, value in choices], ["develop", "main"])
        self.assertEqual(preference_choices.selected_index("update_channel", "develop"), 0)
        self.assertEqual(preference_choices.selected_index("update_channel", "invalid"), 0)
        self.assertEqual(preference_choices.selected_value("update_channel", 1), "main")
        self.assertIn('"update_channel": "develop"', source("config_defaults.py"))
        # The native Preferences window went at the cutover (#2007); the web settings
        # page offers the channel choice.
        self.assertEqual(settings_catalog.HOST_CONTROLS["update_channel"]["title"], "Update channel")
        self.assertEqual(UpdateSettings.from_config({"update_channel": "main"}).channel, "main")
        self.assertEqual(UpdateSettings.from_config({"update_channel": "invalid"}).channel,
                         "develop")


    @requires_gui_modules("preferences_ui.py")
    def test_native_update_channel_row_saves_the_choice(self):
        prefs = source("preferences_ui.py")
        self.assertIn('self._choice(updates, "update_channel", "Update channel"', prefs)
        self.assertIn('self.owner.cfg["update_channel"] = str(value)', prefs)
        self.assertIn('save_config(self.owner.cfg)', prefs)

    @requires_gui_modules("preferences_ui.py")
    def test_gtk_module_is_parsable_without_importing_gtk(self):
        ast.parse(source("preferences_ui.py"))

    @requires_gui_modules("cast_control.py", "cast_ui.py", "cast_settings.py", "preferences_ui.py")
    def test_registered_and_accessible_preferences(self):
        control = source("cast_control.py")
        player = source("cast_ui.py") + source("cast_settings.py")
        package = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('simple("preferences", lambda *a: self._window().action_preferences())', control)
        self.assertIn('self.set_accels_for_action("app.preferences", ["<Control>comma"])', control)
        self.assertIn('menu.append("Preferences…", "app.preferences")', player)
        self.assertIn('preferences_button.connect("clicked", lambda _button: w.action_preferences())', player)
        self.assertNotIn("Show inline playback controls", player)  # controls live in the Settings tab
        self.assertIn('w.keep_switch = w._switch_row(', player)
        self.assertIn('_choice(\n            captions, "subtitle_style", "Subtitle appearance"', source("preferences_ui.py"))
        for item in ('"preferences_ui"', '"preference_choices"'):
            self.assertIn(item, package)

    @requires_gui_modules("preferences_ui.py", "preferences_tracks_ui.py")
    def test_settings_are_searchable_and_reuse_original_handlers(self):
        ui = source("preferences_ui.py") + source("preferences_tracks_ui.py")
        for snippet in (
            "Adw.PreferencesWindow",
            "self.set_search_enabled(True)",
            "self.set_default_size(660, 520)",
            "self.sync_from_owner()",
            "self.owner.app.scheme_action.activate",
            "getattr(self.owner, widgets[key]).set_selected",
            "getattr(owner, widgets[key]).set_active",
            "self.owner.audio_track_dropdown.set_selected",
            "self.owner.embedded_dropdown.set_selected",
            "self.owner._subs_file_chosen(dialog, result)",
            "self.owner.gain_spin.set_value",
        ):
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, ui)
        self.assertNotIn("threading.Thread(", ui)
        self.assertNotIn("castctl.", ui)
        self.assertNotIn("dlna.", ui)


if __name__ == "__main__":
    unittest.main()


class PreferenceRowMarkupTests(unittest.TestCase):
    """Rows that show paths, file names or error text must not parse them as markup."""

    ROWS = {
        "preferences_ui.py": "subtitle_file",
        "preferences_room_ui.py": "storage_row",
        "preferences_diagnose_ui.py": "diagnose_row",
        "preferences_link_ui.py": "link_setup_row",
    }

    @requires_gui_modules("preferences_ui.py", "preferences_room_ui.py", "preferences_diagnose_ui.py", "preferences_link_ui.py")
    def test_user_text_rows_disable_markup(self):
        for name, attr in self.ROWS.items():
            with self.subTest(module=name):
                self.assertIn(f"self.{attr}.set_use_markup(False)", source(name))
