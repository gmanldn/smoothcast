"""Audio tab in a real browser (#5522): layout, touch targets, sliders, reset and meters.

Loopback room, no receiver. Host settings are stood in by filling the real
Settings inputs the tab mirrors; their ``change`` events are captured before the
page's save handler, so the test sees exactly what the tab would have saved.
"""
from __future__ import annotations

import pytest

from test_portal_live_external import ExternalRoom, sync_playwright

SETTLED = "() => document.fonts.ready.then(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))))"  # fonts loaded + two frames: layout and transitions-start have run

FILL = """() => {
  window.audioSaved = [];
  addEventListener('change', event => {
    const id = event.target && event.target.id || '';
    if (!id.startsWith('hostSetting-')) return;
    event.stopImmediatePropagation();
    window.audioSaved.push([id.slice(12), event.target.type === 'checkbox' ? event.target.checked : event.target.value]);
  }, true);
  const set = (key, value) => { const n = document.getElementById('hostSetting-' + key);
    n.disabled = false; if (n.type === 'checkbox') n.checked = !!value; else n.value = value; };
  set('strip_mode', 'manual'); set('strip_bass', '3'); set('strip_mid', '0'); set('strip_top', '-1.5'); set('strip_trim', '0');
  set('audio', 'dialogue'); set('compressor_preset', 'legacy'); set('audio_gain', '6'); set('audio_loudness', 'off'); set('music_autogain', true);
  for(const [name,value] of Object.entries({threshold_db:-30,ratio:3,attack_ms:10,release_ms:120,knee_db:6,mix:1,makeup_db:4.5,output_gain_db:0}))set('compressor_'+name,String(value));
  window.audioRestored=[];
  window.scRestoreCompressorSnapshot=async snapshot=>{
    window.audioRestored.push(snapshot);
    for(const [name,value] of Object.entries(snapshot.parameters))set('compressor_'+name,String(value));
    set('compressor_preset','custom');window.audioSaved.push(['compressor_preset','custom']);
    window.scAudioTabSync();return true;
  };
  set('preferred_audio_languages', 'en, ja'); set('language_overrides', '');
  document.getElementById('hostSettingsStatus').textContent = 'Saved on this computer.';
}"""


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    with sync_playwright() as pw:
        try:
            instance = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium is not installed: {exc}")
        yield instance
        instance.close()


HOLD_METERS = """() => {
  const real = window.renderLevels;
  window.renderLevels = () => {};  // the page's own status poll
  window.pushLevels = real;        // the test's readings, through the real renderer
}"""


def hold_meters(page):
    """The loopback room reports no levels, so any status poll wipes an injected reading (#5522)."""
    page.evaluate(HOLD_METERS)


def open_advanced(page):
    """The artisan controls sit behind the pane's Advanced… disclosure (#8362)."""
    page.locator("#audioAdvancedToggle").click()
    page.locator("#audioShapingAdvanced").wait_for(state="visible")


@pytest.fixture()
def tab(browser):
    room = ExternalRoom()
    opened = []

    def open_tab(width=1180, height=1000, scheme="dark"):
        context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://{room.rig.host}/", wait_until="domcontentloaded")
        page.locator("#name").fill("Owner")
        page.locator("#loginForm button").click()
        page.locator("#dashboard").wait_for()
        page.evaluate(FILL)
        page.locator('nav a[href="#audioPanel"]').click()
        page.locator("#audioHeading").wait_for()
        page.wait_for_function("() => document.getElementById('audioSetting-strip_bass').value === '3'")
        opened.append((context, errors))
        return page

    yield open_tab
    for context, errors in opened:
        context.close()
        assert not errors, errors
    room.close()


@pytest.mark.parametrize("width,scheme", [(320, "dark"), (390, "light"), (768, "dark"), (1180, "light")])
def test_tab_fits_every_width_with_real_touch_targets_and_a_home_route(tab, width, scheme):
    page = tab(width, 900, scheme)
    seen = page.evaluate("""() => {
      const panel = document.getElementById('audioPanel'), box = panel.getBoundingClientRect();
      const small = [], outside = [];
      for (const node of panel.querySelectorAll('button,select,input:not([type=checkbox])')) {
        const r = node.getBoundingClientRect();
        if (!r.width || !r.height || !node.checkVisibility()) continue;
        if (r.height < 43.5) small.push(node.id || node.textContent.trim() || node.dataset.audioRange);
        if (r.left < box.left - 1 || r.right > box.right + 1) outside.push(node.id || node.dataset.audioRange);
      }
      const cards = [...panel.querySelectorAll('.audio-card:not([hidden]) h3 span:first-child')].filter(n => n.checkVisibility()).map(n => n.textContent);
      return {sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth, small, outside, cards,
        home: !!document.querySelector('header a[href="#homePanel"],header [data-home],#homeButton,.masthead a[href="#homePanel"]')
          || [...document.querySelectorAll('header a,header button')].some(n => /home/i.test(n.textContent + (n.getAttribute('aria-label') || ''))),
        guest: document.getElementById('audioShapingGuest').hidden, later: document.getElementById('audioLaterHeading').checkVisibility(), height: Math.round(box.height)};
    }""")
    assert seen["sideways"] <= 0 and not seen["small"] and not seen["outside"], seen
    assert seen["cards"] == ["Channel EQ", "Dialog Compressor", "This film", "Audio Settings"], seen  # artisan cards stay behind Advanced…
    assert seen["home"] and seen["guest"] and not seen["later"], seen
    assert seen["height"] < (2300 if width < 700 else 1500), seen  # compact when closed (#8362); it was 3600 desktop / 6800 phone
    open_advanced(page)
    assert page.evaluate("document.getElementById('audioLaterHeading').checkVisibility()")
    assert [n.strip() for n in page.locator("#audioShapingAdvanced .audio-card h3 span:first-child").all_text_contents()] == [
        "Equaliser and tone detail", "Compressor detail", "Gain and loudness", "Dialogue and timing"]
    assert page.locator("#audioShapingStatus").text_content() == "Saved on this computer."


