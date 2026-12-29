"""Host-only setting dispatch stays narrow and runs on the owner (#2007: windowless host)."""
from __future__ import annotations

import ast
from types import SimpleNamespace

import pytest

import headless_owner
import headless_portal
import portal_host_core
import portal_host_ops
import config_defaults
import portal
import preference_choices
import settings_catalog


class _HostServer:
    def __init__(self, is_host=True, capabilities=("room:write",)):
        self.is_host = is_host
        self.capabilities = set(capabilities)

    def session_key_has_capability(self, _key, capability):
        return capability in self.capabilities

    @staticmethod
    def session_key_active(_key):
        return True

    def session_key_is_host(self, _key):
        return self.is_host


class _RecordingEffects:
    """Host-settings effects port: records what the view layer is told to apply."""

    def __init__(self):
        self.events = []

    def color_scheme(self, value):
        self.events.append(("color_scheme", value))

    def auto_theme(self):
        self.events.append(("auto_theme", None))

    def accent(self, value):
        self.events.append(("accent", value))

    def density(self, value):
        self.events.append(("density", value))

    def widget(self, key, value):
        self.events.append(("widget", key, value))

    def saved(self):
        self.events.append(("saved", None))


def _window(is_host=True):
    """The production windowless portal host, serving a fake room server."""
    saved = []
    cfg = {
        "color_scheme": "prefer-dark", "auto_theme": True,
        "accent": "default", "density": "comfortable",
        "autonext": False, "loop": False, "loop_all": False,
    }
    window = headless_portal.HeadlessPortalHost(
        headless_owner.HeadlessOwner(), cfg=cfg, save=lambda current: saved.append(dict(current)))
    window.saved = saved
    window._portal = SimpleNamespace(server=_HostServer(is_host))
    return window


def test_host_settings_owner_dispatch_applies_and_persists_allowlisted_values():
    window = _window()
    saved = window.saved
    key = "a" * 64

    values = window._portal_handle("settings_update", {
        "_portal_auth_key": key, "key": "color_scheme", "value": "force-light",
    })
    assert values["color_scheme"] == "force-light" and values["auto_theme"] is False
    assert saved[-1]["auto_theme"] is False

    window._portal_handle("settings_update", {
        "_portal_auth_key": key, "key": "accent", "value": "teal",
    })
    window._portal_handle("settings_update", {
        "_portal_auth_key": key, "key": "density", "value": "compact",
    })
    for setting in ("autonext", "loop", "loop_all"):
        window._portal_handle("settings_update", {
            "_portal_auth_key": key, "key": setting, "value": True,
        })
    assert window.cfg["accent"] == "teal" and window.cfg["density"] == "compact"
    assert all(window.cfg[key] is True for key in ("autonext", "loop", "loop_all"))
    assert len(saved) == 6


def test_host_settings_tell_the_view_layer_what_changed_then_persist():
    effects, saved = _RecordingEffects(), []
    cfg = {"color_scheme": "prefer-dark", "auto_theme": True, "accent": "default",
           "density": "comfortable", "autonext": False}

    def update(key, value):
        return portal_host_ops.settings_update(
            cfg, {"key": key, "value": value}, save=lambda c: saved.append(dict(c)),
            effects=effects)

    update("color_scheme", "force-light")
    assert effects.events == [("color_scheme", "force-light"),
                              ("widget", "color_scheme", "force-light"), ("saved", None)]
    assert saved[-1]["auto_theme"] is False  # a fixed scheme ends time-of-day switching
    effects.events.clear()
    update("accent", "teal")
    update("density", "compact")
    update("autonext", True)
    assert [event[0] for event in effects.events] == [
        "accent", "widget", "saved", "density", "widget", "saved", "widget", "saved"]
    assert ("widget", "autonext", True) in effects.events and cfg["autonext"] is True
    assert len(saved) == 4


