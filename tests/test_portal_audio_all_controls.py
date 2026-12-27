"""Exercise every Audio settings mirror, not just a representative slider (#6432).

Use the existing loopback browser fixture and capture the real host change
boundary. This tests UI wiring, not the separate host validation or DSP engine.
Group cases by control kind to avoid a browser launch per catalogue value.
"""
from __future__ import annotations

import pytest

import dialogue_compressor as dc
import settings_catalog
from test_portal_audio_tab_browser import browser, open_advanced, tab  # noqa: F401


def _controls():
    return {key: item for key, item in settings_catalog.HOST_CONTROLS.items()
            if item["group"] == "Audio"}


def _frames(page):
    page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def _mirror(page, key):
    return page.locator("#audioSetting-" + key)


def _clear(page):
    page.evaluate("window.audioSaved = []")


def _show_custom_compressor(page):
    """Compressor controls live in a collapsed details element (#7264)."""
    page.locator("#audioPanel details.audio-custom-compressor").evaluate("(n) => {n.open = true}")
    page.locator("#audioSetting-compressor_threshold_db").wait_for(state="visible")
    _frames(page)


def _show_precision_tone(page):
    """Master tone mirrors sit in the closed precision disclosure (#9494)."""
    page.locator("#audioPanel details.audio-legacy-tone > summary").click()
    page.locator("#audioSetting-strip_mode").wait_for(state="visible")
    _frames(page)


def _eventually(page, check, what, seconds=5.0):
    """Poll `check` so a loaded host's late echo is not read as a wiring failure."""
    waited = 0.0
    while True:
        try:
            if check():
                return
        except Exception:  # noqa: BLE001 - a detached/re-rendered node is retried
            pass
        if waited >= seconds:
            raise AssertionError(what)
        page.evaluate("() => new Promise((done) => setTimeout(done, 50))")  # poll step, not a fixed wait
        waited += 0.05


def _saved(page, key, value):
    _eventually(page, lambda: page.evaluate("window.audioSaved") == [[key, value]], key)
    assert page.evaluate("window.audioSaved") == [[key, value]], key
    actual = page.locator("#hostSetting-" + key)
    if isinstance(value, bool):
        assert actual.is_checked() == value, key
    else:
        assert actual.input_value() == value, key
    _frames(page)


def test_every_choice_and_boolean_routes_exactly_once(tab):  # noqa: F811
    page = tab()
    open_advanced(page)  # artisan controls sit behind Advanced… (#8362)
    _show_precision_tone(page)
    for key, item in _controls().items():
        control = _mirror(page, key)
        if item["kind"] == "choice":
            choices = [str(value) for _, value in settings_catalog._choices_for(key, item)]
            assert len(choices) >= 2, key
            initial = control.input_value()
            # Visit every choice, including the original one, with a genuine change.
            for value in [v for v in choices if v != initial] + [initial]:
                _clear(page)
                control.select_option(value)
                _saved(page, key, value)
        elif item["kind"] == "boolean":
            initial = control.is_checked()
            for value in (not initial, initial):
                _clear(page)
                control.set_checked(value)
                _saved(page, key, value)


def test_every_numeric_slider_has_preview_bounds_step_and_single_commit(tab):  # noqa: F811
    page = tab()
    open_advanced(page)  # artisan controls sit behind Advanced… (#8362)
    _show_precision_tone(page)
    _show_custom_compressor(page)
    for key, item in _controls().items():
        if item["kind"] != "number":
            continue
        box = _mirror(page, key)
        slider = page.locator('[data-audio-range="audioSetting-' + key + '"]')
        low, high, step = (float(item[name]) for name in ("min", "max", "step"))
        assert float(slider.get_attribute("min")) == low, key
        assert float(slider.get_attribute("max")) == high, key
        assert float(slider.get_attribute("step")) == step, key
        for value in (low, high, low + step):
            _clear(page)
            # Read the mirrored number in the same task as the input event: the panel
            # re-syncs from the stubbed host on its own timer (#7264).
            preview = slider.evaluate("""(node, value) => {
                node.focus(); node.value = String(value);
                node.dispatchEvent(new Event('input', {bubbles:true}));
                return document.getElementById(node.dataset.audioRange).value;
            }""", value)
            assert float(preview) == value, key
            assert page.evaluate("window.audioSaved") == [], key
            slider.dispatch_event("change")
            _saved(page, key, slider.input_value())
        # Exercise actual keyboard increment as well as the pointer event route.
        _clear(page)
        slider.focus()
        slider.press("ArrowRight")
        _eventually(page, lambda box=box, low=low, step=step: abs(float(box.input_value()) - (low + 2 * step)) < 1e-4, key)
        assert float(box.input_value()) == pytest.approx(low + 2 * step), key
        _saved(page, key, slider.input_value())
        # Typed number entry uses the very same host authority.
        _clear(page)
        box.fill(str(high))
        box.press("Tab")
        _saved(page, key, box.input_value())
        assert float(slider.input_value()) == high, key


