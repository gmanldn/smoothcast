"""Fast headless contracts for the full running-build identity (#623)."""
from __future__ import annotations

import ast
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import commit_identity
import portal
import portal_screen_page
import version


FIXTURE_SHA = "a" * 40
FIXTURE_DATETIME = "2026-11-28 0726"
FIXTURE_VERSION = "v4.5.6"
IDENTITY = commit_identity.display_label(
    FIXTURE_VERSION, FIXTURE_SHA, FIXTURE_DATETIME,
)


class _VersionBadge(HTMLParser):
    def __init__(self):
        super().__init__()
        self.attrs: dict[str, str] | None = None
        self.text = ""
        self._reading = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "span" and values.get("id") == "scVersion":
            self.attrs = values
            self._reading = True

    def handle_endtag(self, tag):
        if tag == "span" and self._reading:
            self._reading = False

    def handle_data(self, data):
        if self._reading:
            self.text += data


def test_both_web_interfaces_render_the_complete_release_identity(monkeypatch):
    monkeypatch.setattr(version, "identity_label", lambda: IDENTITY)
    assert IDENTITY == f"v4.5.6 - 2026-11-28 0726 - {commit_identity.release_codename('v4.5.6', FIXTURE_SHA)}"

    pages = (portal._page().decode(), portal_screen_page.screen_page().decode())
    for markup in pages:
        badge = _VersionBadge()
        badge.feed(markup)
        assert badge.text == IDENTITY
        assert badge.attrs["aria-label"] == f"Host version {IDENTITY}"
        assert "__SC_VERSION__" not in markup

    room_css = portal._HTML[portal._HTML.index(".sc-version{"):
                            portal._HTML.index("}", portal._HTML.index(".sc-version{"))]
    screen_css = portal_screen_page._SCREEN_HTML[
        portal_screen_page._SCREEN_HTML.index(".screen-version{"):
        portal_screen_page._SCREEN_HTML.index(
            "}", portal_screen_page._SCREEN_HTML.index(".screen-version{"))]
    assert "white-space:normal" in room_css
    assert "white-space:normal" in screen_css


