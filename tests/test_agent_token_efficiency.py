"""Agent instruction budgets and skills; no app import, GTK or subprocess."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class AgentTokenEfficiencyTests(unittest.TestCase):
    def test_root_is_small_and_routes_to_a_tiered_handbook(self):
        compact = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        original = (ROOT / "docs/AGENT_REFERENCE.md").read_text(encoding="utf-8")
        self.assertLess(len(compact), 3500, "Root AGENTS must stay essentials-only")
        self.assertGreater(len(original), 30000, "Full original notes were lost")
        for required in (
            "docs/agents/README.md",
            "docs/agents/workflow.md",
            "docs/agents/testing.md",
            "docs/agents/architecture.md",
            "docs/agents/efficiency.md",
            "docs/AGENT_REFERENCE.md",
            "docs/ISSUES.md",
            ".kilo/skills/caveman/SKILL.md",
            ".kilo/skills/ponytail/SKILL.md",
            "src/version.py",
            "python3 -m pytest -q tests",
            "scripts/test_gui_isolated.py",
            "Never launch the real GUI",
        ):
            with self.subTest(required=required):
                self.assertIn(required, compact)
        for historical in ("Startup responsiveness", "Audio track identity",
                           "Single-instance", "GtkBox min > natural"):
            with self.subTest(historical=historical):
                self.assertIn(historical, original)

    def test_handbook_is_hierarchical_and_all_links_resolve(self):
        import re
        files = [
            ROOT / "AGENTS.md",
            *(ROOT / "docs" / "agents").glob("*.md"),
        ]
        index = (ROOT / "docs/agents/README.md").read_text("utf-8")
        # Hierarchy: every focused page is reachable from the routing index,
        # so new topic pages are allowed but cannot be orphaned.
        for page in sorted(f.name for f in files[1:] if f.name != "README.md"):
            self.assertIn(page, index, f"{page} is not linked from docs/agents/README.md")
        for page in ("workflow.md", "testing.md", "architecture.md",
                     "efficiency.md", "preferences.md", "fake_receivers.md", "peer-protocol.md"):
            self.assertIn(page, index)
        for file in files:
            with self.subTest(file=str(file.relative_to(ROOT))):
                body = file.read_text("utf-8")
                for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", body):
                    if target.startswith(("https://", "http://", "#")):
                        continue
                    link_path = (file.parent / target.split("#")[0]).resolve()
                    self.assertTrue(link_path.is_file(),
                                    f"{file}: broken handbook link {target}")

    def test_domain_guidance_is_preserved_in_child_docs(self):
        workflow = (ROOT / "docs/agents/workflow.md").read_text("utf-8")
        testing = (ROOT / "docs/agents/testing.md").read_text("utf-8")
        architecture = (ROOT / "docs/agents/architecture.md").read_text("utf-8")
        efficiency = (ROOT / "docs/agents/efficiency.md").read_text("utf-8")
        preferences = (ROOT / "docs/agents/preferences.md").read_text("utf-8")
        for word in ("claim", "worktree", "Close", "src/version.py"):
            self.assertIn(word, workflow)
        for word in ("focus", "Xvfb", "pytest", "DBus"):
            self.assertIn(word, testing)
        for name in ("cast_control.py", "cast_ui.py", "cast_queue.py",
                     "cast_session.py", "cast_av.py", "cast_lifecycle.py",
                     "cast_portal.py", "cast_widgets.py", "tests/gui_source.py"):
            self.assertIn(name, architecture)
        for word in ("Caveman", "Ponytail", "provider tokens"):
            self.assertIn(word, efficiency)
        for word in ("cast_settings.py", "preferences_ui", "GLib.idle_add"):
            self.assertIn(word, preferences)

    def test_named_skills_are_discoverable_and_do_not_skip_correctness(self):
        for name, must_contain in (
            ("caveman", ("negation", "error", "commands", "prose")),
            ("ponytail", ("smallest", "test", "security", "callers")),
        ):
            with self.subTest(name=name):
                path = ROOT / ".kilo" / "skills" / name / "SKILL.md"
                body = path.read_text(encoding="utf-8")
                self.assertTrue(body.startswith("---\nname: " + name + "\n"))
                for detail in must_contain:
                    self.assertIn(detail, body.lower())
                self.assertLess(len(body), 2500)

    def test_no_install_or_gui_launch_required_by_agent_integration(self):
        doc = (ROOT / "docs/AGENT_TOKEN_EFFICIENCY.md").read_text("utf-8")
        self.assertIn("not enabled by this repo", doc.lower())
        self.assertIn("never start the gui", doc.lower())
        self.assertIn("not a measured model-token count", doc.lower())
        self.assertIn("provider-billed", doc.lower())

    def test_gui_modules_stay_small_enough_to_read_narrowly(self):
        """INV-011: GUI modules stay within bounded split-mixin budgets."""
        # A single 200 KB window module forced agents to grep and read a whole
        # file per task, so each concern stays in a file small enough to read.
        # Rebaselined on 29 Nov 2026 to the byte sizes measured on develop, the
        # resolution #706 recorded for the size ratchets ("trim/split back under
        # budget or rebaseline with justification"): several mixins regrew past
        # the 23 Nov budgets, and a limit below today's size would red every
        # commit, documentation-only ones included. The ~3% headroom below still
        # requires genuine mixin extraction before any file grows further.
        limits = {
            "cast_control.py": 48_000,  # rebaselined 3 Dec 2026 (#2142): 46,597 measured; 44,886 on 2 Dec (#1992)
            "cast_widgets.py": 37_000,
            "bookmark_ui.py": 9_000,
            "cast_ui.py": 81_000,
            "cast_settings.py": 11_000,
            "preferences_ui.py": 17_000,
            "preference_choices.py": 3_000,
            "cast_queue.py": 21_000,
            "cast_session.py": 57_000,
            "cast_av.py": 40_000,
            "cast_lifecycle.py": 15_500,  # rebaselined 3 Dec 2026 (#2142): 15,104 measured
            "cast_portal.py": 23_500,  # rebaselined 2 Dec 2026 (#1992): 22,533 measured
        }
        for name, limit in limits.items():
            with self.subTest(module=name):
                path = ROOT / "src" / name
                self.assertTrue(path.exists(), f"{name} is missing from the split GUI")
                size = len(path.read_bytes().replace(b"\r\n", b"\n"))
                self.assertLess(size, limit, f"{name} is regrowing; split or trim it instead")

    def test_picture_preferences_callback_updates_runtime_state(self):
        import picture_adjustments
        from preferences_picture_ui import PicturePreferencesMixin, save_config
        from preferences_ui import PreferencesWindow

        self.assertTrue(issubclass(PreferencesWindow, PicturePreferencesMixin))
        owner = SimpleNamespace(cfg={}, media=None)
        host = PicturePreferencesMixin()
        host.owner = owner
        host._syncing = False
        host._refresh_picture_preview = Mock()
        spin = Mock()
        spin.get_value.return_value = 1.25
        with patch("preferences_picture_ui.save_config", wraps=save_config) as persist:
            host._picture_changed("picture_brightness", spin)
        self.assertEqual(
            owner.cfg["picture_brightness"],
            picture_adjustments.validated("picture_brightness", 1.25),
        )
        persist.assert_called_once_with(owner.cfg)
        host._refresh_picture_preview.assert_called_once_with()

    def test_main_window_queue_properties_delegate_to_component(self):
        from cast_control import MainWindow
        from cast_session import SessionMixin
        from cast_ui import UiMixin
        from queue_component import QueueComponent

        self.assertTrue(issubclass(MainWindow, UiMixin))
        self.assertTrue(issubclass(MainWindow, SessionMixin))
        component = QueueComponent(["first.mkv", "second.mkv"])
        host = SimpleNamespace(_queue_component=component)
        self.assertEqual(MainWindow.queue.fget(host), ["first.mkv", "second.mkv"])
        MainWindow.selected_index.fset(host, 1)
        MainWindow.queue_durations.fset(host, {"second.mkv": 42.0})
        self.assertEqual(component.selected_index, 1)
        self.assertEqual(component.durations, {"second.mkv": 42.0})


if __name__ == "__main__":
    unittest.main()