def test_slider_keyboard_typing_and_reset_save_once_through_the_settings_inputs(tab):
    page = tab()
    open_advanced(page)
    page.locator(".audio-legacy-tone summary").click()
    slider = page.locator('[data-audio-range="audioSetting-strip_bass"]')
    assert slider.input_value() == "3" and slider.get_attribute("aria-label") == "Bass (dB) slider"
    slider.focus()
    page.keyboard.press("ArrowRight")  # one step of 0.5 dB
    assert page.locator("#audioSetting-strip_bass").input_value() == "3.5"
    assert page.evaluate("window.audioSaved") == [["strip_bass", "3.5"]]
    box = page.locator("#audioSetting-strip_top")
    box.fill("2")
    box.press("Tab")
    page.wait_for_function("() => document.querySelector('[data-audio-range=audioSetting-strip_top]').value === '2'")
    assert page.evaluate("window.audioSaved")[-1] == ["strip_top", "2"]
    reset = page.locator("#audioToneReset")
    assert reset.is_enabled()
    reset.click()
    page.wait_for_function("() => document.getElementById('audioToneReset').disabled")
    assert page.evaluate("window.audioSaved")[2:] == [["strip_bass", "0"], ["strip_top", "0"]]  # mid and trim were already 0
    assert page.locator("#audioSetting-strip_bass").input_value() == "0"
    page.locator("#audioSetting-audio").select_option("night")
    page.locator("#audioSetting-music_autogain").uncheck()
    assert page.evaluate("window.audioSaved")[-2:] == [["audio", "night"], ["music_autogain", False]]
    assert page.evaluate("document.getElementById('hostSetting-audio').value") == "night"


def test_meters_follow_the_live_meter_and_show_nothing_they_were_not_given(tab):
    page = tab()
    hold_meters(page)
    assert page.locator("#audioLevels").text_content() in ("No level reading yet", "Metering unavailable")
    assert page.evaluate("getComputedStyle(document.getElementById('audioMeterL')).height") == "0px"
    page.evaluate("pushLevels({l:-30,r:-12,peak_l:-20,peak_r:-6,floor:-60,clip:false})")
    page.wait_for_function("() => document.getElementById('audioMeter').classList.contains('live')")
    page.wait_for_function("""() => { const h = id => document.getElementById(id).getBoundingClientRect().height;
      const t = document.querySelector('#audioMeter .audio-meter-track').getBoundingClientRect().height;
      return t > 0 && Math.abs(h('audioMeterL') / t - 0.5) < 0.03 && Math.abs(h('audioMeterR') / t - 0.8) < 0.03; }""", timeout=20000)  # bar width transition finished
    seen = page.evaluate("""() => { const w = id => document.getElementById(id).getBoundingClientRect().height;
      const track = document.querySelector('#audioMeter .audio-meter-track').getBoundingClientRect().height;
      return {left: w('audioMeterL') / track, right: w('audioMeterR') / track,
              text: document.getElementById('audioLevels').textContent, clip: document.getElementById('audioClip').hidden}; }""")
    assert abs(seen["left"] - 0.5) < 0.03 and abs(seen["right"] - 0.8) < 0.03, seen  # -30 and -12 dB on a -60 dB floor
    assert seen["text"] == "Left -30 dB, right -12 dB" and seen["clip"], seen
    page.evaluate("pushLevels({l:-1,r:0,peak_l:0,peak_r:0,floor:-60,clip:true})")
    page.wait_for_function("() => !document.getElementById('audioClip').hidden")
    assert page.evaluate("document.getElementById('audioMeter').classList.contains('clipping')")
    page.evaluate("pushLevels(null)")
    page.wait_for_function("() => !document.getElementById('audioMeter').classList.contains('live')")
    assert page.locator("#audioLevels").text_content() == "Metering unavailable"
    assert page.locator("#audioClip").is_hidden()


def test_volume_and_mute_drive_the_live_controls_and_nothing_repaints_off_tab(tab):
    page = tab()
    hold_meters(page)
    assert page.locator("#audioVolumeText").text_content() == page.locator("#volumeText").text_content()
    assert page.locator("#audioVolume").is_enabled() == page.evaluate("!document.getElementById('volume').disabled")
    page.locator('nav a[href="#homePanel"]').click()
    page.wait_for_function("() => document.getElementById('dashboard').getAttribute('data-room-blade') !== 'audioPanel'")
    page.evaluate(SETTLED)  # let any frame queued while the tab was still shown run first
    page.evaluate("pushLevels({l:-6,r:-6,peak_l:-6,peak_r:-6,floor:-60,clip:false})")
    page.evaluate(SETTLED)
    assert page.evaluate("document.getElementById('audioMeterL').style.getPropertyValue('--level')") != "90%"
    page.locator('nav a[href="#audioPanel"]').click()
    page.wait_for_function("() => document.getElementById('audioMeterL').style.getPropertyValue('--level') === '90%'")