def test_gtk_header_uses_full_identity_and_wraps_instead_of_truncating():
    class Widget:
        def __init__(self, *_args, **kwargs):
            self.props = dict(kwargs)
            self.children = []
            self.child = None
            self.accessible = None
            self.text = kwargs.get("label", "")
            self.tooltip = None

        def __getattr__(self, name):
            if name == "get_child":
                return lambda: self.child
            if name == "set_child":
                return lambda child: setattr(self, "child", child)
            if name in {"append", "prepend", "pack_start", "pack_end", "add_top_bar"}:
                return lambda child: self.children.append(child)
            if name == "update_property":
                return lambda _properties, values: setattr(self, "accessible", values[0])
            if name == "set_tooltip_text":
                return lambda value: setattr(self, "tooltip", value)
            if name.startswith("set_") or name in {"add_css_class", "connect"}:
                return lambda *args: self.props.__setitem__(name, args)
            raise AttributeError(name)

        def get_text(self):
            return self.text

        def set_wrap(self, value):
            self.props["wrap"] = value

        def set_max_width_chars(self, value):
            self.props["max_width_chars"] = value

    class Image:
        @staticmethod
        def new_from_icon_name(name):
            return Widget(icon=name)

    class GLibError(Exception):
        pass

    def undecodable(_data):
        raise GLibError("no pixbuf loader in this headless test")

    class MissingIcon:
        @staticmethod
        def exists():
            return False

    gtk = SimpleNamespace(
        AccessibleProperty=SimpleNamespace(LABEL="label"),
        Align=SimpleNamespace(START="start"),
        Box=Widget,
        Button=Widget,
        Image=Image,
        Label=Widget,
        MenuButton=Widget,
        Orientation=SimpleNamespace(HORIZONTAL="horizontal", VERTICAL="vertical"),
        PolicyType=SimpleNamespace(NEVER="never", AUTOMATIC="automatic"),
        ScrolledWindow=Widget,
        ScrollablePolicy=SimpleNamespace(NATURAL="natural"),
    )
    adw = SimpleNamespace(
        Clamp=Widget, HeaderBar=Widget, ToastOverlay=Widget,
        ToolbarView=Widget, WindowTitle=Widget,
    )
    namespace = {
        "APP_NAME": "SmoothCast",
        "Adw": adw,
        "Gtk": gtk,
        "Pango": SimpleNamespace(EllipsizeMode=SimpleNamespace(MIDDLE="middle")),
        "PLAYER_MAX_WIDTH": 1000,
        "update_button": SimpleNamespace(
            UpdateButton=lambda _window: SimpleNamespace(button=Widget())),
        "demo_mode": SimpleNamespace(active=lambda: False),
        "idle_chrome": SimpleNamespace(IdleChrome=lambda *_args: object()),
        "smoothcast_assets": SimpleNamespace(
            icon_path=lambda: MissingIcon(), ICON_NAME="smoothcast",
            brand_svg=lambda _variant: "<svg/>"),
        # The real header mark (#2005) on its fallback path: decoding fails
        # without GdkPixbuf, so the named icon is used and nothing is drawn.
        "GLib": SimpleNamespace(Error=GLibError, Bytes=SimpleNamespace(new=undecodable)),
        "Gio": SimpleNamespace(), "GdkPixbuf": SimpleNamespace(), "Gdk": SimpleNamespace(),
        "version": SimpleNamespace(
            label=lambda: FIXTURE_VERSION,
            running_label=lambda: f"{FIXTURE_VERSION}+g{FIXTURE_SHA[:12]}",
            identity_label=lambda: IDENTITY,
        ),
    }
    path = Path(__file__).resolve().parents[1] / "src" / "panel_ui.py"
    tree = ast.parse(path.read_text())
    panel = next(node for node in tree.body
                 if isinstance(node, ast.ClassDef) and node.name == "PanelMixin")
    methods = [node for node in panel.body if isinstance(node, ast.FunctionDef)
               and node.name in {"_build_ui", "_build_version_identity_badge"}]
    helpers = [node for node in tree.body if isinstance(node, ast.FunctionDef)
               and node.name == "_brand_header_image"]
    for helper in helpers:
        helper.returns = None  # the annotation names real Gtk
    cls = ast.ClassDef(name="PanelMixin", bases=[], keywords=[], body=methods,
                       decorator_list=[])
    module = ast.fix_missing_locations(ast.Module(body=[*helpers, cls], type_ignores=[]))
    exec(compile(module, str(path), "exec"), namespace)

    class Window(namespace["PanelMixin"]):
        def __init__(self):
            self.cfg = {"device": "Living room"}
            self.subtitles_button = Widget()
            for name in (
                "_build_now_playing", "_build_device_card", "_build_network_activity_card",
                "_build_portal_card", "_build_settings_card", "_build_console_card",
                "_build_details_card", "_build_mesh_heartbeat_card", "_build_queue",
                "_build_live_levels", "_build_side_panel", "_build_menu",
            ):
                setattr(self, name, lambda *_args, **_kwargs: Widget())
            self._copy_portal_link = lambda *_args: None

        def set_title(self, title):
            self.window_title = title

        def set_content(self, child):
            self.content = child

    window = Window()
    window._build_ui()
    assert helpers, "panel_ui must keep its header mark helper"
    assert any(getattr(child, "props", {}).get("icon") == "smoothcast"
               for child in window.header.children)

    badge = window.version_badge
    assert badge in window.header.children
    assert badge.get_text() == IDENTITY
    assert badge.tooltip == IDENTITY
    assert badge.accessible == f"Running SmoothCast {IDENTITY}"
    assert badge.props["wrap"] is True
    assert badge.props["max_width_chars"] == 32
    assert "ellipsize" not in badge.props
    assert window.window_title == f"SmoothCast {FIXTURE_VERSION}"
    assert window.title_widget.tooltip == f"Running SmoothCast {FIXTURE_VERSION}+g{FIXTURE_SHA[:12]}"
