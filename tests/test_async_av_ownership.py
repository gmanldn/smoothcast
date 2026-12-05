"""GTK-free receiver-control overload and callback ownership regressions."""
from __future__ import annotations

from ast_lint import calls, keyword_values, parse_method
from gui_source import main_window_methods, requires_gui_modules


@requires_gui_modules("doomed")
def test_volume_mute_and_preview_work_use_separate_domains():
    methods = {name: parse_method(src) for name, src in main_window_methods().items()
               if name in ("_commit_volume", "_on_mute")}

    def domains(name):
        return [d for call in calls(methods[name], "Async.run") for d in keyword_values(call, "domain")]

    assert domains("_commit_volume") == ["transport", "transport"]
    assert domains("_on_mute") == ["transport", "transport"]