def test_desktop_console_matches_approved_module_order_and_meter_geometry(tab):
    page = tab(1440, 1000, "dark")
    boxes = page.evaluate("""() => {
      const box = id => document.getElementById(id).closest('section').getBoundingClientRect().toJSON();
      const settings = document.getElementById('audioLanguageHeading').closest('.audio-settings').getBoundingClientRect().toJSON();
      return {eq:box('audioToneHeading'), comp:box('audioVoiceHeading'),
              master:box('audioNowHeading'), settings};
    }""")
    eq, comp, master, settings = (boxes[k] for k in ("eq", "comp", "master", "settings"))
    assert abs(eq["x"] - comp["x"]) < 2 and abs(eq["y"] - master["y"]) < 2
    assert eq["right"] <= master["left"] and eq["bottom"] <= comp["top"]
    assert settings["top"] >= comp["bottom"] - 1 and settings["width"] >= eq["width"] - 2
    assert master["height"] < page.viewport_size["height"]
    # Approved proportions: EQ+master about 1203:289 wide, the master remains beside settings (owner 18 Dec).
    assert 3.4 < eq["width"] / master["width"] < 5, boxes
    assert abs(settings["left"] - eq["left"]) <= 2 and settings["right"] <= master["left"] + 1, boxes
    assert not page.locator("#audioToneGraph").is_visible()


def test_graph_drag_previews_then_saves_one_real_setting(tab):
    page = tab(1440, 1000, "dark")
    open_advanced(page)
    page.locator(".audio-legacy-tone summary").click()
    graph = page.locator("#audioToneGraph")
    graph.scroll_into_view_if_needed()
    bounds = graph.bounding_box()
    assert bounds is not None
    x = bounds["x"] + bounds["width"] / 6
    y = bounds["y"] + bounds["height"] * 0.4
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, bounds["y"] + bounds["height"] * 0.3)
    assert page.evaluate("window.audioSaved") == []
    page.mouse.up()
    assert page.evaluate("window.audioSaved") == [["strip_bass", "6"]]
    assert page.locator("#audioSetting-strip_bass").input_value() == "6"


def test_graph_does_not_commit_over_a_changed_host_setting(tab):
    page = tab(1440, 1000, "dark")
    open_advanced(page)
    page.locator(".audio-legacy-tone summary").click()
    graph = page.locator("#audioToneGraph")
    graph.scroll_into_view_if_needed()
    bounds = graph.bounding_box()
    assert bounds is not None
    x = bounds["x"] + bounds["width"] / 6
    y = bounds["y"] + bounds["height"] * 0.4
    page.mouse.move(x, y)
    page.mouse.down()
    page.evaluate("document.getElementById('hostSetting-strip_bass').value = '-2'")
    page.mouse.move(x, bounds["y"] + bounds["height"] * 0.3)
    page.mouse.up()
    assert page.evaluate("window.audioSaved") == []
    assert page.evaluate("document.getElementById('hostSetting-strip_bass').value") == "-2"
    page.wait_for_function("() => document.getElementById('audioSetting-strip_bass').value === '-2'")


def test_compressor_console_uses_only_aligned_analysis_and_clears_missing_data(tab):
    page = tab(1440, 1000, "dark")
    hold_meters(page)
    open_advanced(page)
    assert page.locator("#audioDynGain").text_content() == "Unavailable"
    assert page.locator("#audioDynNeedle").is_hidden()
    page.evaluate("""pushLevels({l:-24,r:-18,peak_l:-6,peak_r:-6,clip:false,floor:-60,
      dynamics:{in_l:-36,in_r:-30,out_l:-24,out_r:-18,net_gain_db:12}})""")
    page.wait_for_function("() => document.getElementById('audioDynGain').textContent === '+12.0 dB'")
    angle = float(page.locator("#audioDynNeedle").get_attribute("transform").split("(")[1].split()[0])
    assert angle == pytest.approx(32.4)
    seen = page.evaluate("""() => ['InL','InR','OutL','OutR'].map(id =>
      document.getElementById('audioDyn'+id).style.getPropertyValue('--level'))""")
    assert [float(value.rstrip("%")) for value in seen] == [40, 50, 60, 70]
    page.evaluate("""pushLevels({l:-24,r:-18,peak_l:-6,peak_r:-6,clip:false,floor:-60,
      dynamics:{in_l:-12,in_r:-9,out_l:-24,out_r:-18,net_gain_db:-8}})""")
    page.wait_for_function("() => document.getElementById('audioDynGain').textContent === '-8.0 dB'")
    assert float(page.locator("#audioDynNeedle").get_attribute("transform").split("(")[1].split()[0]) < 0
    page.evaluate("pushLevels({l:-20,r:-20,peak_l:-10,peak_r:-10,clip:false,floor:-60})")
    page.wait_for_function("() => document.getElementById('audioDynGain').textContent === 'Unavailable'")
    assert page.locator("#audioDynNeedle").is_hidden()
    assert page.evaluate("document.getElementById('audioDynInL').style.getPropertyValue('--level')") == "0%"
    page.evaluate("pushLevels(null)")
    assert page.locator("#audioDynNeedle").is_hidden()


def _reduction_state(page):
    return page.evaluate("""() => ({
      text: document.getElementById('audioDynReduction').textContent,
      hidden: document.getElementById('audioDynReductionNeedle').hasAttribute('hidden'),
      transform: document.getElementById('audioDynReductionNeedle').getAttribute('transform')})""")