def test_host_settings_owner_dispatch_rejects_guest_and_unknown_key_without_mutation():
    window = _window(is_host=False)
    before = dict(window.cfg)
    with pytest.raises(portal.PortalRequestError) as denied:
        window._portal_handle("settings_update", {
            "_portal_auth_key": "a" * 64, "key": "accent", "value": "teal",
        })
    assert denied.value.status == 403 and window.cfg == before

    window._portal._server = None
    window._portal.server.is_host = True
    with pytest.raises(portal.PortalRequestError) as invalid:
        window._portal_handle("settings_update", {
            "_portal_auth_key": "a" * 64, "key": "config_path", "value": "/etc/passwd",
        })
    assert invalid.value.status == 400 and window.cfg == before


def test_host_control_choices_and_defaults_match_the_catalogue():
    # The native Preferences pages this compared titles against were deleted with the GTK
    # window (#2007 cutover); the catalogue is now the only description of each control.
    html = settings_catalog.host_controls_html()
    for key, descriptor in settings_catalog.HOST_CONTROLS.items():
        if not descriptor.get("web_only"):
            assert config_defaults.DEFAULTS[key] == descriptor["default"]
            assert descriptor["title"] and descriptor["description"]
        assert descriptor["group"] in {group for page, groups in settings_catalog.PREFERENCES
                                        for group, _summary in groups}
        assert descriptor["apply_timing"]
        if descriptor["kind"] == "choice":
            choices = descriptor.get("choices") or preference_choices.OPTIONS[key]
            for _label, option in choices:
                assert settings_catalog.validate_host_setting(key, option) == (key, option)
            assert settings_catalog.validate_host_setting(
                key, descriptor["default"])[1] == descriptor["default"]
        elif descriptor["kind"] == "number":
            assert settings_catalog.validate_host_setting(key, descriptor["default"]) == (key, descriptor["default"])
            unit = descriptor.get("unit", "")
            assert f'Default: {descriptor["default"]:g}{" " + unit if unit else ""}' in html
    assert 'id="hostSettingsControls"' in html
    assert 'aria-describedby="hostSetting-autonext-help"' in html
    assert 'type="number" min="0" max="24" step="1"' in html
    assert "Default: Comfortable" in html
    assert "Applies when the current item finishes." in html


# Per-file/per-film storage keys written alongside a Preference whose own key is
# already covered; they are not separate desktop Preferences rows.
STORAGE_ONLY = {
    "picture_by_file": "per-film colour presets for the picture_* controls",
}


def _desktop_preference_keys() -> set[str]:
    """Config keys the GTK Preferences window binds, literal and indirect.

    Rows bound through a sibling module's ``CONFIG_KEY`` constant (the buffering
    and upload storage folder is one) must not slip past a literal-only scan.
    """
    import importlib

    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    gtk_paths = (list((root / "src").glob("*preferences*ui.py"))
                 + [root / "src/cast_settings.py", root / "src/join_slate_ui.py",
                    root / "src/library_folders_ui.py"])
    literals: set[str] = set()
    indirect_modules: set[str] = set()
    # The native pages were deleted at the GTK cutover (#2007); parity ratchets never fail on
    # deletion, so only pages that still exist are scanned.
    for path in (path for path in gtk_paths if path.is_file()):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                literals.add(node.value)
            elif (isinstance(node, ast.Attribute) and node.attr == "CONFIG_KEY"
                  and isinstance(node.value, ast.Name)):
                indirect_modules.add(node.value.id)
    keys = literals & set(config_defaults.DEFAULTS)
    keys -= set(STORAGE_ONLY)
    for name in sorted(indirect_modules):
        # A ``CONFIG_KEY`` is a config key by construction, whether or not it has a
        # ``config_defaults.DEFAULTS`` entry (upload storage does not).
        key = getattr(importlib.import_module(name), "CONFIG_KEY", None)
        if isinstance(key, str) and key not in STORAGE_ONLY:
            keys.add(key)
    return keys


