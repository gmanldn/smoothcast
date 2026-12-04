"""Local preview levels and the back-to-start control.

Playing a film in the embedded preview must drive the line meters from that
file, and the transport gains a control that returns to the very beginning of
whatever is playing (cast or local preview).
"""
from __future__ import annotations

from pathlib import Path
import textwrap
import unittest

from gui_source import legacy_self, main_window_methods, requires_gui_modules
import settings
import streamer

ROOT = Path(__file__).resolve().parents[1]
CAST_AV = ROOT / "src" / "cast_av.py"
CAST_UI = ROOT / "src" / "cast_ui.py"
CAST_SESSION = ROOT / "src" / "cast_session.py"
CAST_WIDGETS = ROOT / "src" / "cast_widgets.py"


def method_source(source: str, name: str) -> str:
    """Slice one method body out of a module's source text."""
    start = source.index(f"def {name}(")
    rest = source[start:]
    end = rest.find("\n    def ", 1)
    return rest if end < 0 else rest[:end]


def extracted(*names, streamer_module=streamer):
    """Compile real MainWindow methods with only the collaborators they use."""
    code = "class Methods:\n" + "\n\n".join(
        textwrap.indent(textwrap.dedent(main_window_methods()[name]), "    ")
        for name in names
    )
    namespace = {"streamer": streamer_module, "settings": settings}
    exec(compile(code, "<preview-methods>", "exec"), namespace)  # noqa: S102 - test harness
    return namespace["Methods"]


class LocalPreviewMeterTests(unittest.TestCase):
    @requires_gui_modules("cast_av.py", "cast_ui.py", "cast_widgets.py")
    def test_native_meter_names_the_gain_strip_compressor(self):
        source = CAST_WIDGETS.read_text(encoding="utf-8")
        meter = source[source.index("class LevelMeter("):]
        self.assertIn('cr.show_text("COMPRESSOR")', meter)
        self.assertNotIn('cr.show_text("PUMP")', meter)
        self.assertIn("_LABEL_W = 88.0", meter)







class BackToStartTests(unittest.TestCase):
    @requires_gui_modules("cast_ui.py")
    def test_back_to_start_seeks_to_zero(self):
        methods = extracted("_back_to_start")
        window = methods()
        seen = []
        window.seek_to = seen.append
        window._back_to_start()
        self.assertEqual(seen, [0.0])

    @requires_gui_modules("cast_av.py", "cast_ui.py", "cast_widgets.py")
    def test_transport_exposes_the_control(self):
        source = CAST_UI.read_text(encoding="utf-8")
        self.assertIn('"media-skip-backward-symbolic", "Back to start (Home)"', source)
        controls = source[source.index("self.transport_controls = ("):
                          source.index("for index, widget in enumerate")]
        self.assertIn("self.start_button", controls)
        sensitivity = source[source.index("for button in (self.start_button"):
                             source.index("has_queue = bool(self.queue)")]
        self.assertIn("button.set_sensitive(can_seek)", sensitivity)
        self.assertIn('add("Home", self._back_to_start)', source)

    @requires_gui_modules("cast_av.py", "cast_ui.py", "cast_widgets.py")
    def test_ui_mixin_owns_the_transport_seek_actions(self):
        source = CAST_UI.read_text(encoding="utf-8")
        self.assertIn("def _back_to_start", source)
        # UI-only shortcut helper, kept out of the session mixin's read budget.
        self.assertIn("def _seek_percent", source)
        self.assertNotIn("def _seek_percent", CAST_SESSION.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
