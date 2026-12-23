"""Explicit per-browser reduced-motion preference for the web room (#4445).

The room already follows the operating system's ``prefers-reduced-motion`` in
CSS. This covers the Settings → "This browser only" toggle for anyone who
cannot change an OS setting: the one preference identity, the document
attribute applied before first paint, the CSS that mirrors the media query, and
the toggle wiring that persists the choice.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

import portal
import portal_page_css
import portal_reduce_motion

ATTR = portal_reduce_motion.ATTRIBUTE
KEY = portal_reduce_motion.PREFERENCE_KEY

BOOT_HARNESS = r"""
const assert=require("node:assert/strict");
const fade=new Set();
const store=new Map();
let denyStorage=false;
const localStorage={
  getItem:key=>{if(denyStorage)throw Error("storage denied");return store.has(key)?store.get(key):null},
  setItem:(key,value)=>store.set(key,value)};
const attributes=new Set();
const root={classList:{add:x=>fade.add(x),remove:x=>fade.delete(x)},
  setAttribute:(key,value)=>attributes.add(key),removeAttribute:key=>attributes.delete(key),
  hasAttribute:key=>attributes.has(key)};
const nodes={scBoot:{hidden:true,classList:{add:x=>fade.add(x),remove:x=>fade.delete(x)}},
  scBootState:{textContent:""},scBootHint:{hidden:true,textContent:""},scBootRetry:{hidden:true},login:{hidden:true}};
const document={documentElement:root,getElementById:id=>nodes[id]};
const window={};
let reduced=false;
const matchMedia=()=>({matches:reduced});
let now=0,next=0;
const timers=new Map();
function setTimeout(fn,ms){const id=++next;timers.set(id,{fn,at:now+ms});return id}
function clearTimeout(id){timers.delete(id)}
__PRIME__
"""

TOGGLE_HARNESS = r"""
const assert=require("node:assert/strict");
const store=new Map();
let denyWrite=false;
const localStorage={getItem:key=>store.has(key)?store.get(key):null,
  setItem:(key,value)=>{if(denyWrite)throw Error("storage denied");store.set(key,value)}};
const attributes=new Set(__INITIAL__);
const root={setAttribute:key=>attributes.add(key),removeAttribute:key=>attributes.delete(key),
  hasAttribute:key=>attributes.has(key)};
const box={checked:false,addEventListener(event,handler){this.handlers=Object.assign({},this.handlers,{[event]:handler})}};
const ids=new Set(__IDS__);
const document={documentElement:root,getElementById:id=>ids.has(id)?box:null};
const window={addEventListener(){}};
__PRIME__
"""


def _boot_script() -> str:
    """The pre-paint boot script, exactly as the page serves it."""
    return portal._HTML.split('<script id="scBootInit">', 1)[1].split("</script>", 1)[0]


def _run_js(source: str, harness: str, scenario: str) -> None:
    if not shutil.which("node"):
        pytest.skip("requires Node.js")
    subprocess.run(["node", "-"], input=harness + source + scenario, text=True, check=True, timeout=30)


def test_settings_offers_a_labelled_reduce_motion_toggle_in_this_browser_only():
    page = portal._HTML
    assert f'id="{portal_reduce_motion.CHECKBOX_ID}" type="checkbox"' in page
    assert "<strong>Reduce motion</strong>" in page
    assert "<!--SC_REDUCE_MOTION-->" not in page and "_SC_REDUCE_MOTION" not in page
    # It belongs beside the other client-only preferences, not among host settings.
    assert page.index('<h3 id="phoneHeading">') < page.index('id="reduceMotion"') \
        < page.index('<section aria-labelledby="roomNameHeading">')
    # One identity for the key, the attribute and the checkbox id.
    assert KEY in _boot_script() and ATTR in _boot_script()


def test_manual_attribute_rule_repeats_the_media_query_declarations():
    css = portal_page_css.CSS
    assert ("@media(prefers-reduced-motion:reduce){*,*::before,*::after"
            "{animation:none!important;transition:none!important;scroll-behavior:auto!important}}") in css
    assert (f"html[{ATTR}] *,html[{ATTR}] *::before,html[{ATTR}] *::after"
            "{animation:none!important;transition:none!important;scroll-behavior:auto!important}") in css


def test_boot_script_applies_the_stored_choice_before_the_room_paints():
    stored = BOOT_HARNESS.replace("__PRIME__", f'store.set("{KEY}","1");')
    _run_js(_boot_script(), stored, f"""