def test_every_desktop_preference_is_covered_by_the_web_catalogue():
    """Parity ratchet (#635): no desktop Preferences key may silently vanish."""
    desktop_keys = _desktop_preference_keys()
    covered = set(settings_catalog.HOST_CONTROLS) | set(settings_catalog.HOST_LOCAL_ONLY)
    missing = desktop_keys - covered
    assert not missing, (
        "desktop Preferences not exposed or reasoned in the web catalogue: "
        + ", ".join(sorted(missing))
    )
    # Every exemption must name a real config key, never an invention: a declared
    # default, or a key a dedicated module owns (upload storage is not a default).
    import storage_folder

    declared = set(config_defaults.DEFAULTS) | {storage_folder.CONFIG_KEY}
    assert set(settings_catalog.HOST_LOCAL_ONLY) <= declared


def test_every_host_local_exemption_names_a_real_config_key():
    # The desktop-Preferences parity scan (#635) read the native pages, which went with the GTK
    # window (#2007); the exemptions must still name real keys, never an invention: a declared
    # default, or a key a dedicated module owns (upload storage is not a default).
    import storage_folder

    declared = set(config_defaults.DEFAULTS) | {storage_folder.CONFIG_KEY}
    assert set(settings_catalog.HOST_LOCAL_ONLY) <= declared
    assert not set(settings_catalog.HOST_LOCAL_ONLY) & set(settings_catalog.HOST_CONTROLS)


def test_computer_only_settings_are_listed_read_only_for_the_browser():
    from html import escape

    html = settings_catalog.host_local_html()
    assert 'id="hostLocalSettings"' in html
    for entry in settings_catalog.HOST_LOCAL_ONLY.values():
        assert entry["title"] and entry["reason"]
        assert escape(entry["title"]) in html and escape(entry["reason"]) in html
    assert settings_catalog.host_local_html() in settings_catalog.web_overview_html()


def test_host_file_locations_stay_computer_only():
    # Indirectly referenced host paths must be reasoned, not silently missing.
    assert set(settings_catalog.HOST_LOCAL_ONLY) >= {
        "library_folders", "storage_folder", "subtitle_search_folders", "room_name"}


def test_host_controls_follow_the_desktop_page_and_group_order():
    from html import escape

    html = settings_catalog.host_controls_html()
    pages = [page for page, _groups in settings_catalog.PREFERENCES
             if any(settings_catalog.page_for_group(control["group"]) == page
                    for control in settings_catalog.HOST_CONTROLS.values())]
    assert pages, "no host controls"
    offsets = [html.index(f"<h4>{escape(page)}</h4>") for page in pages]
    assert offsets == sorted(offsets), "browser pages are out of desktop order"
    for key in settings_catalog.HOST_CONTROLS:
        assert f'aria-describedby="hostSetting-{key}-help"' in html


def test_host_playback_and_caption_preferences_persist_and_reach_the_view_layer():
    effects, saved = _RecordingEffects(), []
    cfg = dict(config_defaults.DEFAULTS)
    changes = {
        "quality": "high", "rotation": 180, "aspect_override": "fit",
        "direct": False, "keep_streaming": False, "auto_crop": True,
        "auto_deinterlace": True, "audio": "night", "audio_loudness": "programme",
        "audio_gain": 12, "music_autogain": True,
        "burn_subs": True, "subtitle_style": "large",
    }
    for name, value in changes.items():
        portal_host_ops.settings_update(
            cfg, {"key": name, "value": value}, save=lambda c: saved.append(dict(c)),
            effects=effects)
    assert {name: cfg[name] for name in changes} == changes
    assert cfg["quality_auto"] is False
    assert [event[1:] for event in effects.events if event[0] == "widget"] == list(changes.items())
    assert len(saved) == len(changes)
    assert [event for event in effects.events if event[0] == "saved"] == [("saved", None)] * len(changes)


@pytest.mark.parametrize("value", [-1, 25, "nan", True, None])
def test_host_dialogue_gain_rejects_values_outside_its_documented_range(value):
    with pytest.raises(settings_catalog.HostSettingError, match="number from 0 to 24"):
        settings_catalog.validate_host_setting("audio_gain", value)


def test_web_rotation_select_preserves_integer_preference_type():
    assert settings_catalog.validate_host_setting("rotation", "90") == ("rotation", 90)
    with pytest.raises(settings_catalog.HostSettingError, match="listed options"):
        settings_catalog.validate_host_setting("rotation", "91")