def test_gain_reduction_needle_needs_the_capability_and_matching_fences(tab):
    page = tab(1440, 1000, "dark")
    hold_meters(page)
    open_advanced(page)
    base = "in_l:-30,in_r:-30,out_l:-34,out_r:-34,net_gain_db:-4"
    fence = "source:'abc',position:1.5,generation:3"

    def push(extra, caps="{net_gain_db:true,gain_reduction_db:true}"):
        page.evaluate("pushLevels({l:-24,r:-18,peak_l:-6,peak_r:-6,clip:false,floor:-60,"
                      "dynamics:{" + base + "," + fence + ",capabilities:" + caps + "," + extra + "}})")
        page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")

    assert _reduction_state(page) == {"text": "Unavailable", "hidden": True, "transform": None}
    push("gain_reduction_db:6")
    state = _reduction_state(page)
    assert state["text"] == "6.0 dB" and not state["hidden"]
    low = float(state["transform"].split("(")[1].split()[0])
    push("gain_reduction_db:18")
    assert float(_reduction_state(page)["transform"].split("(")[1].split()[0]) > low
    push("gain_reduction_db:99")      # clamped to the dial, still the true number
    assert _reduction_state(page)["text"] == "99.0 dB"
    # Capability false, field absent, negative or non-numeric: never drawn.
    push("gain_reduction_db:6", caps="{net_gain_db:true,gain_reduction_db:false}")
    assert _reduction_state(page)["hidden"] and _reduction_state(page)["text"] == "Unavailable"
    push("", caps="{net_gain_db:true,gain_reduction_db:true}")
    assert _reduction_state(page)["hidden"] and _reduction_state(page)["text"] == "Unavailable"
    push("gain_reduction_db:-3")
    assert _reduction_state(page)["hidden"]
    push("gain_reduction_db:'6'")
    assert _reduction_state(page)["hidden"]
    # Net gain keeps working when the compressor reading is unavailable.
    assert page.locator("#audioDynGain").text_content() == "-4.0 dB"
    # Missing or malformed fences: no compressor reading.
    page.evaluate("""pushLevels({l:-24,r:-18,peak_l:-6,peak_r:-6,clip:false,floor:-60,
      dynamics:{in_l:-30,in_r:-30,out_l:-34,out_r:-34,net_gain_db:-4,gain_reduction_db:6,
      capabilities:{gain_reduction_db:true}}})""")
    page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    assert _reduction_state(page)["hidden"]
    # A different source within the same generation contradicts the fence.
    push("gain_reduction_db:6")
    assert not _reduction_state(page)["hidden"]
    fence = "source:'zzz',position:1.6,generation:3"
    push("gain_reduction_db:6")
    assert _reduction_state(page)["hidden"]
    fence = "source:'zzz',position:0.1,generation:4"
    push("gain_reduction_db:6")
    assert not _reduction_state(page)["hidden"]
    page.evaluate("pushLevels(null)")
    page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    assert _reduction_state(page)["hidden"] and _reduction_state(page)["text"] == "Unavailable"


def test_compressor_presets_use_real_settings_and_show_the_actual_parameters(tab):
    page = tab(1440, 1000, "dark")
    open_advanced(page)
    selector = page.locator("#audioSetting-compressor_preset")
    assert selector.input_value() == "legacy"
    assert page.locator("#audioPresetDetails").is_hidden()
    selector.select_option("broadcast")
    assert page.evaluate("window.audioSaved") == [["compressor_preset", "broadcast"]]
    page.locator("#audioPreset-broadcast").wait_for(state="visible")
    assert "-24 dB" in page.locator("#audioPreset-broadcast").inner_text()
    assert "3.5:1" in page.locator("#audioPreset-broadcast").inner_text()
    selector.select_option("warm")
    page.locator("#audioPreset-broadcast").wait_for(state="hidden")
    page.locator("#audioPreset-warm").wait_for(state="visible")
    assert "2:1" in page.locator("#audioPreset-warm").inner_text()
    selector.select_option("late_night")
    page.locator("#audioPreset-late_night").wait_for(state="visible")
    assert "5:1" in page.locator("#audioPreset-late_night").inner_text()
    page.locator("#audioSetting-audio").select_option("night")
    page.locator("#audioPresetDetails").wait_for(state="hidden")


def test_preset_navigation_and_ab_drive_the_real_setting(tab):
    page = tab(1440, 1000, "dark")
    open_advanced(page)
    selector = page.locator("#audioSetting-compressor_preset")
    selector.select_option("broadcast")
    page.locator("#audioPresetNav").wait_for(state="visible")
    page.locator("#audioPresetNext").click()
    assert selector.input_value() == "warm"
    page.locator("#audioPresetPrev").click()
    page.locator("#audioPresetPrev").click()
    assert selector.input_value() == "dialogue_spikes"
    page.locator("#audioPresetPrev").click()
    assert selector.input_value() == "legacy"
    page.locator("#audioPresetPrev").click()
    assert selector.input_value() == "custom"  # wraps to the last option, the saved Custom preset (#6225)
    assert page.locator("#audioAbALoad").is_disabled()
    assert "empty" in page.locator("#audioAbALoad").inner_text()
    page.locator("#audioAbAStore").click()
    page.locator("#hostSetting-compressor_threshold_db").evaluate("(n) => {n.value = '-12'}")
    selector.select_option("late_night")
    page.locator("#audioAbBStore").click()
    page.locator("#audioAbALoad").click()
    page.wait_for_function("() => document.getElementById('audioSetting-compressor_preset').value === 'custom'")
    restored = page.evaluate("window.audioRestored")
    assert len(restored) == 1 and restored[0]["parameters"]["threshold_db"] == -30
    assert restored[0]["expected"]["parameters"]["threshold_db"] == -12
    page.locator("#audioAbBLoad").click()
    assert selector.input_value() == "late_night"
    saved = [value for key, value in page.evaluate("window.audioSaved") if key == "compressor_preset"]
    assert saved[-2:] == ["custom", "late_night"]
    page.locator("#audioSetting-audio").select_option("night")
    page.locator("#audioPresetNav").wait_for(state="hidden")


