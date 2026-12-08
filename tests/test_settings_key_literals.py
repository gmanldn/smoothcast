"""Ratchet: new config reads go through the typed ``settings`` groups (#693).

``settings.py`` owns the declared config keys and their defaults. New call sites
must read a group instead of another string-literal ``cfg.get("...")``; existing
offenders are counted here and may only go down. The count is not lower-bounded
so concurrent migrations can remove entries without breaking this gate.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
SETTINGS = SRC / "settings.py"
KEY = re.compile(r"""\bcfg\.get\(\s*["']([A-Za-z0-9_]+)["']""")
# Opt-in legacy key with no schema default (#138); only settings.UpdateSettings reads it.
UNDECLARED = {"verify_updates"}

BASELINE = {
    "src/cast_av.py": 2,
    "src/cast_control.py": 0,
    "src/cast_discovery.py": 0,
    "src/cast_lifecycle.py": 0,
    "src/cast_path.py": 3,
    "src/cast_portal.py": 1,
    "src/cast_portal_host.py": 0,
    "src/cast_portal_room.py": 0,
    "src/cast_retry_ui.py": 4,
    "src/cast_session.py": 2,
    "src/cast_session_controls.py": 0,
    "src/cast_subtitle_files.py": 4,
    "src/cast_ui_timers.py": 0,
    "src/idle_slate.py": 0,
    "src/join_slate_ui.py": 1,
    "src/library_folders.py": 1,
    "src/link_diagnostics.py": 1,
    "src/mesh_acquisition_app.py": 1,
    "src/queue_prewarm_ui.py": 3,
    "src/streamer.py": 0,
    "src/update_facts.py": 1,
    "src/video_settings.py": 1,
    "src/watch_history.py": 1,
}


def _literal_keys(path: Path) -> list[str]:
    return KEY.findall(path.read_text(encoding="utf-8"))


def _is_config_receiver(node: ast.AST) -> bool:
    return ((isinstance(node, ast.Name) and node.id in {"cfg", "config"})
            or (isinstance(node, ast.Attribute) and node.attr in {"cfg", "config"}))


def _code_literal_keys(path: Path) -> list[str]:
    """Literal ``cfg.get("...")`` keys in executable code (ignores comments/docstrings)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    keys = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and _is_config_receiver(node.func.value)):
            continue
        if (node.args and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            keys.append(node.args[0].value)
    return keys


def _defaults() -> set[str]:
    sys.path.insert(0, str(SRC))
    import config_defaults

    return set(config_defaults.DEFAULTS)


def _counts() -> dict[str, int]:
    found = {}
    for path in sorted(SRC.rglob("*.py")):
        if path == SETTINGS:
            continue
        count = len(_literal_keys(path))
        if count:
            found[path.relative_to(SRC.parent).as_posix()] = count
    return found


def test_no_new_cfg_get_key_literals():
    grown = {name: count for name, count in _counts().items()
             if count > BASELINE.get(name, 0)}
    assert not grown, (
        "read these keys through a settings group instead of cfg.get(\"...\"): "
        f"{grown}")


def test_baseline_only_shrinks():
    counts = _counts()
    stale = {name: (counts.get(name, 0), limit)
             for name, limit in BASELINE.items() if counts.get(name, 0) < limit}
    assert not stale, f"lower BASELINE so the ratchet keeps tightening (found, allowed): {stale}"


def test_settings_groups_only_read_declared_defaults():
    unknown = sorted(set(_code_literal_keys(SETTINGS)) - _defaults() - UNDECLARED)
    assert not unknown, f"settings.py reads undeclared defaults: {unknown}"


def test_every_config_read_has_a_declared_schema_key():
    declared = _defaults()
    found = set()
    for path in sorted(SRC.rglob("*.py")):
        if path != SETTINGS:
            found.update(_code_literal_keys(path))
    unknown = sorted(found - declared)
    assert set(unknown) <= UNDECLARED, (
        "add these keys to config_defaults.DEFAULTS or read them through a settings "
        f"group: {sorted(set(unknown) - UNDECLARED)}")

def test_target_settings_device_uuid_and_cast_targets_are_validated():
    sys.path.insert(0, str(SRC))
    from settings import TargetSettings
    ok = TargetSettings.from_config({"device_uuid": "abc", "cast_targets": ["10.0.0.2", 5, ""]})
    assert (ok.device_uuid, ok.cast_targets) == ("abc", ("10.0.0.2",))
    bad = TargetSettings.from_config({"device_uuid": 7, "cast_targets": "x"})
    assert (bad.device_uuid, bad.cast_targets) == ("", ())


def test_external_lookup_settings_preserve_independent_strict_consent():
    from settings import ExternalLookupSettings
    import config_defaults

    defaults = ExternalLookupSettings.from_config({})
    assert defaults.video is config_defaults.DEFAULTS["external_duration_lookup"]
    assert defaults.title is config_defaults.DEFAULTS["external_title_duration_lookup"]
    for value in (False, None, 1, "true", [], {}):
        assert ExternalLookupSettings.from_config({
            "external_duration_lookup": value, "external_title_duration_lookup": True,
        }) == ExternalLookupSettings(video=False, title=True)
        assert ExternalLookupSettings.from_config({
            "external_duration_lookup": True, "external_title_duration_lookup": value,
        }) == ExternalLookupSettings(video=True, title=False)