def _update_host():
    """The slice of a host the updater attachment reads: config, session and the room server."""
    return SimpleNamespace(cfg={}, session=None, stream=None,
                           _portal=SimpleNamespace(server=SimpleNamespace(update_runner=None)))


@pytest.mark.parametrize("failure", [ImportError, OSError, SyntaxError])
def test_installed_updater_bootstrap_failure_never_falls_back_to_checkout(tmp_path, monkeypatch, failure):
    import update_action
    import update_managed

    monkeypatch.setattr(portal_host_core, "__file__", str(tmp_path / "src" / "portal_host_core.py"))

    def fail(*args):
        raise failure("private bootstrap error")

    def forbidden(*args, **kwargs):
        pytest.fail("installed runtime selected the checkout updater")

    monkeypatch.setattr(update_managed, "_load_setup_module", fail)
    monkeypatch.setattr(update_action, "UpdateRunner", forbidden)
    window = _update_host()
    portal_host_core.attach_update_runner(window, quit_app=lambda: None)
    runner = window.update_runner
    assert runner is window._portal.server.update_runner
    # #3802: an initialisation failure is retryable ("failed", check again), never
    # a checkout fallback and never an update the user can apply.
    assert runner.check()["state"] == "failed"
    assert not runner.snapshot()["can_update"]
    assert "private bootstrap error" not in runner.snapshot()["message"]
    assert not runner.apply(confirmed=True)["ok"]


def test_checkout_still_selects_checkout_updater(tmp_path, monkeypatch):
    import update_action
    import update_managed

    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(portal_host_core, "__file__", str(tmp_path / "src" / "portal_host_core.py"))

    def forbidden(*args):
        pytest.fail("checkout selected the installed updater")

    monkeypatch.setattr(update_managed, "_load_setup_module", forbidden)
    selected = []

    def checkout(root, **kwargs):
        selected.append(root)
        return object()

    monkeypatch.setattr(update_action, "UpdateRunner", checkout)
    window = _update_host()
    portal_host_core.attach_update_runner(window, quit_app=lambda: None)
    assert selected == [tmp_path]
    assert window.update_runner is window._portal.server.update_runner


def test_language_preferences_are_writable_web_controls():
    key = "preferred_audio_languages"
    assert settings_catalog.validate_host_setting(key, "Japanese, en; xx, ja") == (key, ["jpn", "eng", "xx"])
    assert settings_catalog.validate_host_setting(key, " ") == (key, [])
    assert settings_catalog.validate_host_setting(
        "preferred_subtitle_languages", ["en"]) == ("preferred_subtitle_languages", ["eng"])
    for bad in (5, {"a": 1}, [1], ["en"] * 40):
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting(key, bad)
    assert settings_catalog.host_setting_values({key: ["eng", 7]})[key] == []
    html = settings_catalog.host_controls_html()
    assert 'id="hostSetting-preferred_audio_languages" type="text"' in html


def test_language_overrides_are_a_writable_web_control():
    key = "language_overrides"
    _key, parsed = settings_catalog.validate_host_setting(
        key, "Some Show: audio=fr, en; subs=en | other: subtitles=Japanese")
    assert parsed == {"some show": {"audio": ["fra", "eng"], "subtitles": ["eng"]},
                      "other": {"subtitles": ["jpn"]}}
    assert settings_catalog.validate_host_setting(key, "") == (key, {})
    text = settings_catalog.host_setting_values({key: parsed})[key]
    assert settings_catalog.validate_host_setting(key, text) == (key, parsed)
    for bad in ("no colon", "show: audio", "show: audio=", "show: volume=en", 5, "x" * 9000):
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting(key, bad)
    assert settings_catalog.host_setting_values({key: "junk"})[key] == ""
    assert 'id="hostSetting-language_overrides" type="text"' in settings_catalog.host_controls_html()