@pytest.mark.parametrize("width", [320, 768, 1280])
def test_console_modules_follow_approved_order_without_overflow_and_meters_are_labelled(tab, width):
    page = tab(width, 900, "dark")
    hold_meters(page)
    page.evaluate("pushLevels({l:-30,r:-12,peak_l:-20,peak_r:-6,floor:-60,clip:false})")
    page.wait_for_function("() => document.getElementById('audioMeter').classList.contains('live')")
    seen = page.evaluate("""() => {
      const box = id => document.getElementById(id).closest('section').getBoundingClientRect().toJSON();
      const m = {eq: box('audioToneHeading'), comp: box('audioVoiceHeading'), master: box('audioNowHeading'), settings: box('audioLanguageHeading')};
      const meter = side => { const n = document.getElementById('audioTrack' + side);
        return {role: n.getAttribute('role'), label: n.getAttribute('aria-label'), now: n.getAttribute('aria-valuenow')}; };
      return {m, l: meter('L'), r: meter('R'), sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth};
    }""")
    m = seen["m"]
    assert seen["sideways"] <= 0, seen
    assert seen["l"] == {"role": "meter", "label": "Left channel output level", "now": "50"}, seen
    assert seen["r"] == {"role": "meter", "label": "Right channel output level", "now": "80"}, seen
    if width <= 760:
        assert m["settings"]["top"] >= m["master"]["bottom"] - 1, seen
    if width <= 760:  # one column: tone, compressor, master, settings
        assert m["eq"]["bottom"] <= m["comp"]["top"] + 1 and m["comp"]["bottom"] <= m["master"]["top"] + 1, seen
    else:  # master module sits to the right of the EQ and compressor
        assert m["eq"]["right"] <= m["master"]["left"] + 1 and m["comp"]["right"] <= m["master"]["left"] + 1, seen
    page.evaluate("pushLevels(null)")
    page.wait_for_function("() => !document.getElementById('audioMeter').classList.contains('live')")
    assert page.evaluate("document.getElementById('audioTrackL').hasAttribute('aria-valuenow')") is False


@pytest.mark.parametrize("width", [320, 768, 1280])
def test_console_controls_are_named_and_focus_follows_module_order(tab, width):
    page = tab(width, 900, "dark")
    seen = page.evaluate("""() => {
      const panel = document.getElementById('audioPanel');
      const visible = n => { const r = n.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(n).visibility !== 'hidden'; };
      const name = n => (n.getAttribute('aria-label') || (n.labels && [...n.labels].map(l => l.textContent).join(' ')) || n.title
        || (n.getAttribute('aria-labelledby') || '').split(' ').map(i => (document.getElementById(i) || {}).textContent || '').join(' ')
        || n.textContent || '').trim();
      const controls = [...panel.querySelectorAll('button,select,input,[tabindex]')].filter(visible);
      const unnamed = controls.filter(n => !name(n)).map(n => n.id || n.outerHTML.slice(0, 60));
      const positive = controls.filter(n => n.tabIndex > 0).map(n => n.id);
      const order = ['audioToneHeading', 'audioVoiceHeading', 'audioNowHeading', 'audioLanguageHeading']
        .map(id => document.getElementById(id).closest('section'));
      const tabbable = controls.filter(n => n.tabIndex >= 0 && !n.disabled);
      const modules = tabbable.map(n => order.findIndex(s => s.contains(n))).filter(i => i >= 0);
      return {unnamed, positive, modules, count: tabbable.length};
    }""")
    assert not seen["unnamed"] and not seen["positive"], seen
    # EQ, compressor, master, then settings: DOM and keyboard order agree (#6223).
    assert seen["count"] > 0 and seen["modules"] == sorted(seen["modules"]), seen
    assert page.evaluate("""() => { const f = id => document.getElementById(id).closest('section');
      const ids = ['audioToneHeading', 'audioVoiceHeading', 'audioNowHeading', 'audioLanguageHeading'].map(f);
      return ids.every((n, i) => i === 0 || (ids[i - 1].compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING)); }""")


def test_reduced_motion_stops_meter_animation(tab):
    page = tab(1280, 900, "dark")
    hold_meters(page)
    page.emulate_media(reduced_motion="reduce")
    page.evaluate("pushLevels({l:-30,r:-12,peak_l:-20,peak_r:-6,floor:-60,clip:false})")
    page.wait_for_function("() => document.getElementById('audioMeter').classList.contains('live')")
    durations = page.evaluate("""() => [...document.querySelectorAll('#audioPanel *')]
      .map(n => getComputedStyle(n)).filter(s => parseFloat(s.transitionDuration) > 0 || (s.animationName !== 'none' && parseFloat(s.animationDuration) > 0))
      .length""")
    assert durations == 0


def test_idle_meters_claim_no_reading_and_not_yet_features_offer_no_controls(tab):
    """DOM replacement for the old markup-string checks (#6228): what the user can see and reach."""
    page = tab()
    seen = page.evaluate("""() => {
      const q = id => document.getElementById(id);
      const mirrored = [['audioMeterL', 'levelsL'], ['audioMeterR', 'levelsR'],
                        ['audioMeterPeakL', 'levelsPeakL'], ['audioMeterPeakR', 'levelsPeakR']]
        .map(([mine, theirs]) => [document.querySelectorAll('#' + mine).length, !!q(theirs)]);
      const later = q('audioLaterHeading').closest('section');
      return {mirrored, text: q('audioLevels').textContent, role: q('audioLevels').getAttribute('role'),
        clipHidden: q('audioClip').hidden, clipVisible: q('audioClip').offsetHeight > 0,
        barHeights: ['audioMeterL', 'audioMeterR'].map(id => q(id).getBoundingClientRect().height),
        laterText: later.textContent, laterControls: later.querySelectorAll('input,select,button,textarea,[tabindex]').length};
    }""")
    assert all(count == 1 and real for count, real in seen["mirrored"]), seen
    assert seen["text"] in ("No level reading yet", "Metering unavailable") and seen["role"] == "status", seen
    assert seen["clipHidden"] and not seen["clipVisible"] and seen["barHeights"] == [0, 0], seen
    assert "Not in the browser yet" in seen["laterText"] and seen["laterControls"] == 0, seen


