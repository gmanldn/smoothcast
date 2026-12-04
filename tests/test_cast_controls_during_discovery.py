"""Cast entry points stay available while receiver discovery is pending.

These checks inspect the GTK source without importing GI or opening a window.
"""
from __future__ import annotations

import ast
import pathlib

from gui_source import main_window_methods, requires_gui_modules


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _method_node(path: pathlib.Path, class_name: str, method_name: str) -> ast.FunctionDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    owner = next(node for node in tree.body
                 if isinstance(node, ast.ClassDef) and node.name == class_name)
    return next(node for node in owner.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == method_name)


@requires_gui_modules("cast_control.py", "cast_discovery.py")
def test_initial_controls_refresh_before_optional_services_start_discovery():
    init = _method_node(ROOT / "src" / "cast_control.py", "MainWindow", "__init__")
    calls = [(node.lineno, node.func.attr) for node in ast.walk(init)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]
    calls.sort()
    calls = [name for _, name in calls]
    assert calls.index("_build_ui") < calls.index("_refresh_controls")

    services = _method_node(ROOT / "src" / "cast_control.py", "CastControlApp",
                            "_start_optional_services")
    services_source = ast.unparse(services)
    assert "window._start_window_timers()" in services_source
    app = ROOT / "src" / "cast_control.py"
    watch = ast.unparse(_method_node(app, "CastControlApp", "_watch_first_paint"))
    after_paint = ast.unparse(_method_node(app, "CastControlApp", "_after_first_paint"))
    idle = ast.unparse(_method_node(app, "CastControlApp", "_after_paint_idle"))
    assert 'window.connect("map", self._watch_first_paint)' in (app.read_text("utf-8"))
    assert "after-paint" in watch and "self._after_first_paint" in watch
    assert "self._after_paint_idle" in after_paint
    assert "self._start_optional_services" in idle


@requires_gui_modules("cast_ui.py")
def test_slow_discovery_does_not_gate_cast_or_play_entry_points():
    controls = main_window_methods()["_refresh_controls"]
    assert "self.cast_button.set_sensitive(not busy)" in controls
    assert "self.play_button.set_sensitive(can_play)" in controls
    assert "scan_busy" not in controls
    assert "poll_busy" not in controls
    assert "self.devices" not in controls

    discovery = (ROOT / "src" / "cast_discovery.py").read_text(encoding="utf-8")
    scan = _method_node(ROOT / "src" / "cast_discovery.py", "DeviceDiscoveryController",
                        "scan_devices")
    scan_source = ast.unparse(scan)
    assert "Async.run" in scan_source
    # The busy flag is set by the GTK-free scheduler (#2007 7a).
    core_source = (ROOT / "src" / "device_discovery_core.py").read_text(encoding="utf-8")
    assert "w.scan_busy = True" in core_source
    # The pending state belongs to discovery; refresh controls do not wait for
    # it to clear before offering media selection or a cast attempt.
    assert "scan_busy" in discovery