def test_subtitle_source_shows_the_saved_external_file_choice():
    """A saved ``subs="pick"`` must display as the external-file option.

    The web catalogue used to list a *subset* of the desktop choices, so a
    ``pick`` value saved by the Folders flow failed validation and silently fell
    back to the default: Settings showed "Automatic" for a setting that was
    really on "Choose a file…".
    """
    assert settings_catalog.validate_host_setting("subs", "pick") == ("subs", "pick")
    assert settings_catalog.host_setting_values({"subs": "pick"})["subs"] == "pick"
    assert settings_catalog.host_setting_values({"subs": "auto"})["subs"] == "auto"
    # Every value the shared desktop row can store is offered, so the select can
    # echo it back instead of landing on the first option.
    html = settings_catalog.host_controls_html()
    select = html[html.index('id="hostSetting-subs"'):]
    select = select[:select.index("</select>")]
    for _label, value in preference_choices.OPTIONS["subs"]:
        assert f'<option value="{value}">' in select, value


def test_hls_port_is_a_bounded_writable_web_control():
    key = "hls_port"
    assert settings_catalog.validate_host_setting(key, 8767) == (key, 8767)
    for bad in (80, 1023, 65536, "x", True):
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting(key, bad)
    assert settings_catalog.host_setting_values({})[key] == 8767
    assert f'id="hostSetting-{key}"' in settings_catalog.host_controls_html()


def test_sleep_fade_seconds_is_a_bounded_writable_web_control():
    import config_defaults
    import sleep_fade

    key = "sleep_fade_seconds"
    for good in (0, 30, 600, "45", 12.0):
        _key, value = settings_catalog.validate_host_setting(key, good)
        assert type(value) is int and sleep_fade.valid_seconds(value) == value
    for bad in (-1, 601, "x", True, float("nan")):
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting(key, bad)
    assert settings_catalog.HOST_CONTROLS[key]["default"] == config_defaults.DEFAULTS[key]
    assert settings_catalog.host_setting_values({})[key] == 30
    assert f'id="hostSetting-{key}" type="number" min="0" max="600" step="1"' in (
        settings_catalog.host_controls_html())
    assert key not in settings_catalog.HOST_LOCAL_ONLY
    assert "Sleep timer fade" not in settings_catalog.host_local_html()


@pytest.mark.parametrize("name,value", [
    ("strip_mode", "manual"), ("strip_bass", 2.0), ("strip_mid", -1.5),
    ("strip_top", 1.0), ("strip_trim", -3.0),
])
def test_guest_writes_the_live_master_eq_and_trim(name, value):
    window = _window(is_host=False)
    values = window._portal_handle("settings_update", {
        "_portal_auth_key": "a" * 64, "key": name, "value": value,
    })
    assert window.saved[-1][name] == value and values[name] == value
    assert set(values) <= settings_catalog.AUDIO_KEYS  # includes the switch to manual
    if name not in ("strip_mode",):
        assert values["strip_mode"] == "manual"


def test_guest_writes_every_audio_control_and_nothing_else():
    window = _window(is_host=False)
    key = "a" * 64
    values = window._portal_handle("settings_update", {
        "_portal_auth_key": key, "key": "eq_bypass", "value": True,
    })
    assert window.saved[-1]["eq_bypass"] is True
    # The reply must not hand a guest the host's ports, update or mesh settings.
    assert set(values) <= settings_catalog.AUDIO_KEYS and "eq_bypass" in values

    writes = len(window.saved)
    for operation, payload in (
            ("settings_update", {"key": "autonext", "value": True}),
            ("settings_update", {"key": "portal_port", "value": 9000}),
            ("settings_update", {"key": "picture_brightness", "value": 1}),
            ("settings_update", {"settings": {"mix": {}, "subtitle": {}}, "key": "eq_bypass"}),
            ("settings_read", {}), ("room_rename", {"name": "Mine"})):
        with pytest.raises(portal_host_ops.PortalRequestError) as refused:
            window._portal_handle(operation, {"_portal_auth_key": key, **payload})
        assert refused.value.status == 403, (operation, payload)
    assert len(window.saved) == writes