def test_console_measured_bounds_at_reference_1672x941_and_forced_colours(tab):
    page = tab(1672, 941, "dark")
    open_advanced(page)
    page.evaluate(SETTLED)
    measured = page.evaluate("""() => {
      const rect = n => n.getBoundingClientRect().toJSON();
      const sec = id => rect(document.getElementById(id).closest('section'));
      const eqEditor = document.getElementById('audioEqEditor');
      const cards = [...document.querySelectorAll('#audioPanel .audio-card:not([hidden])')].map(rect);
      return {eq: sec('audioToneHeading'), comp: sec('audioVoiceHeading'), master: sec('audioNowHeading'),
        eqEditorRow: rect(eqEditor.closest('.audio-row')),
        settings: rect(document.getElementById('audioLanguageHeading').closest('.audio-settings')),
        cards, vw: document.documentElement.clientWidth,
        sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        clipped: [...document.querySelectorAll('#audioPanel .audio-card, #audioPanel .audio-console')]
          .filter(n => n.scrollWidth > n.clientWidth + 1).map(n => n.className)};
    }""")
    eq, master, settings = measured["eq"], measured["master"], measured["settings"]
    assert measured["sideways"] <= 0 and not measured["clipped"], measured
    assert measured["eqEditorRow"]["width"] >= eq["width"] - 48, measured
    assert 3.4 < eq["width"] / master["width"] < 5, measured  # approved 1203:289 is about 4.2
    assert abs(settings["left"] - eq["left"]) <= 2 and settings["right"] <= master["left"] + 1, measured
    assert measured["cards"]
    for card in measured["cards"]:
        assert card["left"] >= -1 and card["right"] <= measured["vw"] + 1 and card["width"] > 0, card
    page.emulate_media(forced_colors="active")
    page.evaluate(SETTLED)
    forced = page.evaluate("""() => {
      const card = document.querySelector('#audioPanel .audio-card:not([hidden])');
      const s = getComputedStyle(card);
      return {width: parseFloat(s.borderTopWidth), style: s.borderTopStyle,
        sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth};
    }""")
    assert forced["style"] == "solid" and forced["width"] >= 1 and forced["sideways"] <= 0, forced


@pytest.mark.parametrize("width,scheme", [(1672, "dark"), (820, "light"), (390, "dark")])
def test_channel_eq_toolbar_and_primary_plot_follow_reference_order(tab, width, scheme):
    page = tab(width, 941, scheme)
    toolbar = page.locator("#audioPanel .audio-eq-view-controls")
    plot = page.locator("#audioEqPlot")
    tone = page.locator("#audioToneGraph")
    assert not tone.is_visible()
    open_advanced(page)
    page.locator(".audio-legacy-tone summary").click()
    for node in (toolbar, plot, tone):
        assert node.is_visible()
    controls, primary, legacy = (node.bounding_box() for node in (toolbar, plot, tone))
    assert controls is not None and primary is not None and legacy is not None
    assert controls["y"] + controls["height"] <= primary["y"] + 1
    assert primary["y"] + primary["height"] <= legacy["y"] + 1
    # Every original control remains reachable in the primary toolbar.
    for ident in ("audioEqZoom", "audioEqFit", "audioEqExpand", "audioEqQMode"):
        node = toolbar.locator("#" + ident)
        assert node.count() == 1 and node.is_visible()
        assert node.bounding_box()["height"] >= 43.5
    page.locator("#audioEqZoom").select_option("mid")
    page.wait_for_function("() => !document.getElementById('audioEqAxis-mid').hasAttribute('hidden')")
    page.locator("#audioEqFit").click()
    page.wait_for_function("() => !document.getElementById('audioEqAxis-full').hasAttribute('hidden')")


@pytest.mark.parametrize("width,height", [(1440, 900), (1672, 941)])
def test_master_stays_at_top_right_and_updates_while_scrolling(tab, width, height):
    page = tab(width, height, "dark")
    hold_meters(page)
    master = page.locator("#audioNowHeading").locator("..")
    meter = page.locator("#audioMeter")
    page.evaluate(SETTLED)
    heading = page.locator("#audioNowHeading").bounding_box()
    initial = meter.bounding_box()
    assert heading is not None and initial is not None
    assert 0 <= initial["y"] - heading["y"] - heading["height"] <= 32
    assert page.locator("#audioToneGraph").is_hidden()
    assert page.locator("#audioMeterB").count() == 0
    page.evaluate("""() => {
      const target = document.getElementById('audioVoiceHeading');
      target.scrollIntoView({block:'start'});
    }""")
    page.evaluate(SETTLED)
    pos = page.evaluate("""() => {
      const h = document.querySelector('header.app-bar').getBoundingClientRect();
      const m = document.getElementById('audioNowHeading').closest('section');
      const r = m.getBoundingClientRect();
      const f = document.querySelector('#floatBar:not([hidden])')?.getBoundingClientRect();
      return {top:r.top, bottom:r.bottom, right:r.right, header:h.bottom,
        floatTop:f?.top, floatBottom:f?.bottom,
        position:getComputedStyle(m).position, scroll:window.scrollY};
    }""")
    assert pos["position"] == "sticky" and pos["scroll"] > 0, pos
    # The fixture is playing, so the floating transport (#9360) owns a row under the masthead
    # and the master pins under that row, never behind it.
    assert pos["floatTop"] is not None, pos
    assert abs(pos["floatTop"] - pos["header"]) <= 1, pos
    assert pos["floatBottom"] - 1 <= pos["top"] <= pos["floatBottom"] + 32, pos
    assert pos["bottom"] <= height + 1, pos
    assert master.is_visible() and meter.is_visible()
    page.evaluate("pushLevels({l:-12,r:-30,peak_l:-6,peak_r:-20,floor:-60,clip:false})")
    page.wait_for_function("() => document.getElementById('audioTrackL').getAttribute('aria-valuenow') === '80'")
    assert page.locator("#audioTrackR").get_attribute("aria-valuenow") == "50"
    page.evaluate("pushLevels({l:-30,r:-12,peak_l:-20,peak_r:-6,floor:-60,clip:false})")
    page.wait_for_function("() => document.getElementById('audioTrackR').getAttribute('aria-valuenow') === '80'")
    assert page.locator("#audioTrackL").get_attribute("aria-valuenow") == "50"
    page.evaluate("pushLevels(null)")
    page.wait_for_function("() => !document.getElementById('audioMeter').classList.contains('live')")


