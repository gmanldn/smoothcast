"""Ratchet: new config reads go through the typed ``settings`` groups (#693).

``settings.py`` owns the declared config keys and their defaults. New call sites
must read a group instead of another string-literal ``cfg.get("...")``; existing
offenders are counted here and may only go down. The count is not lower-bounded
so concurrent migrations can remove entries without breaking this gate.
"""
from __future__ import annotations

import ast
from collections import Counter
from html.parser import HTMLParser
import math
import re
import sys
from pathlib import Path

import pytest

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


# Cheap executable catalogue contracts: these run in the existing fast-gate
# file, without a browser, FFmpeg, a receiver, a subprocess or a new test lane.
def test_host_catalogue_all_defaults_are_canonical_and_renderable():
    import config_defaults
    import settings_catalog as cat
    import storage_folder

    groups = {group for _page, entries in cat.PREFERENCES for group, _ in entries}
    assert not set(cat.HOST_CONTROLS) & set(cat.HOST_LOCAL_ONLY)
    assert set(cat.HOST_CONTROLS) <= set(config_defaults.DEFAULTS)
    assert set(cat.HOST_LOCAL_ONLY) <= set(config_defaults.DEFAULTS) | {storage_folder.CONFIG_KEY}
    for key, item in cat.HOST_CONTROLS.items():
        assert item["group"] in groups, key
        for field in ("title", "description", "apply_timing"):
            assert isinstance(item[field], str) and item[field].strip(), (key, field)
        assert item["kind"] in ("choice", "boolean", "number", "languages", "overrides", "eq_bands"), key
        # Overrides have a text representation in the UI and a dict in config.
        declared = cat.validate_host_setting(key, item["default"])
        canonical = cat.validate_host_setting(key, config_defaults.DEFAULTS[key])
        assert declared == canonical, (key, declared, canonical)
        assert type(declared[1]) is type(canonical[1]), key
    assert cat.host_setting_values({}) == cat.host_setting_values(config_defaults.DEFAULTS)


def test_host_catalogue_every_choice_and_numeric_boundary_is_validated():
    import settings_catalog as cat

    for key, item in cat.HOST_CONTROLS.items():
        kind = item["kind"]
        if kind == "choice":
            choices = cat._choices_for(key, item)
            assert choices and len({str(value) for _, value in choices}) == len(choices), key
            assert any(type(value) is type(item["default"]) and value == item["default"]
                       for _, value in choices), key
            for label, value in choices:
                assert label.strip(), key
                assert cat.validate_host_setting(key, value) == (key, value)
                assert cat.validate_host_setting(key, str(value)) == (key, value)
            rejected = (None, [], {}, "__not_a_catalogue_choice__")
        elif kind == "boolean":
            for value in (True, False):
                assert cat.validate_host_setting(key, value) == (key, value)
            rejected = (0, 1, "true", None, [])
        elif kind == "number":
            low, high, step = (float(item[field]) for field in ("min", "max", "step"))
            assert all(math.isfinite(v) for v in (low, high, step)), key
            assert low < high and 0 < step <= high - low, key
            for value in (low, high, item["default"]):
                assert cat.validate_host_setting(key, value) == (key, value)
            rejected = (low - step, high + step, float("nan"), float("inf"),
                        float("-inf"), True, None, [], "not a number")
        elif kind == "languages":
            assert cat.validate_host_setting(key, "fr, en") == (key, ["fra", "eng"])
            rejected = (None, 1, [False], ["en"] * 33)
        elif kind == "eq_bands":
            assert cat.validate_host_setting(key, "") == (key, [])
            rejected = (None, 1, ["x"] * 6, "invalid bands")
        else:
            assert cat.validate_host_setting(key, "") == (key, {})
            rejected = (None, 1, [], "invalid override")
        for value in rejected:
            with pytest.raises(cat.HostSettingError):
                cat.validate_host_setting(key, value)
    for key in cat.HOST_LOCAL_ONLY:
        with pytest.raises(cat.HostSettingError):
            cat.validate_host_setting(key, "")


class _CatalogueMarkup(HTMLParser):
    """Inspect actual rendered controls, not Python source or brittle tag order."""

    def __init__(self, markup):
        super().__init__()
        self.ids = Counter()
        self.controls = []
        self.options = {}
        self.select = None
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        ident = fields.get("id")
        if ident:
            self.ids[ident] += 1
        if tag in ("input", "select"):
            self.controls.append(fields)
        if tag == "select":
            self.select = ident
            self.options[ident] = []
        elif tag == "option" and self.select is not None:
            self.options[self.select].append(fields.get("value"))

    def handle_endtag(self, tag):
        if tag == "select":
            self.select = None


def _assert_mirror_parity(mirror, host, pane, settings):
    real = settings[mirror[f"data-{pane}-mirror"]]
    hint = mirror["aria-describedby"]
    assert "disabled" in mirror and host.ids[real["id"]] == 1
    assert mirror.get("title", "").strip()
    for attr in ("min", "max", "step", "maxlength"):
        assert mirror.get(attr) == real.get(attr), (real["id"], attr)
    assert mirror.get("type") == real.get("type") or (
        mirror.get("type") == "range" and real.get("type") == "number")
    return hint


def test_rendered_catalogue_and_audio_video_mirrors_keep_one_authority():
    import portal_audio_panel as audio
    import portal_video_panel as video
    import settings_catalog as cat

    host = _CatalogueMarkup(cat.host_controls_html())
    settings = {row["id"]: row for row in host.controls}
    assert set(settings) == {"hostSetting-" + key for key in cat.HOST_CONTROLS}
    for row in settings.values():
        assert host.ids[row["id"]] == host.ids[row["aria-describedby"]] == 1
    for name, panel in (("audio", audio.panel_html()), ("video", video.panel_html())):
        parsed = _CatalogueMarkup(panel)
        assert all(count == 1 for count in parsed.ids.values()), name
        mirrors = [row for row in parsed.controls if f"data-{name}-mirror" in row]
        assert mirrors, name
        for row in mirrors:
            hint = _assert_mirror_parity(row, host, name, settings)
            assert parsed.ids[hint] == 1, hint
            if row.get("id") in parsed.options:
                assert parsed.options[row["id"]] == host.options[row[f"data-{name}-mirror"]]
        if name == "audio":
            expected = {"hostSetting-" + key for key, item in cat.HOST_CONTROLS.items()
                        if item["group"] == "Audio"}
            assert Counter(row["data-audio-mirror"] for row in mirrors) == Counter(expected)
            numeric = {"audioSetting-" + key for key, item in cat.HOST_CONTROLS.items()
                       if item["group"] == "Audio" and item["kind"] == "number"}
            ranges = [row for row in parsed.controls if "data-audio-range" in row]
            assert Counter(row["data-audio-range"] for row in ranges) == Counter(numeric)
            by_id = {row["id"]: row for row in mirrors}
            for row in ranges:
                real = by_id[row["data-audio-range"]]
                for attr in ("min", "max", "step", "aria-describedby", "title"):
                    assert row[attr] == real[attr], (real["id"], attr)
        else:
            keys = (*video.ADJUSTMENT_KEYS, *video.AUTO_KEYS,
                    *(key for _, group in video.VIDEO_GROUPS for key in group))
            expected = Counter("hostSetting-" + key for key in (*keys, *video.ADJUSTMENT_KEYS))
            assert Counter(row["data-video-mirror"] for row in mirrors) == expected