@pytest.mark.parametrize("server", [
    _HostServer(False, capabilities=("room:read",)),
    SimpleNamespace(session_key_active=lambda _key: True, session_key_is_host=lambda _key: False),
], ids=["without-room-write", "cannot-check-capability"])
def test_guest_audio_write_needs_room_write(server):
    window = _window(is_host=False)
    window._portal = SimpleNamespace(server=server)
    with pytest.raises(portal_host_ops.PortalRequestError) as refused:
        window._portal_handle("settings_update", {
            "_portal_auth_key": "a" * 64, "key": "eq_bypass", "value": True,
        })
    assert refused.value.status == 403 and not window.saved


@pytest.mark.parametrize("preset", ["house_guest", "view_only"])
def test_each_setting_under_each_room_preset_a_guest_can_hold(preset):
    """#9396: house guests write every audio setting and no other; view-only guests write none."""
    import room_policy
    window = _window(is_host=False)
    window._portal = SimpleNamespace(server=_HostServer(False, room_policy.capabilities_for(preset)))
    written, refused = set(), set()
    for name, value in settings_catalog.host_setting_values({}).items():
        saves = len(window.saved)
        try:
            window._portal_handle("settings_update", {"_portal_auth_key": "a" * 64, "key": name, "value": value})
        except portal_host_ops.PortalRequestError as denied:
            assert denied.status == 403 and len(window.saved) == saves, (name, denied)
            refused.add(name)
        else:
            assert len(window.saved) > saves, name
            written.add(name)
    assert written == (settings_catalog.AUDIO_KEYS if preset == "house_guest" else set())
    assert written | refused == set(settings_catalog.HOST_CONTROLS)


def test_the_guest_audio_keys_are_exactly_the_audio_group_and_the_page_knows_them_all():
    import re

    import portal_page_js
    # Exact: a new Audio-group setting must not widen guest rights without a decision.
    assert settings_catalog.AUDIO_KEYS == {
        "audio",
        "audio_gain",
        "audio_loudness",
        "audio_sync_ms",
        "compressor_attack_ms",
        "compressor_knee_db",
        "compressor_makeup_db",
        "compressor_mix",
        "compressor_output_gain_db",
        "compressor_preset",
        "compressor_ratio",
        "compressor_release_ms",
        "compressor_threshold_db",
        "ducking_db",
        "eq_bands",
        "eq_bypass",
        "eq_preset",
        "language_overrides",
        "music_autogain",
        "preferred_audio_languages",
        "strip_bass",
        "strip_mid",
        "strip_mode",
        "strip_top",
        "strip_trim",
        "subtitle_boost_db",
    }
    assert not settings_catalog.AUDIO_KEYS & settings_catalog.HOST_ADMIN_KEYS
    source = portal_page_js.__file__
    with open(source, encoding="utf-8") as handle:
        pattern = re.compile(re.search(r"const GUEST_AUDIO_KEY=/(.*)/;", handle.read()).group(1))
    assert {key for key in settings_catalog.HOST_CONTROLS if pattern.match(key)} == settings_catalog.AUDIO_KEYS


def test_a_saved_sound_setting_is_announced_in_the_room_status_at_once():
    """#10336: every other open page learns of it from the status it already reads."""
    window = _window()
    window._publish_portal_status()

    def save(key, value):
        window._portal_handle("settings_update", {"_portal_auth_key": "a" * 64, "key": key, "value": value})
        version, published = window._portal_status.peek()
        return version, published["audio_revision"]

    before, first = window._portal_status.peek()[0], window._portal_status.peek()[1]["audio_revision"]
    version, revision = save("compressor_preset", "warm")
    assert version > before and revision != first
    published = []
    publish, window._publish_portal_status = window._publish_portal_status, lambda: published.append(1)
    assert save("auto_shutdown", True) == (version, revision)
    assert save("density", "compact") == (version, revision)
    assert not published, "a host-only save is not announced, not even by an earlier status"
    window._publish_portal_status = publish
    assert save("eq_bypass", True)[1] not in {first, revision}