assert.equal(attributes.has("{ATTR}"),true,"the stored choice reaches <html>");
""")
    _run_js(_boot_script(), BOOT_HARNESS.replace("__PRIME__", ""), """
assert.equal(attributes.size,0,"nothing is applied without a stored choice");
""")


def test_a_denied_storage_read_never_blocks_the_room_or_fakes_the_preference():
    _run_js(_boot_script(), BOOT_HARNESS.replace("__PRIME__", "denyStorage=true;"), """
assert.equal(attributes.size,0,"a denied read must not fake the preference");
assert.equal(window.scBootPending(),true,"the splash still runs");
""")


def test_splash_skips_its_fade_for_the_explicit_choice_as_it_does_for_the_system_setting():
    stored = BOOT_HARNESS.replace("__PRIME__", f'store.set("{KEY}","1");')
    _run_js(_boot_script(), stored, """
window.scBootReady();
assert.equal(nodes.scBoot.hidden,true,"the room is revealed at once");
assert(!fade.has("sc-boot-fade"),"an explicit choice skips the animated fade");
assert.equal(reduced,false,"the operating system did not ask for reduced motion");
""")
    # Without the choice the calm path is unchanged: the system setting still decides.
    _run_js(_boot_script(), BOOT_HARNESS.replace("__PRIME__", "reduced=true;"), """
window.scBootReady();
assert(nodes.scBoot.hidden,"prefers-reduced-motion still skips the fade");
assert(!fade.has("sc-boot-fade"));
""")


def _toggle_harness(initial: str, ids: str, prime: str = "") -> str:
    return (TOGGLE_HARNESS.replace("__INITIAL__", initial).replace("__IDS__", ids)
            .replace("__PRIME__", prime))


def test_toggle_reflects_the_attribute_and_persists_the_choice():
    control = f'["{portal_reduce_motion.CHECKBOX_ID}"]'
    _run_js(portal_reduce_motion.script(), _toggle_harness(f'["{ATTR}"]', control), """
assert.equal(box.checked,true,"the toggle reflects the applied attribute");
box.checked=false;box.handlers.change();
assert.equal(store.get("__KEY__"),"0","turning it off persists the choice");
assert.equal(attributes.has("__ATTR__"),false,"turning it off removes the attribute");
box.checked=true;box.handlers.change();
assert.equal(store.get("__KEY__"),"1","turning it on persists the choice");
assert.equal(attributes.has("__ATTR__"),true,"turning it on applies it at once");
""".replace("__KEY__", KEY).replace("__ATTR__", ATTR))


def test_toggle_starts_unchecked_and_survives_missing_ui_or_denied_storage():
    control = f'["{portal_reduce_motion.CHECKBOX_ID}"]'
    _run_js(portal_reduce_motion.script(), _toggle_harness("[]", control), """
assert.equal(box.checked,false,"no attribute on the page means the toggle starts off");
""")
    _run_js(portal_reduce_motion.script(), _toggle_harness("[]", control, "denyWrite=true;"), f"""
box.checked=true;box.handlers.change();
assert.equal(attributes.has("{ATTR}"),true,"an unpersisted choice still calms this page");
""")
    _run_js(portal_reduce_motion.script(), _toggle_harness("[]", "[]"), """