def test_selects_keep_their_own_height_beside_taller_neighbours(tab):
    """#8308: Sound profile and Compressor preset must not stretch to the tallest control in their grid row."""
    page = tab(1180, 1000, "dark")
    open_advanced(page)
    heights = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#audioPanel .audio-row select')]
      .filter(n => n.offsetHeight).map(n => [n.id, Math.round(n.getBoundingClientRect().height)]))""")
    assert heights and max(heights.values()) <= 48, heights


def test_eq_bands_sit_on_one_line_each_at_desktop_width(tab):
    """#8303: a band is type, Hz, dB, Q and On in one row; the old stacked layout was 96px or more."""
    page = tab(1180, 1000, "dark")
    open_advanced(page)
    heights = page.evaluate("""() => [...document.querySelectorAll('#audioPanel .audio-eq-band:not([hidden])')]
      .map(row => Math.round(row.getBoundingClientRect().height))""")
    assert heights and max(heights) <= 70, heights


@pytest.mark.parametrize("width,scheme", [(320,"dark"),(390,"light"),(768,"dark"),(1440,"light")])
def test_advanced_is_under_mute_and_help_editors_close_without_saving(tab,width,scheme):
    from playwright.sync_api import expect

    page = tab(width,900,scheme)
    toggle = page.locator("#audioAdvancedToggle")
    mute = page.locator("#audioMute")
    region = page.locator("#audioAdvanced")
    expect(region).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded","false")
    assert toggle.evaluate("el => el.previousElementSibling.id") == "audioMute"
    assert toggle.get_attribute("class") == mute.get_attribute("class")
    a,m = toggle.bounding_box(),mute.bounding_box()
    assert abs(a["x"]-m["x"]) <= 1 and abs(a["width"]-m["width"]) <= 1
    assert a["y"] >= m["y"]+m["height"]-1 and a["height"] >= 44
    page.evaluate("window.audioSaved=[]")
    toggle.press("Enter")
    expect(region).to_be_visible()
    expect(toggle).to_have_attribute("aria-expanded","true")
    expect(page.locator("#audioAdvancedHeading")).to_be_focused()
    help_button=page.locator("#audioAdvancedHelp")
    help_button.click()
    expect(help_button).to_have_attribute("aria-pressed","true")
    hint=page.locator("#audioSetting-audio_gain-help")
    assert hint.bounding_box()["height"] > 1
    expect(hint).to_contain_text("Why use it:")
    editors=page.locator("#audioAdvancedEditors")
    editors.click()
    assert region.locator("details.audio-custom-compressor").evaluate("el => el.open")
    assert region.locator("details.audio-legacy-tone").evaluate("el => el.open")
    editors.click()
    assert not region.locator("details.audio-custom-compressor").evaluate("el => el.open")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    help_button.click()
    assert hint.bounding_box()["height"] <= 1
    page.locator("#audioAdvancedClose").click()
    expect(region).to_be_hidden()
    expect(toggle).to_be_focused()
    expect(toggle).to_have_attribute("aria-expanded","false")
    assert page.evaluate("window.audioSaved") == []


@pytest.mark.parametrize("width,scheme", [(320, "dark"), (390, "light"), (1180, "dark")])
def test_live_master_eq_is_compact_and_uses_existing_settings(tab, width, scheme):
    from playwright.sync_api import expect

    page = tab(width, 900, scheme)
    page.locator('nav a[href="#homePanel"]').click()
    strip = page.locator("#liveToneStrip")
    expect(strip).to_be_visible()
    expect(page.locator("#liveToneMode")).to_have_value("manual")
    bass = page.locator("#liveTone-strip_bass")
    expect(bass).to_have_value("3")
    assert strip.locator('[data-tone-value="strip_bass"]').text_content() == "+3.0 dB"
    assert strip.locator("svg.live-tone-knob").count() == 4
    geometry = strip.evaluate("""el => {
        const box=el.getBoundingClientRect();
        return [...el.querySelectorAll('svg.live-tone-knob, select, button')].every(n=>{
            const r=n.getBoundingClientRect();return r.width>=43.5&&r.height>=43.5&&r.left>=box.left-1&&r.right<=box.right+1
        });
    }""")
    assert geometry and page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    bass.focus()
    page.keyboard.press("ArrowRight")
    assert page.evaluate("window.audioSaved") == [["strip_bass", "3.5"]]
    knob = strip.locator('[data-tone-knob="strip_bass"]')
    knob.scroll_into_view_if_needed()
    rect = knob.bounding_box()
    x,y = rect["x"] + rect["width"]/2,rect["y"] + rect["height"]/2
    page.mouse.move(x,y)
    page.mouse.down()
    page.mouse.move(x,y-45)
    assert page.evaluate("window.audioSaved") == [["strip_bass", "3.5"]]
    page.mouse.up()
    assert page.evaluate("window.audioSaved")[-1] == ["strip_bass", "9.5"]
    knob.dblclick()
    assert page.evaluate("window.audioSaved")[-1] == ["strip_bass", "0"]
    page.locator("#liveToneMode").select_option("autogain")
    expect(bass).to_be_enabled()
    assert page.evaluate("window.audioSaved")[-1] == ["strip_mode", "autogain"]
    page.locator("#liveToneAdvanced").click()
    expect(page.locator("#audioHeading")).to_be_visible()
    open_advanced(page)
    page.locator(".audio-legacy-tone summary").click()
    expect(page.locator("#audioSetting-strip_bass")).to_have_value("0")