def test_every_text_setting_routes_value_and_empty_reset(tab):  # noqa: F811
    page = tab()
    open_advanced(page)  # artisan controls sit behind Advanced… (#8362)
    examples = {"languages": "fr, en", "overrides": "some show: audio=ja, en; subs=en"}
    for key, item in _controls().items():
        if item["kind"] not in examples:
            continue
        box = _mirror(page, key)
        for value in (examples[item["kind"]], ""):
            _clear(page)
            box.fill(value)
            box.press("Tab")
            _saved(page, key, value)


def test_every_mirror_has_detailed_help_and_matching_slider_help(tab):  # noqa: F811
    page = tab()
    open_advanced(page)  # artisan controls sit behind Advanced… (#8362)
    _show_custom_compressor(page)
    keys = _controls()
    mirrors = page.locator("#audioPanel [data-audio-mirror]")
    assert mirrors.count() == len(keys)
    for key, item in keys.items():
        control = _mirror(page, key)
        hint = control.get_attribute("aria-describedby")
        assert hint == "audioSetting-" + key + "-help"
        help_node = page.locator("#" + hint)
        text = help_node.text_content()
        assert text and item["description"] in text and "Default:" in text and "Applies" in text, key
        expected = text + " Unavailable now: the host setting is currently unavailable or being saved." if control.is_disabled() else text
        assert control.get_attribute("data-tip") == text, key
        assert control.get_attribute("title") == expected, key
        # The per-row Help disclosure is gone (#8362): the same text is the row tooltip, with the why-sentence.
        assert help_node.locator("..").get_attribute("title") == text and "Why use it:" in text, key
        if item["kind"] == "number":
            slider = page.locator('[data-audio-range="audioSetting-' + key + '"]')
            assert slider.get_attribute("aria-describedby") == hint, key
            expected_slider = text + " Unavailable now: the host setting is currently unavailable or being saved." if slider.is_disabled() else text
            assert slider.get_attribute("data-tip") == text, key
            assert slider.get_attribute("title") == expected_slider, key


def test_every_mirror_refuses_disabled_or_guest_host_even_on_synthetic_change(tab):  # noqa: F811
    page = tab()
    open_advanced(page)  # artisan controls sit behind Advanced… (#8362)
    for key in _controls():
        host = page.locator("#hostSetting-" + key)
        control = _mirror(page, key)
        before = host.evaluate("(n) => [n.value, n.checked]")
        host.evaluate("(n) => {n.disabled = true}")
        _frames(page)
        assert control.is_disabled(), key
        _clear(page)
        control.dispatch_event("change")
        assert page.evaluate("window.audioSaved") == [], key
        assert host.evaluate("(n) => [n.value, n.checked]") == before, key
        host.evaluate("(n) => {n.disabled = false}")
        _frames(page)
        assert control.is_enabled(), key
    page.locator("#hostSettingsControls").evaluate("(n) => {n.hidden = true}")
    _frames(page)
    assert page.locator("#audioShaping").is_hidden()
    assert page.locator("#audioShapingGuest").is_visible()
    _clear(page)
    for key in _controls():
        _mirror(page, key).dispatch_event("change")
    assert page.evaluate("window.audioSaved") == []


def test_every_compressor_preset_readout_matches_canonical_values(tab):  # noqa: F811
    page = tab()
    open_advanced(page)  # artisan controls sit behind Advanced… (#8362)
    control = _mirror(page, "compressor_preset")
    for key in dc.PRESETS:
        control.select_option(key)
        visible = page.locator("#audioPreset-" + key)
        visible.wait_for(state="visible")
        values = dc.settings_for(key)
        expected = {
            "Threshold": f"{values['threshold_db']:g} dB",
            "Ratio": f"{values['ratio']:g}:1",
            "Attack": f"{values['attack_ms']:g} ms",
            "Release": f"{values['release_ms']:g} ms",
            "Knee": f"{values['knee_db']:g} dB",
            "Mix": f"{values['mix'] * 100:g}%",
            "Makeup": f"{values['makeup_db']:g} dB",
            "Output": f"{values['output_gain_db']:g} dB",
        }
        assert dict(zip(visible.locator("dt").all_text_contents(),
                        visible.locator("dd").all_text_contents())) == expected, key
        assert page.locator("#audioPresetDetails .audio-preset-summary:visible").count() == 1
    control.select_option("legacy")
    page.locator("#audioPresetDetails").wait_for(state="hidden")