assert.equal(ids.size,0,"a page without the control is left alone");
""")


def test_the_served_room_and_screen_keep_their_reduced_motion_guards():
    import a11y_prefs
    import portal_screen_page

    page = portal._page().decode("utf-8")
    assert "animation without prefers-reduced-motion guard" not in a11y_prefs.audit_html(page)
    assert "prefers-reduced-motion" in page and f"[{ATTR}]" in page
    # The level-meter surface (#4445) stays calm for both the system setting and the toggle.
    screen = portal_screen_page.screen_page().decode("utf-8")
    assert "@media(prefers-reduced-motion:reduce){.bars i,.dot{animation:none}}" in screen


@pytest.mark.parametrize("scenario", [
    '''store.set(KEY,"1");notify(KEY,"0");check(true);
       store.set(KEY,"0");notify(KEY,"1");check(false);''',
    '''store.set(KEY,"1");notify(KEY,"1");check(true);
       store.clear();notify(null,null);check(false);''',
    '''store.set(KEY,"1");notify("unrelated","1");check(false);
       notify(KEY,"1",{});check(false);''',
    '''store.set(KEY,"1");notify(KEY,"1");check(true);
       store.clear();denyRead=true;notify(KEY,null);check(true);''',
    '''store.set(KEY,"1");notify(KEY,"1");check(true);
       store.set(KEY,"unexpected");notify(KEY,"unexpected");check(false);''',
])
def test_motion_storage_events_reconcile_current_preference(scenario):
    if not shutil.which("node"):
        pytest.skip("requires Node.js")
    harness = r'''
const assert=require("node:assert/strict");
const KEY="__KEY__",ATTR="__ATTR__",store=new Map(),attrs=new Set();
let denyRead=false,writes=0;
const localStorage={getItem(key){if(denyRead)throw Error("denied");return store.get(key)??null},
  setItem(key,value){writes++;store.set(key,value)}};
const handlers={},window={addEventListener(name,fn){handlers[name]=fn}};
const box={checked:false,addEventListener(){}},root={setAttribute:key=>attrs.add(key),
  removeAttribute:key=>attrs.delete(key),hasAttribute:key=>attrs.has(key)};
const document={documentElement:root,getElementById:()=>box};
function notify(key,newValue,storageArea=localStorage){handlers.storage?.({key,newValue,storageArea})}
function check(expected){assert.equal(box.checked,expected);assert.equal(attrs.has(ATTR),expected);assert.equal(writes,0)}
'''.replace("__KEY__", portal_reduce_motion.PREFERENCE_KEY).replace("__ATTR__", portal_reduce_motion.ATTRIBUTE)
    subprocess.run(["node", "-"], input=harness + portal_reduce_motion.script() + scenario,
                   text=True, check=True, timeout=10)


def _css_rules(css: str):
    """Yield (selector, body) for flat top-level rules, skipping @media/@keyframes blocks."""
    depth = 0
    start = 0
    sel = ""
    for i, ch in enumerate(css):
        if ch == "{":
            if depth == 0:
                sel = css[start:i].strip()
                body_start = i + 1
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                if not sel.startswith("@"):
                    yield sel, css[body_start:i]
                start = i + 1


def test_playhead_and_progress_motion_is_always_neutralised_for_reduced_motion():
    """#4445: the playhead (#progress, #seek) must not animate, with or without the toggle.

    Today no rule moves it, so the guard is the unconditional blanket reset. A future
    transition on the playhead would otherwise be hidden by a passing blanket-rule test:
    the reset must stay ``!important`` in both the media query and the attribute form, and
    no playhead rule may declare motion that the reset could not beat.
    """
    css = portal_page_css.CSS
    blanket = "animation:none!important;transition:none!important"
    assert f"@media(prefers-reduced-motion:reduce){{*,*::before,*::after{{{blanket}" in css
    assert f"html[{ATTR}] *,html[{ATTR}] *::before,html[{ATTR}] *::after{{{blanket}" in css
    import portal_page_finish_css
    import portal_page_live_css
    import portal_page_responsive_css
    for sheet in (portal_page_css.CSS, portal_page_finish_css.CSS, portal_page_live_css.LIVE_CSS,
                  portal_page_responsive_css.CSS):
        for selector, body in _css_rules(sheet):
            if "progress" in selector or "#seek" in selector:
                assert "!important" not in body or "none" in body, (selector, body)
                assert not any(p in body for p in ("transition:", "animation:", "transition-")), \
                    (selector, "playhead rules must not declare motion", body)