def test_live_master_eq_cancels_drag_on_revocation_and_changed_saved_value(tab):
    from playwright.sync_api import expect

    page = tab()
    page.locator('nav a[href="#homePanel"]').click()
    knob = page.locator('[data-tone-knob="strip_bass"]')
    expect(knob).to_be_visible()
    for revoke in (False, True):
        knob.scroll_into_view_if_needed()
        rect = knob.bounding_box()
        x,y = rect["x"]+rect["width"]/2,rect["y"]+rect["height"]/2
        page.mouse.move(x,y)
        page.mouse.down()
        page.mouse.move(x,y-30)
        if revoke:
            page.evaluate("document.getElementById('hostSettingsControls').hidden=true;window.scAudioTabSync()")
        else:
            page.evaluate("document.getElementById('hostSetting-strip_bass').value='-2';window.scAudioTabSync()")
        page.mouse.up()
        assert page.evaluate("window.audioSaved") == []
        if not revoke:
            expect(page.locator("#liveTone-strip_bass")).to_have_value("-2")
    expect(page.locator("#liveToneStrip")).to_be_hidden()


@pytest.mark.parametrize("width,scheme", [(320, "dark"), (390, "light"), (1180, "dark")])
def test_shared_trim_is_synchronised_across_live_master_and_precision_editor(tab, width, scheme):
    from playwright.sync_api import expect

    page = tab(width, 900, scheme)
    master = page.locator("#audioMasterTrim")
    rail = page.locator("#audioTone-strip_trim")
    expect(master).to_be_visible()
    expect(rail).to_have_value("0")
    knob = master.locator("svg.live-tone-knob")
    assert knob.bounding_box()["height"] >= 43.5
    assert knob.bounding_box()["width"] >= 43.5
    rail.focus()
    page.keyboard.press("ArrowRight")
    assert page.evaluate("window.audioSaved") == [["strip_trim", "0.5"]]
    page.locator('nav a[href="#homePanel"]').click()
    live = page.locator("#liveTone-strip_trim")
    expect(live).to_have_value("0.5")
    live.focus()
    page.keyboard.press("ArrowLeft")
    assert page.evaluate("window.audioSaved")[-1] == ["strip_trim", "0"]
    page.locator('nav a[href="#audioPanel"]').click()
    expect(rail).to_have_value("0")
    open_advanced(page)
    page.locator(".audio-legacy-tone summary").click()
    precision = page.locator("#audioSetting-strip_trim")
    precision.fill("-3")
    precision.press("Tab")
    expect(rail).to_have_value("-3")
    assert page.evaluate("window.audioSaved")[-1] == ["strip_trim", "-3"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.locator('nav a[href="#homePanel"]').click()
    expect(live).to_have_value("-3")
    page.locator('#liveToneStrip [data-tone-knob="strip_trim"]').dblclick()
    expect(live).to_have_value("0")
    assert page.evaluate("window.audioSaved")[-1] == ["strip_trim", "0"]
    assert page.evaluate("window.audioSaved.length") == 4


@pytest.mark.parametrize("width,scheme,max_height", [
    (1180, "dark", 140), (1440, "light", 96), (1672, "dark", 96),
])
def test_live_master_eq_has_one_compact_desktop_control_row(tab, width, scheme, max_height):
    from playwright.sync_api import expect

    page = tab(width, 900, scheme)
    page.locator('nav a[href="#homePanel"]').click()
    strip = page.locator("#liveToneStrip")
    expect(strip).to_be_visible()
    page.evaluate("""() => {
        for (const key of ['strip_bass','strip_mid','strip_top','strip_trim']) {
            document.getElementById('hostSetting-' + key).value = '-12';
        }
        window.scAudioTabSync();
    }""")
    expect(strip.locator('[data-tone-value="strip_bass"]')).to_have_text("-12.0 dB")
    page.evaluate(SETTLED)
    geometry = strip.evaluate("""el => {
        const box=el.getBoundingClientRect();
        const targets=[...el.querySelectorAll('svg.live-tone-knob, select, button')];
        const controls=targets.map(n=>n.getBoundingClientRect());
        const all=[...el.querySelectorAll('.live-tone-head, label, output, select, button, svg.live-tone-knob, #liveToneStatus')];
        return {
            height:box.height,
            spread:Math.max(...controls.map(r=>r.top))-Math.min(...controls.map(r=>r.top)),
            targets:controls.every(r=>r.width>=43.5&&r.height>=43.5),
            contained:all.every(n=>{
                const r=n.getBoundingClientRect();
                return r.left>=box.left-1&&r.right<=box.right+1&&r.top>=box.top-1&&r.bottom<=box.bottom+1;
            }),
            count:controls.length,
            separate:[...el.querySelectorAll('.live-tone-band')].every(b=>{
                const k=b.querySelector('svg').getBoundingClientRect();
                const o=b.querySelector('output').getBoundingClientRect();
                return o.left>=k.right-1||o.top>=k.bottom-1;
            }),
        };
    }""")
    assert geometry["height"] <= max_height, geometry
    assert geometry["targets"] and geometry["contained"] and geometry["separate"], geometry
    assert geometry["count"] == 6
    if width >= 1440:
        assert geometry["spread"] <= 4, geometry
    expect(strip.locator("#liveToneHeading")).to_be_visible()
    expect(strip.locator(".live-tone-timing")).to_have_text("Next cast / restart")
    expect(strip.locator("#liveToneStatus")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert page.evaluate("window.audioSaved") == []
